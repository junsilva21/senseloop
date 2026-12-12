"""Read-only raw retention inventory. No deletion, repair, external requests or writes.

A REVIEW_CANDIDATE is a preliminary review category, never permission to delete.
"""
import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from direct_history_pipeline import KST
from field_ble_quality_store import BleCheckpointIncompatible, read_field_ble_checkpoint
from measurement_quality_store import RULE_VERSION as QUALITY_VERSION
from history_page_payload import RETAINED_KEY, page_members
from observation_retention import retention_table_exists
from sensor_analysis.history import canonical_sensor

UTC = timezone.utc
DEFAULT_DAYS = 7
REVIEW = "REVIEW_CANDIDATE"
HISTORY_WINDOWS = {"direct": "direct_history_windows", "mobile": "mobile_history_windows"}
PROTECTED_TABLES = (
    "direct_history_windows", "mobile_history_windows", "direct_history_assessments",
    "direct_history_failures", "direct_sync_jobs", "mobile_sync_jobs",
    "measurement_quality_seen", "measurement_quality_checkpoints", "measurement_quality_transitions",
    "field_ble_meta", "field_ble_inputs", "field_ble_checkpoints", "field_ble_transitions",
    "attempts", "attempt_cancellations", "mission_monsters", "mission_collection_grants",
    "mission_field_gap_grants", "sensor_operation_history", "sensor_state_checkpoints",
)


def aware(value):
    if not isinstance(value, str):
        return None
    try:
        time = datetime.fromisoformat(value)
        if time.utcoffset() is not None:
            return time.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def stamp(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def columns(db, table):
    # All callers use fixed internal table names, not user-supplied SQL.
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def has_columns(db, table, required):
    return set(required) <= columns(db, table)


def loads_object(value):
    try:
        obj = json.loads(value)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError, RecursionError):
        return None


def window_identity(key):
    try:
        namespace, sensor, start, end = json.loads(key)
        mode = {"direct-analysis-v1": "direct", "mobile-analysis-v1": "mobile"}.get(namespace)
        if not mode or not isinstance(sensor, str) or canonical_sensor(sensor) != sensor:
            return None
        first, last = aware(start), aware(end)
        if first is None or last is None or not first < last:
            return None
        return mode, sensor, first, last
    except (ValueError, TypeError, RecursionError):
        return None


def new_history_count():
    return {"windows": 0, "pages": 0, "known_raw_rows": 0,
            "unreadable_pages": 0, "payload_bytes": 0}


def history_bucket(report, mode, reason, count):
    bucket = report[mode].setdefault(reason, new_history_count())
    for key, value in count.items():
        bucket[key] += value


def valid_quality_metadata(db, sensor, mode, checked, as_of):
    if not has_columns(db, "measurement_quality_checkpoints",
                       ("sensor", "mode", "evaluated_at", "rule_version", "bootstrap_incomplete", "snapshots_json")):
        return False
    row = db.execute("""SELECT evaluated_at,rule_version,bootstrap_incomplete,
        json_valid(snapshots_json) FROM measurement_quality_checkpoints WHERE sensor=? AND mode=?""",
        (sensor, mode)).fetchone()
    if row is None:
        return False
    evaluated = aware(row[0])
    return (evaluated is not None and checked <= evaluated <= as_of
            and row[1] == QUALITY_VERSION and row[2] == 0 and row[3] == 1)


def history_fingerprints_ready(db, fingerprints, sensor, mode, start, end, checked, cutoff):
    if not has_columns(db, "direct_history_assessments",
                       ("fingerprint", "sensor", "mode", "measured_at", "evaluated_at", "input_errors")):
        return False
    if not has_columns(db, "measurement_quality_seen", ("fingerprint",)):
        return False
    # An excluded/unconfirmed record is retained; never infer that absence
    # from the quality ledger means it was safely processed.
    keys = list(fingerprints)
    for pos in range(0, len(keys), 400):
        chunk = keys[pos:pos+400]
        marks = ",".join("?" for _ in chunk)
        rows = db.execute(f"""SELECT a.fingerprint,a.sensor,a.mode,a.measured_at,a.evaluated_at,
            a.input_errors,s.fingerprint FROM direct_history_assessments a
            LEFT JOIN measurement_quality_seen s ON s.fingerprint=a.fingerprint
            WHERE a.fingerprint IN ({marks})""", chunk).fetchall()
        if {row[0] for row in rows} != set(chunk):
            return False
        for _, owner, path, measured, evaluated, errors, seen in rows:
            when, assessed = aware(measured), aware(evaluated)
            if (owner != sensor or path != mode or seen is None or when is None or assessed is None
                    or not start <= when < end or when >= cutoff or not assessed <= checked
                    or assessed >= cutoff or errors != "[]"):
                return False
    return True


