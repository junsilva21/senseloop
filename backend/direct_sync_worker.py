"""Run one Direct history worker per Research API key."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from typing import Callable

from admin_read_model import checkpoint_sensor_states
from direct_history_batch import collect_direct_batch
from direct_history_pipeline import KST, utc
from field_ble_quality_store import (
    BleCheckpointIncompatible, is_checkpoint_storage_error, refresh_field_ble_checkpoints,
)
from game_temperature import publish_temperature_basis
from history_client import HistoryClient
from history_database import (
    ExistingHistoryDatabase, HistoryDatabase, HistoryDatabaseUnavailable,
    connect_history_database,
)
from mobile_history_pipeline import collect_mobile_batch

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def run_mode_cycle(
    db_path: HistoryDatabase,
    client: HistoryClient,
    interval: timedelta,
    *,
    mode: str,
    collect_batch: Callable,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict]:
    """Queue new coverage and retry one older unfinished window without blocking new work."""
    if interval <= timedelta(0) or interval > timedelta(days=1):
        raise ValueError("Use a sync interval greater than zero and no longer than one day.")
    now = utc(clock())
    boundary = EPOCH + ((now - EPOCH) // interval) * interval
    table = {"direct": "direct_sync_jobs", "mobile": "mobile_sync_jobs"}[mode]
    with closing(connect_history_database(db_path)) as db:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {table} (
                end_at TEXT PRIMARY KEY,
                start_at TEXT NOT NULL,
                last_attempt_at TEXT,
                completed INTEGER NOT NULL DEFAULT 0
            )
        """)
        newest = db.execute(f"SELECT MAX(end_at) FROM {table}").fetchone()[0]
        starts_at = datetime.fromisoformat(newest) if newest else boundary - timedelta(days=1)
        if starts_at < boundary:
            ends_at = min(boundary, starts_at + timedelta(days=1))
            with db:
                db.execute(
                    f"INSERT OR IGNORE INTO {table} (end_at, start_at) VALUES (?, ?)",
                    (ends_at.isoformat(timespec="microseconds"), starts_at.isoformat(timespec="microseconds")),
                )
                if newest is None and mode == "direct":
                    midnight = boundary.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
                    yesterday = utc(midnight - timedelta(days=1))
                    if yesterday < starts_at:
                        # Cover the KST calendar-day prefix outside the initial rolling 24 hours.
                        db.execute(
                            f"INSERT OR IGNORE INTO {table} (end_at, start_at) VALUES (?, ?)",
                            (starts_at.isoformat(timespec="microseconds"),
                             yesterday.isoformat(timespec="microseconds")),
                        )

        # Retry least-recently attempted work and process the newest window.
        oldest = db.execute(
            f"""SELECT start_at, end_at FROM {table} WHERE completed=0
               ORDER BY last_attempt_at IS NULL, last_attempt_at, end_at LIMIT 1""",
        ).fetchone()
        latest = db.execute(
            f"""SELECT start_at, end_at FROM {table} WHERE completed=0
               ORDER BY end_at DESC LIMIT 1""",
        ).fetchone()

        summaries = []
        targets = (latest, oldest) if newest is None else (oldest, latest)
        for start_at, end_at in dict.fromkeys(job for job in targets if job is not None):
            batch = collect_batch(
                db_path, client, start=datetime.fromisoformat(start_at),
                end=datetime.fromisoformat(end_at), clock=clock,
            )
            with db:
                db.execute(
                    f"""UPDATE {table} SET last_attempt_at=?, completed=?
                       WHERE end_at=? AND completed=0""",
                    (utc(clock()).isoformat(timespec="microseconds"), int(batch.complete), end_at),
                )
            summaries.append({
                "start": start_at, "end": end_at, "complete": batch.complete,
                "failedSensors": [result.sensor for result in batch.results if not result.complete],
                "failureReasons": {
                    result.sensor: result.error for result in batch.results if not result.complete
                },
                "deferredSensors": batch.deferred_sensors,
                "retryAt": batch.retry_at.isoformat() if batch.retry_at else None,
            })
            if batch.retry_at is not None:
                break
    return summaries


