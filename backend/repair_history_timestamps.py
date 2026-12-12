"""One-off repair of legacy Research timestamp precision errors from SQLite raw pages.

No network calls. Preview simulates the entire repair and rolls back. Apply requires
an exclusive maintenance window and a new SQLite backup. Game/BLE data are untouched.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from direct_history_pipeline import KST, completed_result, saved_result
from analysis_policy import require_policy
from history_database import ExistingHistoryDatabase, connect_history_database
from history_page_payload import page_members
from measurement_quality_store import (
    WINDOW_TABLES, initialize_quality_path, prepare_quality_storage,
)
from sensor_analysis.history import RULE_VERSION, measurement_time
from temperature_recheck_requests import request_temperature_rechecks

LEGACY_VERSION = "history-input-2026-11-24"


class RepairError(RuntimeError):
    pass


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def pending_candidates(db):
    # Keep the backlog in SQLite, rather than loading production history into RAM.
    # TEMP data never becomes a persistent schema change.
    db.execute("CREATE TEMP TABLE timestamp_repair_pending (fingerprint TEXT PRIMARY KEY)")
    db.execute("""INSERT INTO timestamp_repair_pending
        SELECT fingerprint FROM direct_history_assessments
        WHERE rule_version=? AND measured_at IS NULL AND
              EXISTS (SELECT 1 FROM json_each(input_errors) WHERE value='INVALID_TIMESTAMP')""",
        (LEGACY_VERSION,))
    return db.execute("SELECT count(*) FROM timestamp_repair_pending").fetchone()[0]


def raw_candidates(db, count):
    """Stream raw pages and resolve each legacy fingerprint once, even on retransmission."""
    if not count:
        return
    for (payload,) in db.execute("SELECT rows_json FROM history_sync_pages"):
        retained, rows = page_members(payload)
        if retained:
            continue
        refs = list(rows)
        for offset in range(0, len(refs), 400):
            chunk = refs[offset:offset+400]
            marks = ",".join("?" for _ in chunk)
            matches = db.execute(f"""SELECT a.fingerprint,a.sensor,a.mode,a.evaluated_at,a.input_errors
                FROM timestamp_repair_pending p JOIN direct_history_assessments a
                ON a.fingerprint=p.fingerprint WHERE p.fingerprint IN ({marks})""", chunk).fetchall()
            for ref, *assessment in matches:
                yield ref, assessment, rows[ref]
                db.execute("DELETE FROM timestamp_repair_pending WHERE fingerprint=?", (ref,))
                count -= 1
        if not count:
            return
    if count:
        raise RepairError(f"Missing raw source for {count} legacy assessments; no changes made.")


def window_fingerprints(db, key, checked):
    refs = set()
    count = 0
    final = False
    for page, payload, cursor in db.execute(
        """SELECT page_number,rows_json,next_cursor FROM history_sync_pages
           WHERE window_key=? ORDER BY page_number""", (key,)
    ):
        count += 1
        if page != count or final:
            raise RepairError("Broken history page chain; no changes made.")
        final = cursor is None
        _, members = page_members(payload)
        refs.update(members)
    if checked is not None and (not count or not final):
        raise RepairError("Completed window is missing raw pages; no changes made.")
    return refs


def window_latest(db, refs, sensor, mode, start, end):
    latest = None
    refs = sorted(refs)
    for offset in range(0, len(refs), 400):
        chunk = refs[offset:offset+400]
        marks = ",".join("?" for _ in chunk)
        rows = db.execute(f"""SELECT sensor,mode,measured_at,input_errors
            FROM direct_history_assessments WHERE fingerprint IN ({marks})""", chunk).fetchall()
        if len(rows) != len(chunk):
            raise RepairError("History page lacks stored assessments; no changes made.")
        for owner, path, stamp, errors in rows:
            if owner != sensor or path != mode or stamp is None or json.loads(errors):
                continue
            at = datetime.fromisoformat(stamp)
            if start <= at < end and (latest is None or at > latest):
                latest = at
    return latest


def rebuild_path(db, sensor, mode):
    """Rebuild freshness + quality from original stored windows, not today's clock."""
    table = WINDOW_TABLES[mode]
    if not exists(db, table):
        return 0
    stamp_column = "last_direct_at" if mode == "direct" else "last_mobile_at"
    windows = db.execute(f"""SELECT window_key,checked_at,{stamp_column} FROM {table}
                              WHERE sensor=?""", (sensor,)).fetchall()
    all_refs = set()
    completed = []
    for key, checked, previous_stamp in windows:
        namespace, owner, left, right = json.loads(key)
        if namespace != f"{mode}-analysis-v1" or owner != sensor:
            raise RepairError("Unexpected history window identity; no changes made.")
        start, end = datetime.fromisoformat(left), datetime.fromisoformat(right)
        refs = window_fingerprints(db, key, checked)
        latest = window_latest(db, refs, sensor, mode, start, end)
        if previous_stamp is not None and (latest is None or latest < datetime.fromisoformat(previous_stamp)):
            raise RepairError("Previously confirmed measurement source unavailable; no changes made.")
        db.execute(f"UPDATE {table} SET {stamp_column}=? WHERE window_key=?",
                   (latest.isoformat() if latest is not None else None, key))
        if checked is not None:
            all_refs.update(refs)
            completed.append((datetime.fromisoformat(checked), end, key, latest))

    prepare_quality_storage(db)
    # Do not erase durable quality history if its original evidence has expired.
    if db.execute("""SELECT 1 FROM measurement_quality_checkpoints
                     WHERE sensor=? AND mode=? AND bootstrap_incomplete<>0""",
                  (sensor, mode)).fetchone():
        raise RepairError("Affected quality history is incomplete; no changes made.")
    seen = {ref for (ref,) in db.execute("""SELECT s.fingerprint
        FROM measurement_quality_seen s JOIN direct_history_assessments a
        ON a.fingerprint=s.fingerprint WHERE a.sensor=? AND a.mode=?""", (sensor, mode))}
    if not seen.issubset(all_refs):
        raise RepairError("Affected quality evidence lacks original pages; no changes made.")

    if mode == "direct":
        # All per-window measurements are restored before evaluating freshness.
        # Preserve collection completion timestamps and chronological reason carry-over.
        previous = []
        for checked, end, key, latest in sorted(completed):
            prior = max((item for item in previous if item[0] <= end),
                        default=None, key=lambda item: (item[0], item[1], item[2]))
            reason = None
            if prior is not None:
                _, prior_checked, prior_key, prior_latest, prior_reason = prior
                reason = saved_result(
                    db, sensor, prior_key,
                    (prior_latest.isoformat() if prior_latest else None,
                     prior_checked.isoformat(), prior_reason),
                ).status.reason
            result = completed_result(db, sensor, key, latest, checked, reason)
            updated = result.status.reason.value if result.status.reason else None
            db.execute("UPDATE direct_history_windows SET reason=? WHERE window_key=?",
                       (updated, key))
            previous.append((end, checked, key, latest, updated))

    # The original quality transitions are included in the mandatory backup.
    # Reconstruct the affected Research path only; never edit field BLE or missions.
    db.execute("""DELETE FROM measurement_quality_seen WHERE fingerprint IN
        (SELECT fingerprint FROM direct_history_assessments WHERE sensor=? AND mode=?)""",
        (sensor, mode))
    db.execute("DELETE FROM measurement_quality_checkpoints WHERE sensor=? AND mode=?", (sensor, mode))
    db.execute("DELETE FROM measurement_quality_transitions WHERE sensor=? AND mode=?", (sensor, mode))
    rebuilt = initialize_quality_path(db, sensor, mode)
    if rebuilt is not None and rebuilt.bootstrap_incomplete:
        raise RepairError("Quality replay could not restore the complete source; no changes made.")
    return len(windows)


