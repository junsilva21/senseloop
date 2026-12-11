"""Transactional analysis requests shared by HTTP and Research ingestion."""
import sqlite3
from datetime import datetime, timezone

from sensor_analysis.history import canonical_sensor

UTC = timezone.utc
KINDS = frozenset({"OBSERVATION", "VERIFIED_NEGATIVE", "NEGATIVE_RETRACTED", "FINAL_COMPLETION",
                   "DIRECT_HISTORY", "MOBILE_HISTORY"})


class AnalysisRequestConflict(ValueError):
    pass


def utc(value):
    if value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required.")
    return value.astimezone(UTC)


def stamp(value):
    return utc(value).isoformat(timespec="microseconds")


def prepare_analysis_queue(db):
    """No commits: safe to call inside the source transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_requests (
        kind TEXT NOT NULL, event_key TEXT NOT NULL, sensor_id TEXT NOT NULL,
        requested_at TEXT NOT NULL, processed_at TEXT,
        retry_at TEXT, last_error TEXT,
        PRIMARY KEY(kind,event_key)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS analysis_recheck_pending
        ON analysis_recheck_requests(requested_at,kind,event_key)
        WHERE processed_at IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_control (
        id INTEGER PRIMARY KEY CHECK(id=1), last_full_at TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_progress (
        sensor_id TEXT PRIMARY KEY, evaluated_at TEXT NOT NULL,
        analysis_rule_version TEXT NOT NULL,
        ble_checkpoint_at TEXT, ble_checkpoint_error TEXT
    )""")


def enqueue_analysis_recheck(db: sqlite3.Connection, *, sensor_id: str, kind: str,
                             event_key: str, requested_at: datetime) -> bool:
    """Request evaluation as part of the transaction persisting verified source.

    event_key is the stable server identity (e.g. session/event pair, session
    ID for verification/completion, or the complete history window identity).
    Identical replay is a no-op even after processing. Conflicting sensor
    ownership is rejected. The caller commits/rolls back, never this function.
    """
    sensor = canonical_sensor(sensor_id)
    if sensor is None or kind not in KINDS or not isinstance(event_key,str) or not event_key.strip() or len(event_key)>2048:
        raise ValueError("Invalid analysis request identity.")
    requested = stamp(requested_at)
    if not db.in_transaction:
        raise ValueError("Enqueue inside the transaction storing the source event.")
    prepare_analysis_queue(db)
    existing = db.execute("""SELECT sensor_id FROM analysis_recheck_requests
                            WHERE kind=? AND event_key=?""",(kind,event_key)).fetchone()
    if existing is not None:
        if existing[0] != sensor:
            raise AnalysisRequestConflict("Analysis event identity belongs to another sensor.")
        return False
    db.execute("""INSERT INTO analysis_recheck_requests(kind,event_key,sensor_id,requested_at)
                  VALUES(?,?,?,?)""",(kind,event_key,sensor,requested))
    return True
