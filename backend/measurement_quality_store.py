"""Durable, incremental quality checkpoints for completed Research history windows.

No external calls. The single history worker owns writes; a completed window
and its quality checkpoint/history are committed in the same SQLite transaction.
"""

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal

from analysis_policy import require_policy
from history_page_payload import page_members
from sensor_analysis.history import Field, HistoryRow, number
from sensor_analysis.quality import (
    RULE_VERSION, QualityEvidence, QualityReason, QualityReport, QualityScope,
    QualitySnapshot, QualityTransition, evaluate_measurement_quality,
)

WINDOW_TABLES = {"direct": "direct_history_windows", "mobile": "mobile_history_windows"}


@dataclass(frozen=True)
class StoredQuality:
    report: QualityReport
    bootstrap_incomplete: bool


class MissingQualitySource(RuntimeError):
    """A completed window is missing its persisted source pages or assessments."""


def _stamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _json(value) -> str:
    def encode(item):
        if isinstance(item, datetime):
            return _stamp(item)
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(type(item).__name__)
    return json.dumps(value, default=encode, ensure_ascii=False, separators=(",", ":"))


def _stamp_or_none(value):
    return datetime.fromisoformat(value) if value is not None else None


def _evidence(item):
    return QualityEvidence(
        _stamp_or_none(item["measured_at"]), datetime.fromisoformat(item["evaluated_at"]),
        tuple(item["fingerprints"]), tuple(item["errors"]), number(item["value"]),
        item["ambiguous"],
    )


def _evidence_list(items):
    return tuple(_evidence(item) for item in items)


def _reason(item):
    return QualityReason(item["code"], item["state"], item["need_level"],
                         datetime.fromisoformat(item["activated_at"]),
                         datetime.fromisoformat(item["confirmed_at"]),
                         _evidence_list(item["evidence"]))


