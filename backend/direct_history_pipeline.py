"""Collect one sensor's Direct history window and evaluate its freshness."""

import json
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError

from analysis_policy import bind_policy, require_policy
from analysis_requests import enqueue_analysis_recheck
from direct_status import DirectReason, DirectStatus, evaluate_direct
from history_database import HistoryDatabase, connect_history_database
from history_client import HistoryClient, HistoryRetryLater
from history_sync import sync_next_page
from known_sensor_issues import apply_registered_temperature_rule, read_registered_temperature_rules
from measurement_quality_store import (
    initialize_quality_path, prepare_quality_storage, store_completed_quality_window,
)
from sensor_analysis.history import assess_history, canonical_sensor, history_row_fingerprint
from worker_lock import HistoryOwnerUnavailable, history_owner


KST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class DirectHistoryResult:
    sensor: str
    complete: bool
    status: DirectStatus
    checked_at: datetime | None
    last_direct_at: datetime | None
    error: str | None = None
    retry_after_seconds: float | None = None


def utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("A timezone is required.")
    return value.astimezone(timezone.utc)


def prepare_storage(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS direct_history_windows (
            window_key TEXT PRIMARY KEY,
            sensor TEXT NOT NULL,
            end_at TEXT NOT NULL,
            last_direct_at TEXT,
            checked_at TEXT,
            reason TEXT
        );
        CREATE INDEX IF NOT EXISTS direct_history_windows_sensor_end
            ON direct_history_windows (sensor, end_at);
        CREATE TABLE IF NOT EXISTS direct_history_assessments (
            fingerprint TEXT PRIMARY KEY,
            window_key TEXT NOT NULL,
            page_number INTEGER NOT NULL,
            row_index INTEGER NOT NULL,
            sensor TEXT,
            mode TEXT,
            measured_at TEXT,
            evaluated_at TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            input_errors TEXT NOT NULL,
            temperature TEXT NOT NULL,
            gas TEXT NOT NULL,
            gas_kind TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS direct_history_assessments_sensor_time
            ON direct_history_assessments (sensor, mode, measured_at);
        CREATE TABLE IF NOT EXISTS direct_history_failures (
            window_key TEXT PRIMARY KEY,
            failed_at TEXT NOT NULL,
            error TEXT NOT NULL
        );
    """)


def first_assessment(db, row, window_key, page_number, row_index, evaluated_at, *, temperature_rules=None):
    """Retain the decision made when identical raw data was first ingested."""
    fingerprint = history_row_fingerprint(row)
    saved = db.execute(
        "SELECT sensor, mode, measured_at, input_errors "
        "FROM direct_history_assessments WHERE fingerprint = ?",
        (fingerprint,),
    ).fetchone()
    if saved is not None:
        return saved

    checked = assess_history(row, evaluated_at)
    if temperature_rules:
        checked = apply_registered_temperature_rule(checked, temperature_rules)
    measured_at = checked.measured_at.isoformat() if checked.measured_at is not None else None
    errors = json.dumps(checked.input_errors, ensure_ascii=False)
    db.execute(
        """
        INSERT INTO direct_history_assessments (
            fingerprint, window_key, page_number, row_index, sensor, mode,
            measured_at, evaluated_at, rule_version, input_errors, temperature, gas, gas_kind
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fingerprint, window_key, page_number, row_index, checked.sensor, checked.mode,
            measured_at, checked.evaluated_at.isoformat(), checked.rule_version, errors,
            json.dumps(asdict(checked.temperature), default=str, ensure_ascii=False),
            json.dumps(asdict(checked.gas), default=str, ensure_ascii=False),
            checked.gas_kind,
        ),
    )
    return checked.sensor, checked.mode, measured_at, errors


def latest_contiguous_measurement(db, sensor, window_key, checked_at):
    """Walk backward through completed coverage without crossing an unchecked interval."""
    _, _, start, end = json.loads(window_key)
    covered_from = datetime.fromisoformat(start)
    latest = None
    for prior_start, prior_end, measured in db.execute(
        """SELECT json_extract(window_key, '$[2]'), end_at, last_direct_at
           FROM direct_history_windows
           WHERE sensor=? AND end_at<=? AND checked_at<=? AND window_key<>?
           ORDER BY end_at DESC""",
        (sensor, end, checked_at.isoformat(), window_key),
    ):
        prior_end = datetime.fromisoformat(prior_end)
        if prior_end < covered_from or (latest is not None and prior_end <= latest):
            break
        covered_from = min(covered_from, datetime.fromisoformat(prior_start))
        if measured is not None:
            measured_at = datetime.fromisoformat(measured)
            if latest is None or measured_at > latest:
                latest = measured_at
    return latest


def completed_result(db, sensor, window_key, measured_at, checked_at, previous_reason):
    if measured_at is None:
        measured_at = latest_contiguous_measurement(db, sensor, window_key, checked_at)
    _, _, _, end = json.loads(window_key)
    # Only the interval ending at end is verified. Request and storage latency
    # after that boundary does not provide evidence of a sensor gap.
    status = evaluate_direct(
        evaluated_at=datetime.fromisoformat(end), last_direct_at=measured_at,
        latest_available=True, previous_reason=previous_reason,
    )
    return DirectHistoryResult(sensor, True, status, checked_at, measured_at)


def saved_result(db, sensor, window_key, row):
    measured, checked, reason = row
    return completed_result(
        db, sensor, window_key, datetime.fromisoformat(measured) if measured else None,
        datetime.fromisoformat(checked), DirectReason(reason) if reason else None,
    )


def collect_direct_window(
    db_path: HistoryDatabase,
    client: HistoryClient,
    *,
    sensor: str,
    start: datetime,
    end: datetime,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> DirectHistoryResult:
    """Resume a fixed [start, end) window; evaluate only after the final page."""
    sensor_id = canonical_sensor(sensor)
    if sensor_id is None:
        raise ValueError("Unmanaged sensor.")
    start, end = utc(start), utc(end)
    if not timedelta(0) < end - start <= timedelta(days=7):
        raise ValueError("History window must be greater than zero and at most seven days.")
    if end > utc(clock()):
        raise ValueError("History window cannot end in the future.")
    # Older raw-only collection keys remain usable by history_sync.
    window_key = json.dumps(["direct-analysis-v1", sensor_id, start.isoformat(), end.isoformat()])
    end_at = end.isoformat()

    with closing(connect_history_database(db_path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            bind_policy(db)
        prepare_storage(db)
        prepare_quality_storage(db)
        with db:
            initialize_quality_path(db, sensor_id, "direct")
            db.execute(
                "INSERT INTO direct_history_windows (window_key, sensor, end_at) "
                "VALUES (?, ?, ?) ON CONFLICT(window_key) DO NOTHING",
                (window_key, sensor_id, end_at),
            )
        finished = db.execute(
            "SELECT last_direct_at, checked_at, reason FROM direct_history_windows "
            "WHERE window_key = ? AND checked_at IS NOT NULL",
            (window_key,),
        ).fetchone()
        if finished is not None:
            return saved_result(db, sensor_id, window_key, finished)
        previous = db.execute(
            "SELECT last_direct_at, checked_at, reason, window_key FROM direct_history_windows "
            "WHERE sensor = ? AND end_at <= ? AND checked_at IS NOT NULL "
            "ORDER BY end_at DESC, checked_at DESC, window_key DESC LIMIT 1",
            (sensor_id, end_at),
        ).fetchone()
        previous_result = saved_result(db, sensor_id, previous[3], previous[:3]) if previous else None

    previous_reason = previous_result.status.reason if previous_result is not None else None

    def fetch_page(cursor):
        return client.fetch_page(
            sensor=sensor_id, mode="direct", cursor=cursor,
            start=start.astimezone(KST).isoformat(), end=end.astimezone(KST).isoformat(),
        )

    def store_assessments(db, page_number, rows):
        require_policy(db)
        evaluated_at = utc(clock())
        temperature_rules = read_registered_temperature_rules(db, "direct", "mobile")
        (latest,) = db.execute(
            "SELECT last_direct_at FROM direct_history_windows WHERE window_key = ?",
            (window_key,),
        ).fetchone()
        last_at = datetime.fromisoformat(latest) if latest else None
        for row_index, row in enumerate(rows):
            row_sensor, mode, stamp, errors = first_assessment(
                db, row, window_key, page_number, row_index, evaluated_at,
                temperature_rules=temperature_rules,
            )
            if row_sensor != sensor_id or mode != "direct" or not stamp or json.loads(errors):
                continue
            measured_at = datetime.fromisoformat(stamp)
            if start <= measured_at < end and (last_at is None or measured_at > last_at):
                last_at = measured_at
        db.execute(
            "UPDATE direct_history_windows SET last_direct_at = ? WHERE window_key = ?",
            (last_at.isoformat() if last_at is not None else None, window_key),
        )

    def unavailable(message: str, retry_after_seconds: float | None = None):
        failed_at = utc(clock())
        with closing(connect_history_database(db_path)) as db, db:
            require_policy(db)
            db.execute(
                """INSERT INTO direct_history_failures (window_key, failed_at, error)
                   SELECT window_key, ?, ? FROM direct_history_windows
                   WHERE window_key = ? AND checked_at IS NULL
                   ON CONFLICT(window_key) DO UPDATE SET
                       failed_at = excluded.failed_at, error = excluded.error
                   WHERE excluded.failed_at >= direct_history_failures.failed_at""",
                (failed_at.isoformat(), message, window_key),
            )
        status = evaluate_direct(
            evaluated_at=failed_at, last_direct_at=None,
            latest_available=False, previous_reason=previous_reason,
        )
        return DirectHistoryResult(
            sensor_id, False, status,
            previous_result.checked_at if previous_result is not None else None,
            previous_result.last_direct_at if previous_result is not None else None,
            message, retry_after_seconds,
        )

    try:
        while sync_next_page(
            db_path, window_key, fetch_page, store_assessments=store_assessments,
        ) is not None:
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
        (latest,) = db.execute(
            "SELECT last_direct_at FROM direct_history_windows WHERE window_key = ?",
            (window_key,),
        ).fetchone()
        measured_at = datetime.fromisoformat(latest) if latest else None
        result = completed_result(db, sensor_id, window_key, measured_at, checked_at, previous_reason)
        reason = result.status.reason
        store_completed_quality_window(db, sensor_id, "direct", window_key, checked_at)
        db.execute(
            "UPDATE direct_history_windows SET checked_at = ?, reason = ? WHERE window_key = ?",
            (checked_at.isoformat(), reason.value if reason is not None else None, window_key),
        )
        db.execute("DELETE FROM direct_history_failures WHERE window_key = ?", (window_key,))
        enqueue_analysis_recheck(db, sensor_id=sensor_id, kind="DIRECT_HISTORY",
                                 event_key=window_key, requested_at=checked_at)
    return result


def main() -> int:
    import argparse
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sensor", required=True, help='Sensor ID such as "sensor 01"')
    parser.add_argument("--start", required=True, type=datetime.fromisoformat)
    parser.add_argument("--end", required=True, type=datetime.fromisoformat)
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args()
    base_url = os.getenv("RESEARCH_BASE_URL")
    api_key = os.getenv("RESEARCH_API_KEY")
    if not base_url or not api_key:
        parser.error("Set RESEARCH_BASE_URL and RESEARCH_API_KEY before collecting history.")

    # Use the same persistent cooldown as the worker even for a single sensor.
    from direct_history_batch import collect_direct_batch

    try:
        path = args.db.resolve()
        with history_owner(path):
            batch = collect_direct_batch(
                path, HistoryClient(base_url, api_key),
                sensors=(args.sensor,), start=args.start, end=args.end,
            )
    except (ValueError, HistoryOwnerUnavailable) as exc:
        parser.error(str(exc))

    if not batch.results:
        print(json.dumps({
            "sensorId": batch.deferred_sensors[0], "complete": False, "latestAvailable": False,
            "reason": None, "recheckNeed": None, "lastDirectMeasuredAt": None,
            "checkedAt": None, "ageSeconds": None, "error": "HISTORY_DEFERRED",
            "retryAfterSeconds": max(0, (batch.retry_at - datetime.now(timezone.utc)).total_seconds()),
        }))
        return 1
    result = batch.results[0]

    print(json.dumps({
        "sensorId": result.sensor,
        "complete": result.complete,
        "latestAvailable": result.status.latest_available,
        "reason": result.status.reason,
        "recheckNeed": result.status.recheck_need,
        "lastDirectMeasuredAt": result.last_direct_at.isoformat() if result.last_direct_at else None,
        "checkedAt": result.checked_at.isoformat() if result.checked_at else None,
        "ageSeconds": result.status.age.total_seconds() if result.status.age is not None else None,
        "error": result.error,
        "retryAfterSeconds": result.retry_after_seconds,
    }, ensure_ascii=False))
    return int(not result.complete)


if __name__ == "__main__":
    raise SystemExit(main())