def history_reason(db, key, identity, count, chain, cutoff, protected_before, as_of):
    if identity is None:
        return "WINDOW_IDENTITY_UNKNOWN"
    mode, sensor, start, end = identity
    table = HISTORY_WINDOWS[mode]
    if not has_columns(db, table, ("window_key", "sensor", "end_at", "checked_at")):
        return "WINDOW_METADATA_UNAVAILABLE"
    metadata = db.execute(f"SELECT sensor,end_at,checked_at FROM {table} WHERE window_key=?", (key,)).fetchone()
    if metadata is None or metadata[0] != sensor or aware(metadata[1]) != end:
        return "WINDOW_METADATA_UNAVAILABLE"
    if metadata[2] is None:
        return "WINDOW_INCOMPLETE"
    checked = aware(metadata[2])
    if checked is None or not end <= checked <= as_of:
        return "WINDOW_TIME_UNCONFIRMED"
    if end >= cutoff or checked >= cutoff:
        return "WITHIN_RETENTION_OR_LATE_COLLECTION"
    if end > protected_before:
        return "RECENT_GRAPH_OR_PREVIOUS_KST_DAY"
    min_page, max_page, final_count, final_page = chain
    if (min_page != 1 or max_page != count["pages"] or final_count != 1
            or final_page != max_page or count["unreadable_pages"]):
        return "PAGE_CHAIN_OR_PAYLOAD_UNCONFIRMED"
    if not valid_quality_metadata(db, sensor, mode, checked, as_of):
        return "QUALITY_CHECKPOINT_UNCONFIRMED"
    cursors = set()
    retained_pages = 0
    # Process one page at a time to avoid retaining all raw measurements in memory.
    for page, payload, cursor in db.execute(
        "SELECT page_number,rows_json,next_cursor FROM history_sync_pages WHERE window_key=? ORDER BY page_number", (key,),
    ):
        if page != max_page:
            if not isinstance(cursor, str) or not cursor.strip() or cursor in cursors:
                return "PAGE_CHAIN_OR_PAYLOAD_UNCONFIRMED"
            cursors.add(cursor)
        try:
            retained, fingerprints = page_members(payload)
        except (ValueError, TypeError, RecursionError):
            return "PAGE_CHAIN_OR_PAYLOAD_UNCONFIRMED"
        retained_pages += retained
        if not history_fingerprints_ready(db, fingerprints, sensor, mode, start, end, checked, cutoff):
            return "ASSESSMENT_OR_QUALITY_LEDGER_UNCONFIRMED"
    if retained_pages:
        return "RAW_RETAINED_AS_REFERENCES" if retained_pages == count["pages"] else "PARTIAL_RETENTION"
    # Old complete chains are still needed by current coverage/rebuild/repair
    # readers. This classification is not a proof that removal is safe.
    return REVIEW


