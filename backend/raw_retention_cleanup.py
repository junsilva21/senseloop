"""Compact verified Research and field BLE raw records in an existing SQLite DB."""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

from analysis_policy import require_policy
from field_ble_quality_store import (
    BleCheckpointIncompatible, decode_field_ble_assessment, decode_field_ble_measurement, read_field_ble_checkpoint,
)
from history_page_payload import RETAINED_PREFIX, page_members, retained_page
from known_sensor_issues import read_registered_zero_rules
from observation_retention import payload_fingerprint, prepare_observation_retention, retention_table_exists
from raw_retention_audit import (
    DEFAULT_DAYS, HISTORY_WINDOWS, REVIEW, UTC, aware, has_columns, history_reason, loads_object,
    retention_bounds, stamp, window_identity,
)
from sensor_analysis.ble_quality import assess_ble_quality, ble_frame_fingerprint
from sensor_analysis.ble_timestamp import measurement_time_evidence


OBSERVATION_FIELDS = (
    "eventId", "sensorId", "ruleVersion", "observedAt", "measuredAt", "phase", "offsetMs",
    "targetObserved", "packetParsed", "distanceMeters", "accuracyMeters", "fixAgeMs",
)
QUALIFICATIONS = {"ACTIVE_QUALIFIED", "PRE_ACTIVE_GHOST_EXCLUSION", "SESSION_ONLY", "UNQUALIFIED"}


def compact_history(db, *, as_of, cutoff, protected_before, limit, apply):
    summary = Counter(windows=0, pages=0, raw_payload_bytes=0)
    if not has_columns(db, "history_sync_pages", ("window_key", "page_number", "next_cursor", "rows_json")):
        return dict(summary)
    sources = [
        f"""SELECT window_key, end_at FROM {table} w
             WHERE checked_at IS NOT NULL AND julianday(end_at)<=julianday(?)
               AND EXISTS (SELECT 1 FROM history_sync_pages p
                           WHERE p.window_key=w.window_key AND p.page_number=1
                             AND substr(p.rows_json,1,?)<>?)"""
        for table in HISTORY_WINDOWS.values() if has_columns(db, table, ("window_key", "end_at", "checked_at"))
    ]
    if not sources:
        return dict(summary)
    windows = db.execute(" UNION ALL ".join(sources) + " ORDER BY end_at,window_key",
                         (stamp(cutoff), len(RETAINED_PREFIX), RETAINED_PREFIX) * len(sources)).fetchall()
    for key, _ in windows:
        chain = db.execute("""SELECT min(page_number),max(page_number),sum(next_cursor IS NULL),
            max(CASE WHEN next_cursor IS NULL THEN page_number END),count(*)
            FROM history_sync_pages WHERE window_key=?""", (key,)).fetchone()
        if not chain[4]:
            continue
        count = {"pages": chain[4], "unreadable_pages": 0}
        if history_reason(db, key, window_identity(key), count, chain[:4], cutoff, protected_before, as_of) != REVIEW:
            continue
        updates = []
        bytes_removed = raw_rows = 0
        for page, payload in db.execute("SELECT page_number,rows_json FROM history_sync_pages WHERE window_key=?",
                                        (key,)):
            _, members = page_members(payload)
            raw_rows += len(members)
            bytes_removed += len(payload.encode("utf-8"))
            updates.append((retained_page(members), key, page))
        if not raw_rows:
            continue
        if apply:
            db.executemany("UPDATE history_sync_pages SET rows_json=? WHERE window_key=? AND page_number=?", updates)
        summary.update(windows=1, pages=len(updates), raw_payload_bytes=bytes_removed)
        if summary["windows"] == limit:
            break
    return dict(summary)


def closed_at(status, reason, snapshot, gps_deadline, submission_deadline):
    if status == "COMPLETED":
        return aware((snapshot.get("completion") or {}).get("completedAt"))
    if status == "CANCELLED":
        return aware(snapshot.get("cancelledAt") or (snapshot.get("safetyCancellation") or {}).get("appliedAt"))
    if status == "EXPIRED" and reason == "SUBMISSION_EXPIRED":
        return aware(submission_deadline)
    if status == "FAILED":
        if reason == "GPS_EXPIRED":
            return aware(gps_deadline)
        if reason == "OBSERVATION_EVIDENCE_INCOMPLETE":
            return aware((snapshot.get("completion") or {}).get("reconciliationDeadlineAt"))
        return aware((snapshot.get("termination") or {}).get("receivedAt"))
    return None


def compacted_ble_assessment(payload, event, binding, session, zero_rules):
    original = assess_ble_quality(event, binding, session, zero_rules=zero_rules)
    stored = decode_field_ble_assessment(payload)
    if stored != original:
        raise ValueError("Field BLE analysis input differs from the raw observation.")
    if stored is None:
        return None
    item = json.loads(payload)
    item["source_fingerprint"] = stored.fingerprint
    item["raw"]["serviceDataHash"] = ble_frame_fingerprint(item["raw"])
    del item["raw"]["serviceData"]
    return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


