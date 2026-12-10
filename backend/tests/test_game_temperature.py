from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from game_temperature import current_basis, publish_temperature_basis, type7
from history_database import connect_history_database


class GameTemperatureTest(TestCase):
    def test_type7_and_late_complete_dataset_publish_once(self):
        self.assertEqual(Decimal("33"), type7([Decimal(0), Decimal(100)], 33))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "temperature.sqlite"
            start = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
            incomplete = SimpleNamespace(complete=False)
            records = tuple(SimpleNamespace(temperature_c=Decimal(index)) for index in range(300))
            complete = SimpleNamespace(complete=True, valid_sensor_count=10, independent_count=300,
                                       records=records, dataset_version="fixture-dataset")
            with patch("game_temperature.read_temperature_dataset", side_effect=(incomplete, complete)) as read:
                publish_temperature_basis(path, start)
                publish_temperature_basis(path, start + timedelta(minutes=5))
                self.assertEqual(1, read.call_count)
                with closing(connect_history_database(path)) as db, db:
                    db.execute("""CREATE TABLE direct_history_windows (
                        window_key TEXT, end_at TEXT, checked_at TEXT
                    )""")
                    db.execute("INSERT INTO direct_history_windows VALUES (?,?,?)",
                               ('["direct-analysis-v1","sensor 01","2026-12-10T14:30:00+00:00"]',
                                "2026-12-10T15:00:00+00:00", "2026-12-10T15:40:00+00:00"))
                published_at = start + timedelta(minutes=10)
                publish_temperature_basis(path, published_at)
                publish_temperature_basis(path, published_at + timedelta(hours=3))
                self.assertEqual(2, read.call_count)
                self.assertEqual(date(2026, 12, 10), read.call_args.args[1])
                with closing(connect_history_database(path)) as db:
                    before = (published_at - timedelta(seconds=1)).isoformat(timespec="microseconds")
                    self.assertIsNone(current_basis(db, before))
                    exact = published_at.isoformat(timespec="microseconds")
                    self.assertEqual(("98.67", "200.33"),
                                     (current_basis(db, exact)["q33"], current_basis(db, exact)["q67"]))
                    self.assertIsNone(current_basis(db, (published_at + timedelta(hours=168)).isoformat(
                        timespec="microseconds")))
                    self.assertEqual(1, db.execute("SELECT COUNT(*) FROM game_temperature_basis").fetchone()[0])