def iter_history_window_stats(db):
    """Shared raw-page grouping for aggregate and opt-in detailed inspection."""
    if not has_columns(db, "history_sync_pages", ("window_key", "page_number", "rows_json", "next_cursor")):
        return
    yield from db.execute(f"""
        SELECT window_key,COUNT(*),COALESCE(SUM(CASE WHEN json_valid(rows_json) THEN
            CASE WHEN json_type(rows_json,'$.{RETAINED_KEY}')='array' THEN 0
                 ELSE length(CAST(rows_json AS BLOB)) END ELSE length(CAST(rows_json AS BLOB)) END),0),
               SUM(CASE WHEN json_valid(rows_json) THEN
                   CASE WHEN json_type(rows_json)='array' THEN json_array_length(rows_json) ELSE 0 END ELSE 0 END),
               SUM(CASE WHEN json_valid(rows_json) THEN
                   CASE WHEN json_type(rows_json)='array' OR json_type(rows_json,'$.{RETAINED_KEY}')='array'
                        THEN 0 ELSE 1 END ELSE 1 END),
               MIN(page_number),MAX(page_number),SUM(next_cursor IS NULL),
               MAX(CASE WHEN next_cursor IS NULL THEN page_number END)
        FROM history_sync_pages GROUP BY window_key ORDER BY window_key
    """)


def audit_history(db, cutoff, protected_before, as_of):
    modes = ("direct", "mobile", "unknown")
    result = {"status": "NOT_AVAILABLE", "by_mode": {mode: {} for mode in modes},
              "age_by_window_end": {mode: {} for mode in modes}}
    if not has_columns(db, "history_sync_pages", ("window_key", "page_number", "rows_json", "next_cursor")):
        return result
    result["status"] = "AVAILABLE"
    # Count stored JSON text bytes, not allocated SQLite page/file size.
    # Malformed payloads are counted separately; do not report their row count as zero evidence.
    for key, pages, bytes_, raw_count, unreadable, minimum, maximum, finals, final_page in iter_history_window_stats(db):
        identity = window_identity(key)
        mode = identity[0] if identity else "unknown"
        count = {"windows": 1, "pages": pages, "known_raw_rows": raw_count,
                 "unreadable_pages": unreadable, "payload_bytes": bytes_}
        age = ("UNCONFIRMED" if identity is None else
               "OLDER_THAN_CUTOFF" if identity[3] < cutoff else "AT_OR_AFTER_CUTOFF")
        history_bucket(result["age_by_window_end"], mode, age, count)
        reason = history_reason(db, key, identity, count, (minimum,maximum,finals,final_page),
                                cutoff, protected_before, as_of)
        history_bucket(result["by_mode"], mode, reason, count)
    return result


