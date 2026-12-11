"""Collect Research Mobile history without creating Direct or game-state evidence."""

import json
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable
from urllib.error import HTTPError, URLError

from analysis_policy import bind_policy, require_policy
from analysis_requests import enqueue_analysis_recheck
from direct_history_batch import HistoryBatchResult, collect_history_batch
from direct_history_pipeline import KST, first_assessment, prepare_storage, utc
from history_database import HistoryDatabase, connect_history_database
from history_client import HistoryClient, HistoryRetryLater
from history_sync import sync_next_page
from known_sensor_issues import read_registered_temperature_rules
from measurement_quality_store import (
    initialize_quality_path, prepare_quality_storage, store_completed_quality_window,
)
from sensor_analysis.history import SENSORS, canonical_sensor


@dataclass(frozen=True)
class MobileHistoryResult:
    sensor: str
    complete: bool
    checked_at: datetime | None
    last_mobile_at: datetime | None
    error: str | None = None
    retry_after_seconds: float | None = None


def collect_mobile_window(
    db_path: HistoryDatabase,
    client: HistoryClient,
    *,
    sensor: str,
    start: datetime,
    end: datetime,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> MobileHistoryResult:
    """Resume one Mobile window using its own cursor and completion marker."""
    sensor_id = canonical_sensor(sensor)
    if sensor_id is None:
        raise ValueError("Unmanaged sensor.")
    start, end = utc(start), utc(end)
    if not timedelta(0) < end - start <= timedelta(days=7):
        raise ValueError("History window must be greater than zero and at most seven days.")
    if end > utc(clock()):
        raise ValueError("History window cannot end in the future.")
    key = json.dumps(["mobile-analysis-v1", sensor_id, start.isoformat(), end.isoformat()])

    with closing(connect_history_database(db_path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            bind_policy(db)
        # The existing assessment table stores both modes and retains first decisions.
        prepare_storage(db)
        prepare_quality_storage(db)
        db.execute("""
            CREATE TABLE IF NOT EXISTS mobile_history_windows (
                window_key TEXT PRIMARY KEY,
                sensor TEXT NOT NULL,
                end_at TEXT NOT NULL,
                last_mobile_at TEXT,
                checked_at TEXT,
                failed_at TEXT,
                error TEXT
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS mobile_history_windows_sensor_end
                ON mobile_history_windows (sensor, end_at)
        """)
        with db:
            initialize_quality_path(db, sensor_id, "mobile")
            db.execute(
                "INSERT OR IGNORE INTO mobile_history_windows (window_key, sensor, end_at) VALUES (?, ?, ?)",
                (key, sensor_id, end.isoformat()),
            )
        measured, checked = db.execute(
            "SELECT last_mobile_at, checked_at FROM mobile_history_windows WHERE window_key=?",
            (key,),
        ).fetchone()
        if checked is not None:
            return MobileHistoryResult(
                sensor_id, True, datetime.fromisoformat(checked),
                datetime.fromisoformat(measured) if measured else None,
            )

    def fetch_page(cursor):
        return client.fetch_page(
            sensor=sensor_id, mode="mobile", cursor=cursor,
            start=start.astimezone(KST).isoformat(), end=end.astimezone(KST).isoformat(),
        )

    def store_assessments(db, page_number, rows):
        require_policy(db)
        evaluated_at = utc(clock())
        temperature_rules = read_registered_temperature_rules(db, "direct", "mobile")
        (stamp,) = db.execute(
            "SELECT last_mobile_at FROM mobile_history_windows WHERE window_key=?", (key,),
        ).fetchone()
        latest = datetime.fromisoformat(stamp) if stamp else None
        for index, row in enumerate(rows):
            row_sensor, mode, measured, errors = first_assessment(
                db, row, key, page_number, index, evaluated_at,
                temperature_rules=temperature_rules,
            )
            if row_sensor != sensor_id or mode != "mobile" or not measured or json.loads(errors):
                continue
            at = datetime.fromisoformat(measured)
            if start <= at < end and (latest is None or at > latest):
                latest = at
        db.execute(
            "UPDATE mobile_history_windows SET last_mobile_at=? WHERE window_key=?",
            (latest.isoformat() if latest else None, key),
        )

    def unavailable(message, retry_after_seconds=None):
        with closing(connect_history_database(db_path)) as db, db:
            require_policy(db)
            db.execute(
                """UPDATE mobile_history_windows SET failed_at=?, error=?
                   WHERE window_key=? AND checked_at IS NULL""",
                (utc(clock()).isoformat(), message, key),
            )
            (stamp,) = db.execute(
                "SELECT last_mobile_at FROM mobile_history_windows WHERE window_key=?", (key,),
            ).fetchone()
        return MobileHistoryResult(
            sensor_id, False, None, datetime.fromisoformat(stamp) if stamp else None,
            message, retry_after_seconds,
        )

    try:
        while sync_next_page(db_path, key, fetch_page, store_assessments=store_assessments) is not None:
            pass
    except HistoryRetryLater as exc:
        return unavailable(f"HTTP {exc.status}", exc.delay)
    except HTTPError as exc:
        return unavailable(f"HTTP {exc.code}")
    except (URLError, OSError):
        return unavailable("HISTORY_CONNECTION_FAILED")
    except (ValueError, TypeError):
        return unavailable("INVALID_HISTORY_RESPONSE")

    checked_at = utc(clock())
    with closing(connect_history_database(db_path)) as db, db:
        require_policy(db)
        store_completed_quality_window(db, sensor_id, "mobile", key, checked_at)
        db.execute(
            """UPDATE mobile_history_windows SET checked_at=?, failed_at=NULL, error=NULL
               WHERE window_key=?""",
            (checked_at.isoformat(), key),
        )
        enqueue_analysis_recheck(db, sensor_id=sensor_id, kind="MOBILE_HISTORY",
                                 event_key=key, requested_at=checked_at)
        (stamp,) = db.execute(
            "SELECT last_mobile_at FROM mobile_history_windows WHERE window_key=?", (key,),
        ).fetchone()
    return MobileHistoryResult(
        sensor_id, True, checked_at, datetime.fromisoformat(stamp) if stamp else None,
    )


def collect_mobile_batch(
    db_path: HistoryDatabase,
    client: HistoryClient,
    *,
    start: datetime,
    end: datetime,
    sensors: Iterable[str] = SENSORS,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> HistoryBatchResult[MobileHistoryResult]:
    return collect_history_batch(
        db_path, client, collect_window=collect_mobile_window, mode="mobile",
        start=start, end=end, sensors=sensors, clock=clock,
    )
