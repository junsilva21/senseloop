"""Database open policy shared by all Research history collection stages."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ExistingHistoryDatabase:
    """An existing DB target that must never be opened with CREATE permission."""

    path: Path


HistoryDatabase = str | Path | ExistingHistoryDatabase


class HistoryDatabaseUnavailable(RuntimeError):
    """A guarded target could not be opened; fail the worker, not the sensor."""


def connect_history_database(target: HistoryDatabase) -> sqlite3.Connection:
    """Allow dev DB creation by default; enforce mode=rw on every guarded open."""
    if not isinstance(target, ExistingHistoryDatabase):
        return sqlite3.connect(target)
    path = target.path
    try:
        if not path.is_file():
            raise HistoryDatabaseUnavailable(
                "Existing SQLite database required; check SENSELOOP_DB and --db."
            )
        # The file may disappear after is_file(); SQLite itself must reject creation.
        return sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    except (sqlite3.Error, OSError) as exc:
        raise HistoryDatabaseUnavailable(
            "Cannot open the existing SQLite database; check path and permissions."
        ) from exc