def audit_ble(db, cutoff, as_of):
    result = {"status": "NOT_AVAILABLE", "checkpoint_status": "NOT_CHECKED", "by_reason": {},
              "age_by_observed_at": {}}
    if not has_columns(db, "observations", ("session_id", "event_id", "payload", "qualification", "reason")):
        return result
    result["status"] = "AVAILABLE"
    attempts = has_columns(db, "attempts", ("session_id", "sensor_id", "status", "snapshot"))
    imported = has_columns(db, "field_ble_inputs", ("session_id", "event_id", "sensor", "observed_at"))
    try:
        checkpoint = read_field_ble_checkpoint(db, as_of=as_of)
        result["checkpoint_status"] = "AVAILABLE" if checkpoint is not None else "NOT_CHECKED"
    except BleCheckpointIncompatible as exc:
        checkpoint = None
        result["checkpoint_status"] = exc.code
    # Separate joins ensure even orphaned observations remain visible.
    attempt_select = "a.sensor_id,a.status,json_extract(CASE WHEN json_valid(a.snapshot) THEN a.snapshot ELSE '{}' END,'$.completion.completedAt')" if attempts else "NULL,NULL,NULL"
    attempt_join = "LEFT JOIN attempts a ON a.session_id=o.session_id" if attempts else ""
    input_select = "i.sensor,i.observed_at" if imported else "NULL,NULL"
    input_join = "LEFT JOIN field_ble_inputs i ON i.session_id=o.session_id AND i.event_id=o.event_id" if imported else ""
    retained = retention_table_exists(db)
    digest_column = "r.payload_sha256" if retained else "NULL"
    retention_join = "LEFT JOIN observation_raw_retention r USING(session_id,event_id)" if retained else ""
    for payload, payload_bytes, qualification, excluded, owner, state, completed_raw, imported_sensor, imported_raw, compacted in db.execute(f"""
        SELECT o.payload,COALESCE(length(CAST(o.payload AS BLOB)),0),o.qualification,o.reason,
               {attempt_select},{input_select},{digest_column}
        FROM observations o {retention_join} {attempt_join} {input_join}
    """):
        event = loads_object(payload)
        observed = aware(event.get("observedAt")) if event else None
        completed = aware(completed_raw)
        imported_at = aware(imported_raw)
        if compacted is not None:
            reason = "RAW_RETAINED_AS_SUMMARY"
            payload_bytes = 0
        elif observed is None:
            reason = "OBSERVATION_TIME_UNCONFIRMED"
        elif observed >= cutoff:
            reason = "WITHIN_RETENTION"
        elif owner is None:
            reason = "SESSION_UNCONFIRMED"
        elif state != "COMPLETED" or completed is None or completed < observed or completed > as_of:
            reason = "SESSION_OR_FINAL_COMPLETION_UNCONFIRMED"
        elif completed >= cutoff:
            reason = "RECENT_COMPLETION"
        elif (qualification != "ACTIVE_QUALIFIED" or excluded is not None or event.get("phase") != "ACTIVE"
              or event.get("targetObserved") is not True or event.get("sensorId") != owner):
            reason = "OBSERVATION_NOT_IMPORTED_ELIGIBLE"
        elif checkpoint is None:
            reason = "BLE_CHECKPOINT_UNCONFIRMED"
        elif imported_sensor != owner or imported_at != observed or checkpoint.refreshed_at < observed:
            reason = "BLE_INPUT_NOT_CONFIRMED_IMPORTED"
        else:
            # Server storage time and persistent idempotency tombstones are
            # not available in this schema. Even these rows are review only.
            reason = REVIEW
        age = ("UNCONFIRMED" if observed is None else
               "OLDER_THAN_CUTOFF" if observed < cutoff else "AT_OR_AFTER_CUTOFF")
        for grouping, key in (("by_reason", reason), ("age_by_observed_at", age)):
            bucket = result[grouping].setdefault(key, {"observations": 0, "payload_bytes": 0})
            bucket["observations"] += 1
            bucket["payload_bytes"] += payload_bytes
    return result


def retention_bounds(as_of: datetime, days: int):
    if as_of.utcoffset() is None or not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 365:
        raise ValueError("Use an aware evaluation time and retention days from 1 to 365.")
    as_of = as_of.astimezone(UTC)
    cutoff = as_of - timedelta(days=days)
    previous_day = (as_of.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
                    - timedelta(days=1)).astimezone(UTC)
    return as_of, cutoff, min(previous_day, as_of - timedelta(hours=24))


def audit_retention(db: sqlite3.Connection, *, as_of: datetime, days: int = DEFAULT_DAYS):
    as_of, cutoff, protected_before = retention_bounds(as_of, days)
    owns = not db.in_transaction
    if owns:
        db.execute("BEGIN")
    try:
        db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        return {"version": 1, "dry_run": True, "deletion_allowed": False,
                "evaluated_at": stamp(as_of), "retention_days": days, "cutoff_at": stamp(cutoff),
                "protected_recent_range_start": stamp(protected_before),
                "history": audit_history(db, cutoff, protected_before, as_of),
                "ble": audit_ble(db, cutoff, as_of),
                "protected_tables": sorted(set(PROTECTED_TABLES) | {
                    name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                    if name not in {"history_sync_pages", "observations"}
                }),
                "all_other_tables_out_of_scope": True,
                "review_requirements": [
                    "Validate complete-window coverage and cursor metadata after raw retention",
                    "Preserve temperature dataset inputs, quality and repair provenance",
                    "Preserve session verification, observation idempotency and server storage-time policy",
                    "Agree deletion policy, backup and rollback with Backend before any cleanup",
                ]}
    finally:
        if owns:
            db.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    args = parser.parse_args()
    if not 1 <= args.days <= 365:
        parser.error("--days must be 1..365.")
    try:
        # Read existing database only. No create permission even if path is wrong.
        with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            report = audit_retention(db, as_of=datetime.now(UTC), days=args.days)
    except (sqlite3.Error, OSError, ValueError):
        parser.exit(2, "Cannot inspect the existing SQLite database; check path, permissions and schema.\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