def repair(db):
    """Caller owns a single explicit transaction. Do not commit here."""
    require_policy(db)
    if not all(exists(db, table) for table in ("direct_history_assessments", "history_sync_pages")):
        raise RepairError("Research history tables are missing; confirm the database path.")
    count = pending_candidates(db)
    affected = set()
    recheck_days = set()
    restored = 0
    still_invalid = 0
    future = 0
    repair_time = datetime.now(timezone.utc)
    repaired_at = repair_time.isoformat()
    db.execute("""CREATE TABLE IF NOT EXISTS history_timestamp_repairs (
        fingerprint TEXT PRIMARY KEY, repaired_at TEXT NOT NULL,
        previous_rule_version TEXT NOT NULL, previous_input_errors TEXT NOT NULL,
        measured_at TEXT NOT NULL, new_rule_version TEXT NOT NULL, new_input_errors TEXT NOT NULL
    )""")
    for ref, (sensor, mode, evaluated, errors_json), raw in raw_candidates(db, count):
        evaluated_at = datetime.fromisoformat(evaluated)
        at, error = measurement_time(raw.get("timestamp"), evaluated_at)
        if at is None:
            still_invalid += 1
            continue
        errors = [code for code in json.loads(errors_json) if code != "INVALID_TIMESTAMP"]
        if error:
            errors.append(error)
            future += 1
        elif not errors:
            restored += 1
            if sensor is not None and mode == "direct":
                recheck_days.add(at.astimezone(KST).date())
        stamp = at.isoformat()
        new_errors = json.dumps(errors, ensure_ascii=False)
        db.execute("""INSERT INTO history_timestamp_repairs VALUES (?,?,?,?,?,?,?)""",
                   (ref, repaired_at, LEGACY_VERSION, errors_json, stamp, RULE_VERSION, new_errors))
        db.execute("""UPDATE direct_history_assessments
                       SET measured_at=?,input_errors=?,rule_version=? WHERE fingerprint=?""",
                   (stamp, new_errors, RULE_VERSION, ref))
        if sensor is not None and mode in WINDOW_TABLES:
            affected.add((sensor, mode))

    if affected and exists(db, "measurement_quality_seen"):
        if db.execute("""SELECT 1 FROM measurement_quality_seen s
                         LEFT JOIN direct_history_assessments a ON a.fingerprint=s.fingerprint
                         WHERE a.fingerprint IS NULL LIMIT 1""").fetchone():
            raise RepairError("Retained quality evidence lacks original assessments; no changes made.")
    windows = sum(rebuild_path(db, sensor, mode) for sensor, mode in sorted(affected))
    revisions = request_temperature_rechecks(db, recheck_days, requested_at=repair_time)
    return {
        "temperatureRecheckDays": [day.isoformat() for day in revisions],
        "legacyCandidates": count,
        "timestampReassessed": count - still_invalid,
        "usableTimestampAndIdentity": restored,
        "futureTimestampQuarantined": future,
        "remainingInvalidTimestamp": still_invalid,
        "affectedPaths": len(affected),
        "rebuiltWindows": windows,
    }


def backup_database(source, path):
    """Exclusive new file; preserve existing backups and permissions."""
    path = path.absolute()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as destination:
        source.backup(destination)
        if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RepairError("SQLite backup integrity check failed.")


def run(path, *, apply=False, backup=None):
    if apply != (backup is not None):
        raise RepairError("--apply requires --backup with a new path; preview takes neither.")
    if backup is not None and path.resolve() == backup.resolve():
        raise RepairError("Backup must differ from the source DB.")
    with closing(connect_history_database(ExistingHistoryDatabase(path.absolute()))) as db:
        if apply:
            # All writers must be stopped first (see deployment guide).
            backup_database(db, backup)
        db.execute("BEGIN IMMEDIATE")
        try:
            report = repair(db)
            if apply:
                db.commit()
            else:
                db.rollback()
        except BaseException:
            db.rollback()
            raise
    return {"applied": apply, **report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    try:
        report = run(args.db, apply=args.apply, backup=args.backup)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"Timestamp repair failed: {exc}\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