def run_cycle(
    db_path: HistoryDatabase,
    client: HistoryClient,
    interval: timedelta,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict]:
    return run_mode_cycle(
        db_path, client, interval, mode="direct", collect_batch=collect_direct_batch, clock=clock,
    )


def run_sync_cycle(
    db_path: HistoryDatabase,
    client: HistoryClient,
    interval: timedelta,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict]:
    """Use the same client and database for both modes in a single process."""
    reports = [{"mode": "direct", **row} for row in run_cycle(db_path, client, interval, clock=clock)]
    if any(row["retryAt"] is not None for row in reports):
        return reports
    mobile_reports = run_mode_cycle(
        db_path, client, interval, mode="mobile", collect_batch=collect_mobile_batch, clock=clock,
    )
    return reports + [{"mode": "mobile", **row} for row in mobile_reports]


def require_existing_database(path: Path) -> ExistingHistoryDatabase:
    """Validate the existing DB and retain its no-create policy for the worker."""
    target = ExistingHistoryDatabase(path.absolute())
    try:
        with closing(connect_history_database(target)) as db:
            db.execute("PRAGMA schema_version").fetchone()
    except sqlite3.Error as exc:
        raise HistoryDatabaseUnavailable(
            "Cannot open the existing SQLite database; check path and permissions."
        ) from exc
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument(
        "--require-existing-db", action="store_true",
        help="Deployment guard: refuse to create a new database at an incorrect path.",
    )
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--include-mobile", action="store_true",
        help="Collect Direct and Mobile sequentially using one worker and API key.",
    )
    args = parser.parse_args()
    if not 1 <= args.interval_seconds <= 86_400:
        parser.error("--interval-seconds must be between 1 and 86400.")
    base_url = os.getenv("RESEARCH_BASE_URL")
    api_key = os.getenv("RESEARCH_API_KEY")
    if not base_url or not api_key:
        parser.error("Set RESEARCH_BASE_URL and RESEARCH_API_KEY before collecting history.")

    db_path: HistoryDatabase = args.db
    if args.require_existing_db:
        try:
            db_path = require_existing_database(args.db)
        except HistoryDatabaseUnavailable as exc:
            parser.error(str(exc))

    client = HistoryClient(base_url, api_key)
    interval = timedelta(seconds=args.interval_seconds)
    cycle = run_sync_cycle if args.include_mobile else run_cycle
    while True:
        started = monotonic()
        try:
            try:
                ble = refresh_field_ble_checkpoints(db_path)
                if ble.refreshed_at is not None:
                    print(f"Field BLE checkpoint: imported={ble.imported_observations} "
                          f"rebuilt={ble.rebuilt_sensors} as_of={ble.refreshed_at.isoformat()}"
                          + (" concurrent refresh skipped" if ble.concurrent_refresh else ""),
                          file=sys.stderr, flush=True)
            except BleCheckpointIncompatible as exc:
                # BLE incompatibility is not a Research collection failure.
                # Preserve the previous ledger and retry only the next scheduled cycle.
                print(f"Field BLE checkpoint unavailable [{exc.code}]: {exc} "
                      "· Research collection continues", file=sys.stderr, flush=True)
            except sqlite3.Error as exc:
                # Defer only checkpoint-local errors. Shared DB failures must
                # still surface; the Research collection itself is not caught here.
                if (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    print("Field BLE checkpoint deferred: database busy", file=sys.stderr, flush=True)
                elif is_checkpoint_storage_error(exc):
                    print("Field BLE checkpoint unavailable [STORAGE_ERROR]: "
                          "checkpoint schema/write failure · Research collection continues",
                          file=sys.stderr, flush=True)
                else:
                    raise
            summaries = cycle(db_path, client, interval)
            stamp = datetime.now(UTC)
            try:
                publish_temperature_basis(db_path, stamp)
                checkpoint_sensor_states(db_path, stamp)
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                print("Game and operations refresh deferred: database busy", file=sys.stderr, flush=True)
        except HistoryDatabaseUnavailable as exc:
            parser.error(str(exc))
        for report in summaries:
            print(json.dumps(report, ensure_ascii=False), flush=True)
        if args.once:
            return int(any(not row["complete"] for row in summaries))
        sleep(max(0.0, args.interval_seconds - (monotonic() - started)))


if __name__ == "__main__":
    raise SystemExit(main())