def _load_report(evaluated_at, rule_version, payload):
    snapshots = {}
    for item in json.loads(payload):
        scope = QualityScope(**item["scope"])
        snapshots[scope] = QualitySnapshot(scope, _evidence_list(item["latest"]),
                                           tuple(_reason(r) for r in item["reasons"]))
    return QualityReport(datetime.fromisoformat(evaluated_at), snapshots, (), rule_version)


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def prepare_quality_storage(db):
    # Do not use executescript: it would implicitly commit the caller's transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS measurement_quality_checkpoints (
        sensor TEXT NOT NULL, mode TEXT NOT NULL, evaluated_at TEXT NOT NULL,
        rule_version TEXT NOT NULL, snapshots_json TEXT NOT NULL,
        bootstrap_incomplete INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(sensor, mode)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS measurement_quality_seen (
        fingerprint TEXT PRIMARY KEY
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS measurement_quality_transitions (
        id INTEGER PRIMARY KEY, sensor TEXT NOT NULL, mode TEXT NOT NULL,
        metric TEXT NOT NULL, code TEXT NOT NULL, action TEXT NOT NULL,
        evaluated_at TEXT NOT NULL, rule_version TEXT NOT NULL, evidence_json TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS measurement_quality_transitions_sensor_time
        ON measurement_quality_transitions(sensor, evaluated_at DESC, id DESC)""")


def _checkpoint(db, sensor, mode):
    row = db.execute("""SELECT evaluated_at, rule_version, snapshots_json, bootstrap_incomplete
        FROM measurement_quality_checkpoints WHERE sensor=? AND mode=?""",
        (sensor, mode)).fetchone()
    return StoredQuality(_load_report(*row[:3]), bool(row[3])) if row else None


def read_quality_checkpoints(db, *, as_of):
    """Read-only admin access. Missing schema or incompatible version stays unknown."""
    require_policy(db)
    if not _exists(db, "measurement_quality_checkpoints"):
        return {}
    return {
        (sensor, mode): StoredQuality(_load_report(at, version, payload), bool(incomplete))
        for sensor, mode, at, version, payload, incomplete in db.execute(
            """SELECT sensor, mode, evaluated_at, rule_version, snapshots_json,
                       bootstrap_incomplete FROM measurement_quality_checkpoints
               WHERE evaluated_at<=? AND rule_version=?""", (_stamp(as_of), RULE_VERSION))
    }


def read_recent_quality_transitions(db, sensor, *, as_of, limit=20):
    if not _exists(db, "measurement_quality_transitions"):
        return ()
    return tuple(
        (QualityTransition(QualityScope(sensor, mode, metric), code, action,
                           datetime.fromisoformat(at), _evidence_list(json.loads(payload))), version)
        for mode, metric, code, action, at, payload, version in db.execute(
            """SELECT mode, metric, code, action, evaluated_at, evidence_json, rule_version
               FROM measurement_quality_transitions WHERE sensor=? AND evaluated_at<=?
               ORDER BY evaluated_at DESC, id DESC LIMIT ?""", (sensor, _stamp(as_of), limit))
    )


def _store_report(db, sensor, mode, report, incomplete):
    db.execute("""INSERT INTO measurement_quality_checkpoints
        (sensor,mode,evaluated_at,rule_version,snapshots_json,bootstrap_incomplete)
        VALUES (?,?,?,?,?,?) ON CONFLICT(sensor,mode) DO UPDATE SET
        evaluated_at=excluded.evaluated_at, rule_version=excluded.rule_version,
        snapshots_json=excluded.snapshots_json, bootstrap_incomplete=excluded.bootstrap_incomplete""",
        (sensor, mode, _stamp(report.evaluated_at), report.rule_version,
         _json([asdict(item) for item in report.snapshots.values()]), int(incomplete)))
    db.executemany("""INSERT INTO measurement_quality_transitions
        (sensor,mode,metric,code,action,evaluated_at,rule_version,evidence_json)
        VALUES (?,?,?,?,?,?,?,?)""", [
        (t.scope.sensor, t.scope.mode, t.scope.metric, t.code, t.action, _stamp(t.at),
         report.rule_version, _json([asdict(e) for e in t.evidence]))
        for t in report.transitions
    ])


def _field(payload):
    item = json.loads(payload)
    return Field(number(item["value"]), item["unit"], item["error"])


def _window_rows(db, sensor, mode, key, checked_at):
    """Use actual source-page membership, never the assessment's first window alone."""
    namespace, owner, start_text, end_text = json.loads(key)
    if namespace != f"{mode}-analysis-v1" or owner != sensor:
        raise MissingQualitySource("Unexpected history window identity.")
    start, end = datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)
    if end > checked_at or start >= end:
        raise MissingQualitySource("Invalid history window bounds.")
    if not _exists(db, "history_sync_pages"):
        raise MissingQualitySource("History pages unavailable.")
    raws = {}
    final = False
    count = 0
    for page, payload, cursor in db.execute(
        """SELECT page_number,rows_json,next_cursor FROM history_sync_pages
           WHERE window_key=? ORDER BY page_number""", (key,)
    ):
        count += 1
        if page != count or final:
            raise MissingQualitySource("Incomplete cursor chain.")
        final = cursor is None
        try:
            _, members = page_members(payload)
        except (ValueError, TypeError, RecursionError) as exc:
            raise MissingQualitySource("Unreadable history page.") from exc
        raws.update(members)
    if count == 0 or not final:
        raise MissingQualitySource("Final history page unavailable.")

    result = []
    fingerprints = list(raws)
    for offset in range(0, len(fingerprints), 400):
        chunk = fingerprints[offset:offset+400]
        marks = ",".join("?" for _ in chunk)
        # Ignore inputs already accepted; the durable fingerprint ledger survives raw retention.
        rows = db.execute(f"""SELECT a.fingerprint,a.sensor,a.mode,a.measured_at,a.evaluated_at,
                    a.input_errors,a.temperature,a.gas,a.gas_kind,a.rule_version
               FROM direct_history_assessments a
               WHERE a.fingerprint IN ({marks})""", chunk).fetchall()
        found = {row[0] for row in rows}
        if found != set(chunk):
            raise MissingQualitySource("Stored preprocessing assessment unavailable.")
        seen = {row[0] for row in db.execute(f"""SELECT fingerprint
            FROM measurement_quality_seen WHERE fingerprint IN ({marks})""", chunk)}
        for fingerprint, owner, path, measured, evaluated, errors, temp, gas, kind, version in rows:
            if fingerprint in seen or owner != sensor or path != mode:
                continue
            stamp = _stamp_or_none(measured)
            first_evaluated_at = datetime.fromisoformat(evaluated)
            if first_evaluated_at > checked_at:
                raise MissingQualitySource("First assessment is newer than collection completion.")
            errors = tuple(json.loads(errors))
            time_error = bool(set(errors) & {"INVALID_TIMESTAMP", "FUTURE_TIMESTAMP"})
            if not time_error and (stamp is None or not start <= stamp < end):
                continue
            if not time_error and errors:
                continue
            # The original validity/error decision remains immutable. For the quality
            # rule, evidence becomes available only when the whole window completes.
            result.append(HistoryRow(raws[fingerprint] or {}, owner, path, stamp, checked_at,
                                     errors, _field(temp), _field(gas), kind, version,
                                     source_fingerprint=fingerprint))
    return result


def _apply_window(db, sensor, mode, key, checked_at, previous):
    rows = _window_rows(db, sensor, mode, key, checked_at)
    report = evaluate_measurement_quality(
        rows, as_of=checked_at, previous=previous.report if previous else None)
    db.executemany("INSERT INTO measurement_quality_seen(fingerprint) VALUES (?)",
                   [(row.fingerprint,) for row in rows])
    incomplete = previous.bootstrap_incomplete if previous else False
    _store_report(db, sensor, mode, report, incomplete)
    return StoredQuality(report, incomplete)


def initialize_quality_path(db, sensor, mode):
    """One-time replay of old, completed windows, in completion order."""
    previous = _checkpoint(db, sensor, mode)
    if previous is not None:
        return previous
    table = WINDOW_TABLES[mode]
    if not _exists(db, table):
        return None
    windows = db.execute(f"""SELECT window_key,checked_at FROM {table}
        WHERE sensor=? AND checked_at IS NOT NULL""", (sensor,)).fetchall()
    windows.sort(key=lambda row: (datetime.fromisoformat(row[1]), row[0]))
    incomplete = False
    for key, at in windows:
        checked_at = datetime.fromisoformat(at)
        try:
            previous = _apply_window(db, sensor, mode, key, checked_at, previous)
        except MissingQualitySource:
            # Old raw data may have expired. Never invent a normal recovery from a gap.
            incomplete = True
    if windows:
        if previous is None:
            previous = StoredQuality(QualityReport(datetime.fromisoformat(windows[-1][1]), {}, ()), True)
        if incomplete:
            _store_report(db, sensor, mode,
                          QualityReport(previous.report.evaluated_at, previous.report.snapshots, ()), True)
            previous = StoredQuality(previous.report, True)
    return previous


def store_completed_quality_window(db, sensor, mode, key, checked_at):
    """Called before writing the window's completion marker, in the same transaction."""
    previous = initialize_quality_path(db, sensor, mode)
    return _apply_window(db, sensor, mode, key, checked_at, previous)
