"""Run one Direct history worker per Research API key."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from typing import Callable

from direct_history_batch import collect_direct_batch
from direct_history_pipeline import KST, utc
from history_client import HistoryClient

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def run_cycle(
    db_path: Path,
    client: HistoryClient,
    interval: timedelta,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict]:
    """Queue new coverage and retry one older unfinished window without blocking new work."""
    if interval <= timedelta(0) or interval > timedelta(days=1):
        raise ValueError("Use a sync interval greater than zero and no longer than one day.")
    now = utc(clock())
    boundary = EPOCH + ((now - EPOCH) // interval) * interval
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS direct_sync_jobs (
                end_at TEXT PRIMARY KEY,
                start_at TEXT NOT NULL,
                last_attempt_at TEXT,
                completed INTEGER NOT NULL DEFAULT 0
            )
        """)
        newest = db.execute("SELECT MAX(end_at) FROM direct_sync_jobs").fetchone()[0]
        starts_at = datetime.fromisoformat(newest) if newest else boundary - timedelta(days=1)
        if starts_at < boundary:
            ends_at = min(boundary, starts_at + timedelta(days=1))
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO direct_sync_jobs (end_at, start_at) VALUES (?, ?)",
                    (ends_at.isoformat(timespec="microseconds"), starts_at.isoformat(timespec="microseconds")),
                )
                if newest is None:
                    midnight = boundary.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
                    yesterday = utc(midnight - timedelta(days=1))
                    if yesterday < starts_at:
                        # Cover the KST calendar-day prefix outside the initial rolling 24 hours.
                        db.execute(
                            "INSERT OR IGNORE INTO direct_sync_jobs (end_at, start_at) VALUES (?, ?)",
                            (starts_at.isoformat(timespec="microseconds"),
                             yesterday.isoformat(timespec="microseconds")),
                        )

        # Retry least-recently attempted work and process the newest window.
        oldest = db.execute(
            """SELECT start_at, end_at FROM direct_sync_jobs WHERE completed=0
               ORDER BY last_attempt_at IS NULL, last_attempt_at, end_at LIMIT 1""",
        ).fetchone()
        latest = db.execute(
            """SELECT start_at, end_at FROM direct_sync_jobs WHERE completed=0
               ORDER BY end_at DESC LIMIT 1""",
        ).fetchone()

        summaries = []
        targets = (latest, oldest) if newest is None else (oldest, latest)
        for start_at, end_at in dict.fromkeys(job for job in targets if job is not None):
            batch = collect_direct_batch(
                db_path, client, start=datetime.fromisoformat(start_at),
                end=datetime.fromisoformat(end_at), clock=clock,
            )
            with db:
                db.execute(
                    """UPDATE direct_sync_jobs SET last_attempt_at=?, completed=?
                       WHERE end_at=? AND completed=0""",
                    (utc(clock()).isoformat(timespec="microseconds"), int(batch.complete), end_at),
                )
            summaries.append({
                "start": start_at, "end": end_at, "complete": batch.complete,
                "failedSensors": [result.sensor for result in batch.results if not result.complete],
                "deferredSensors": batch.deferred_sensors,
                "retryAt": batch.retry_at.isoformat() if batch.retry_at else None,
            })
            if batch.retry_at is not None:
                break
    return summaries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.interval_seconds <= 86_400:
        parser.error("--interval-seconds must be between 1 and 86400.")
    base_url = os.getenv("RESEARCH_BASE_URL")
    api_key = os.getenv("RESEARCH_API_KEY")
    if not base_url or not api_key:
        parser.error("Set RESEARCH_BASE_URL and RESEARCH_API_KEY before collecting history.")

    client = HistoryClient(base_url, api_key)
    interval = timedelta(seconds=args.interval_seconds)
    while True:
        started = monotonic()
        summaries = run_cycle(args.db, client, interval)
        for report in summaries:
            print(json.dumps(report, ensure_ascii=False), flush=True)
        if args.once:
            return int(any(not row["complete"] for row in summaries))
        sleep(max(0.0, args.interval_seconds - (monotonic() - started)))


if __name__ == "__main__":
    raise SystemExit(main())
