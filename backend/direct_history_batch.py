"""Run Direct history collection sequentially for a fixed window."""

import argparse
import json
import os
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Generic, Iterable, Protocol, TypeVar

from direct_history_pipeline import DirectHistoryResult, collect_direct_window, utc
from history_database import HistoryDatabase, connect_history_database
from history_client import HISTORY_OUTAGE_WAIT_SECONDS, HistoryClient
from sensor_analysis.history import SENSORS, canonical_sensor


class CollectedWindow(Protocol):
    @property
    def complete(self) -> bool: ...

    @property
    def retry_after_seconds(self) -> float | None: ...

    @property
    def error(self) -> str | None: ...


WindowResult = TypeVar("WindowResult", bound=CollectedWindow)


@dataclass(frozen=True)
class HistoryBatchResult(Generic[WindowResult]):
    results: tuple[WindowResult, ...]
    deferred_sensors: tuple[str, ...]
    retry_at: datetime | None = None

    @property
    def complete(self) -> bool:
        return not self.deferred_sensors and all(result.complete for result in self.results)


def batch_sensor_ids(sensors: Iterable[str]) -> tuple[str, ...]:
    sensor_ids: dict[str, None] = {}
    for name in sensors:
        sensor = canonical_sensor(name)
        if sensor is None:
            raise ValueError(f"Unmanaged sensor: {name!r}")
        sensor_ids[sensor] = None
    if not sensor_ids:
        raise ValueError("Select at least one sensor.")
    return tuple(sensor_ids)


@dataclass(frozen=True)
class DirectBatchResult(HistoryBatchResult[DirectHistoryResult]):
    pass


def defer_direct(db, sensors, end, now):
    """Record unattempted Direct coverage without inventing a failed request."""
    if not sensors:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS direct_history_deferrals (
        sensor TEXT NOT NULL, end_at TEXT NOT NULL, deferred_at TEXT NOT NULL,
        PRIMARY KEY(sensor, end_at)
    )""")
    db.executemany("""INSERT INTO direct_history_deferrals(sensor,end_at,deferred_at)
                      VALUES (?,?,?) ON CONFLICT(sensor,end_at) DO NOTHING""",
                   ((sensor, end.isoformat(), now.isoformat()) for sensor in sensors))


def collect_history_batch(
    db_path: HistoryDatabase,
    client: HistoryClient,
    *,
    collect_window: Callable[..., WindowResult],
    mode: str,
    start: datetime,
    end: datetime,
    sensors: Iterable[str] = SENSORS,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> HistoryBatchResult[WindowResult]:
    """Share the persisted API cooldown across Direct and Mobile batches."""
    sensor_ids = batch_sensor_ids(sensors)
    start, end = utc(start), utc(end)
    now = utc(clock())
    if not timedelta(0) < end - start <= timedelta(days=7):
        raise ValueError("History window must be greater than zero and at most seven days.")
    if end > now:
        raise ValueError("History window cannot end in the future.")

    with closing(connect_history_database(db_path)) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS direct_history_batch_cooldown (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                retry_at TEXT NOT NULL
            )
        """)
        row = db.execute(
            "SELECT retry_at FROM direct_history_batch_cooldown WHERE id = 1",
        ).fetchone()
        if row is not None:
            retry_at = datetime.fromisoformat(row[0])
            if now < retry_at:
                if mode == "direct":
                    with db:
                        defer_direct(db, sensor_ids, end, now)
                return HistoryBatchResult((), sensor_ids, retry_at)

        results: list[WindowResult] = []
        for index, sensor in enumerate(sensor_ids):
            result = collect_window(
                db_path, client, sensor=sensor, start=start, end=end, clock=clock,
            )
            results.append(result)
            # A transport outage or rejected shared key affects both modes.
            delay = result.retry_after_seconds
            if result.error in ("HISTORY_CONNECTION_FAILED", "HTTP 401", "HTTP 403"):
                delay = max(HISTORY_OUTAGE_WAIT_SECONDS, delay or 0)
            if delay is not None:
                stopped = utc(clock())
                retry_at = stopped + timedelta(seconds=delay)
                with db:
                    db.execute(
                        "INSERT INTO direct_history_batch_cooldown (id, retry_at) VALUES (1, ?) "
                        "ON CONFLICT(id) DO UPDATE SET retry_at = max(retry_at, excluded.retry_at)",
                        (retry_at.isoformat(timespec="microseconds"),),
                    )
                    if mode == "direct":
                        defer_direct(db, sensor_ids[index + 1:], end, stopped)
                return HistoryBatchResult(tuple(results), sensor_ids[index + 1:], retry_at)
    return HistoryBatchResult(tuple(results), ())


def collect_direct_batch(
    db_path: HistoryDatabase,
    client: HistoryClient,
    *,
    start: datetime,
    end: datetime,
    sensors: Iterable[str] = SENSORS,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> DirectBatchResult:
    batch = collect_history_batch(
        db_path, client, collect_window=collect_direct_window, mode="direct",
        start=start, end=end, sensors=sensors, clock=clock,
    )
    return DirectBatchResult(batch.results, batch.deferred_sensors, batch.retry_at)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=datetime.fromisoformat)
    parser.add_argument("--end", required=True, type=datetime.fromisoformat)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument(
        "--sensor", action="append",
        help='Sensor ID such as "sensor 01". Repeat to select more. Default: all sensors.',
    )
    args = parser.parse_args()
    base_url = os.getenv("RESEARCH_BASE_URL")
    api_key = os.getenv("RESEARCH_API_KEY")
    if not base_url or not api_key:
        parser.error("Set RESEARCH_BASE_URL and RESEARCH_API_KEY before collecting history.")

    try:
        batch = collect_direct_batch(
            args.db, HistoryClient(base_url, api_key),
            start=args.start, end=args.end, sensors=args.sensor or SENSORS,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print(json.dumps({
        "complete": batch.complete,
        "results": [
            {
                "sensorId": result.sensor,
                "complete": result.complete,
                "latestAvailable": result.status.latest_available,
                "reason": result.status.reason,
                "recheckNeed": result.status.recheck_need,
                "checkedAt": result.checked_at.isoformat() if result.checked_at else None,
                "lastDirectMeasuredAt": (
                    result.last_direct_at.isoformat() if result.last_direct_at else None
                ),
                "error": result.error,
            }
            for result in batch.results
        ],
        "deferredSensors": batch.deferred_sensors,
        "retryAt": batch.retry_at.isoformat() if batch.retry_at else None,
    }, ensure_ascii=False))
    return int(not batch.complete)


if __name__ == "__main__":
    raise SystemExit(main())
