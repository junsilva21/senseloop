"""Review due game temperature bases using the existing SQLite database."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from game_temperature import publish_temperature_basis
from history_database import ExistingHistoryDatabase, HistoryDatabaseUnavailable


def main(argv=None, *, clock=lambda: datetime.now(timezone.utc)):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Existing SenseLoop SQLite database")
    args = parser.parse_args(argv)
    try:
        publish_temperature_basis(ExistingHistoryDatabase(args.db.resolve()), clock())
    except HistoryDatabaseUnavailable as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