def observation_updates(db, *, as_of, cutoff, limit):
    required = {
        "observations": ("session_id", "event_id", "payload", "qualification", "reason"),
        "observation_audit": ("session_id", "event_id", "received_at", "stored_at", "verified_at"),
        "attempts": ("session_id", "sensor_id", "status", "reason", "snapshot", "gps_deadline", "submission_deadline"),
    }
    if any(not has_columns(db, table, columns) for table, columns in required.items()):
        return
    imported = has_columns(db, "field_ble_inputs",
                           ("session_id", "event_id", "sensor", "observed_at", "measurement_json", "assessment_json"))
    inputs = "i.sensor,i.observed_at,i.measurement_json,i.assessment_json" if imported else "NULL,NULL,NULL,NULL"
    input_join = "LEFT JOIN field_ble_inputs i ON i.session_id=o.session_id AND i.event_id=o.event_id" if imported else ""
    raw_only = ("""AND NOT EXISTS (SELECT 1 FROM observation_raw_retention r
                  WHERE r.session_id=o.session_id AND r.event_id=o.event_id)"""
                if retention_table_exists(db) else "")
    try:
        checkpoint = read_field_ble_checkpoint(db, as_of=as_of) if imported else None
    except BleCheckpointIncompatible:
        checkpoint = None
    zero_rules = read_registered_zero_rules(db, "ble") if checkpoint else {}
    selected = 0
    for (session, event_id, payload, qualification, rejected, sensor, status, reason, encoded,
         gps_deadline, submission_deadline, received, stored, verified, owner, imported_at, measure, assessment) in db.execute(f"""
        SELECT o.session_id,o.event_id,o.payload,o.qualification,o.reason,a.sensor_id,a.status,a.reason,a.snapshot,
               a.gps_deadline,a.submission_deadline,v.received_at,v.stored_at,v.verified_at,{inputs}
        FROM observations o JOIN observation_audit v ON v.session_id=o.session_id AND v.event_id=o.event_id
        JOIN attempts a ON a.session_id=o.session_id {input_join}
        WHERE a.status IN ('COMPLETED','CANCELLED','EXPIRED','FAILED')
          AND julianday(v.stored_at)<=julianday(?) {raw_only}
        ORDER BY v.stored_at,o.session_id,o.event_id
    """, (stamp(cutoff),)):
        try:
            event, snapshot = loads_object(payload), loads_object(encoded)
            if (event is None or snapshot is None or event.get("eventId") != event_id
                    or type(event.get("offsetMs")) is not int or event["offsetMs"] < 0):
                continue
            closed = closed_at(status, reason, snapshot, gps_deadline, submission_deadline)
            observed = aware(event.get("observedAt"))
            received, stored, verified = aware(received), aware(stored), aware(verified)
            if (None in (closed, observed, received, stored, verified)
                    or not observed <= received <= verified <= stored < cutoff
                    or not observed <= closed < cutoff):
                continue
            if rejected is None and (qualification not in QUALIFICATIONS or event.get("sensorId") != sensor):
                continue
            compacted_assessment = None
            if rejected is None and qualification == "ACTIVE_QUALIFIED":
                if (not checkpoint or owner != sensor or aware(imported_at) != observed
                        or checkpoint.refreshed_at < observed):
                    continue
                binding = snapshot.get("sensorBinding")
                if decode_field_ble_measurement(measure) != measurement_time_evidence(event, binding, session):
                    continue
                compacted_assessment = compacted_ble_assessment(assessment, event, binding, session, zero_rules)
            if assessment is not None and compacted_assessment is None:
                continue
            summary = {field: event[field] for field in OBSERVATION_FIELDS if field in event}
            yield (session, event_id, payload_fingerprint(payload),
                   json.dumps(summary, ensure_ascii=False, separators=(",", ":")),
                   compacted_assessment, len(payload.encode("utf-8")) + len((assessment or "").encode("utf-8")))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue
        selected += 1
        if selected == limit:
            return


def compact_observations(db, *, as_of, cutoff, limit, apply):
    updates = list(observation_updates(db, as_of=as_of, cutoff=cutoff, limit=limit))
    if updates and apply:
        prepare_observation_retention(db)
        db.executemany("""INSERT INTO observation_raw_retention
                          (session_id,event_id,payload_sha256,compacted_at) VALUES (?,?,?,?)""",
                       [(session, event, digest, stamp(as_of)) for session, event, digest, *_ in updates])
        db.executemany("UPDATE observations SET payload=? WHERE session_id=? AND event_id=?",
                       [(summary, session, event) for session, event, _, summary, _, _ in updates])
        assessments = [(assessment, session, event) for session, event, _, _, assessment, _ in updates
                       if assessment is not None]
        if assessments:
            db.executemany("UPDATE field_ble_inputs SET assessment_json=? WHERE session_id=? AND event_id=?",
                           assessments)
    return {"observations": len(updates), "raw_payload_bytes": sum(row[-1] for row in updates)}


def run_cleanup(db, *, as_of, days=DEFAULT_DAYS, limit=100, apply=False):
    as_of, cutoff, protected_before = retention_bounds(as_of, days)
    if not 1 <= limit <= 1000:
        raise ValueError("Use a batch limit of 1 to 1000.")
    if apply:
        db.execute("PRAGMA secure_delete=ON")
    db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
    try:
        require_policy(db)
        history = compact_history(db, as_of=as_of, cutoff=cutoff, protected_before=protected_before,
                                  limit=limit, apply=apply)
        ble = compact_observations(db, as_of=as_of, cutoff=cutoff, limit=limit, apply=apply)
        if apply:
            db.commit()
        return {"applied": apply, "cutoff_at": stamp(cutoff), "history": history, "ble": ble}
    finally:
        if db.in_transaction:
            db.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--limit", type=int, default=100, help="Maximum windows and maximum observations per run.")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        uri = args.db.resolve().as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True)) as db:
            result = run_cleanup(db, as_of=datetime.now(UTC), days=args.days, limit=args.limit, apply=args.apply)
    except (sqlite3.Error, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Raw retention aborted: {exc}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
