"""Standalone Research map collector. Run only one designated owner for the team."""
import argparse
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import sleep

from analysis_policy import SETTINGS
from history_database import ExistingHistoryDatabase, HistoryDatabaseUnavailable
from research_map import MapClient, read_map_snapshot, sync_map


class MapOwnerUnavailable(RuntimeError):
    pass


@contextmanager
def map_owner(db_path: Path):
    """Exclusive per-DB worker owner; inspect readers do not acquire it.

    Never unlink the lock file: competing processes must keep the same inode.
    The operating system releases the lock when a process exits or crashes.
    """
    target = db_path.resolve()
    lock_path = target.with_name(target.name + ".map-worker.lock")
    try:
        file = lock_path.open("a+b")
    except OSError:
        raise MapOwnerUnavailable("Cannot open the map worker lock; check directory permissions.") from None
    with file:
        try:
            if os.name == "nt":
                import msvcrt
                if file.seek(0, os.SEEK_END) == 0:
                    file.write(b"0")
                    file.flush()
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise MapOwnerUnavailable("Map worker already running or lock unavailable.") from None
        # Closing the descriptor releases the OS lock, even on errors.
        yield


def run_worker(target, client, *, interval_seconds, once):
    while True:
        result = sync_map(target, client, interval_seconds=interval_seconds)
        print(json.dumps(result.report(), ensure_ascii=False), flush=True)
        if once:
            return int(result.status == "FAILED")
        remaining = (result.next_request_at - datetime.now(timezone.utc)).total_seconds()
        # Bound a very long Retry-After sleep; the durable DB reservation is
        # always consulted before the next network request.
        sleep(min(3600, max(1, remaining)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--require-existing-db", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=SETTINGS.map_interval_seconds)
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--once", action="store_true")
    commands.add_argument("--inspect", action="store_true", help="Read cache only; never call Research.")
    args = parser.parse_args()
    if args.inspect:
        try:
            with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                print(json.dumps(read_map_snapshot(db), ensure_ascii=False, indent=2))
        except sqlite3.Error:
            parser.error("Cannot read the existing SQLite database; check path and permissions.")
        return 0
    if not 60 <= args.interval_seconds <= 86400:
        parser.error("--interval-seconds must be between 60 and 86400.")
    try:
        client = MapClient(os.environ.get("RESEARCH_BASE_URL", ""))
    except ValueError:
        parser.error("Set the approved RESEARCH_BASE_URL (base URL only).")
    # Resolve once so a symlink and its actual DB use the same owner lock.
    path = args.db.resolve()
    if args.require_existing_db and not path.is_file():
        parser.error("Existing SQLite database required; check SENSELOOP_DB and --db.")
    target = ExistingHistoryDatabase(path) if args.require_existing_db else path
    try:
        with map_owner(path):
            return run_worker(target, client, interval_seconds=args.interval_seconds, once=args.once)
    except MapOwnerUnavailable as exc:
        parser.error(str(exc))
    except (HistoryDatabaseUnavailable, sqlite3.Error):
        parser.error("Cannot open/update the SQLite database; check path, permissions and schema.")


if __name__ == "__main__":
    raise SystemExit(main())
