"""Transactional producer/read contract for KST temperature dataset repairs.

The analysis side records a version, not a publication decision. The game
backend owns review markers, pending-day selection, and immutable publication.
"""
from datetime import date, datetime, timezone
import sqlite3


TABLE = "temperature_dataset_recheck_requests"


def request_temperature_rechecks(
    db: sqlite3.Connection, days, *, requested_at: datetime,
) -> dict[date, int]:
    """Advance each affected day's revision once in the correction transaction.

    Supply only dates actually changed by this logical correction (not retries
    or dry runs). Duplicate dates in the call coalesce. A rollback also rolls
    back revision increments. Never modify collection or published basis data.
    """
    if not db.in_transaction:
        raise ValueError("Record recheck requests inside the correction transaction.")
    if not isinstance(requested_at, datetime) or requested_at.utcoffset() is None:
        raise ValueError("A timezone-aware request time is required.")
    dates = set(days)
    if any(type(day) is not date for day in dates):
        raise ValueError("Supply KST calendar dates, not timestamps.")
    if not dates:
        return {}
    stamp = requested_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        day TEXT PRIMARY KEY,
        revision INTEGER NOT NULL CHECK(revision > 0),
        requested_at TEXT NOT NULL
    )""")
    result = {}
    for day in sorted(dates):
        key = day.isoformat()
        db.execute(f"""INSERT INTO {TABLE}(day, revision, requested_at)
            VALUES (?, 1, ?) ON CONFLICT(day) DO UPDATE SET
            revision=revision+1, requested_at=excluded.requested_at""", (key, stamp))
        result[day] = db.execute(f"SELECT revision FROM {TABLE} WHERE day=?", (key,)).fetchone()[0]
    return result


def read_temperature_recheck_requests(db: sqlite3.Connection) -> dict[date, int]:
    """Read-only revisions in the caller's snapshot; missing table means none.

    The consumer can union these days with its existing pending days and put
    the revision (default 0) in its own marker. No destructive ACK or delete.
    """
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone() is None:
        return {}
    return {date.fromisoformat(day): revision
            for day, revision in db.execute(f"SELECT day,revision FROM {TABLE} ORDER BY day")}
