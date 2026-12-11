from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from direct_history_pipeline import collect_direct_window
from game_temperature import current_basis, publish_temperature_basis, request_temperature_recheck, type7
from history_database import connect_history_database
from sensor_analysis.history import SENSORS


class GameTemperatureTest(TestCase):
    def test_type7_and_late_complete_dataset_publish_once(self):
        self.assertEqual(Decimal("33"), type7([Decimal(0), Decimal(100)], 33))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "temperature.sqlite"
            start = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
            incomplete = SimpleNamespace(complete=False, incomplete=(SimpleNamespace(reason="HISTORY_NOT_CHECKED"),))
            records = tuple(SimpleNamespace(temperature_c=Decimal(index)) for index in range(300))
            complete = SimpleNamespace(complete=True, incomplete=(), valid_sensor_count=10, independent_count=300,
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
                publish_temperature_basis(path, published_at - timedelta(seconds=1))
                self.assertEqual(1, read.call_count)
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

    def test_repair_without_new_window_rechecks_only_unpublished_days(self):
        # All 34 windows are closed, but both a page and an assessment need repair.
        path = Path(self.enterContext(TemporaryDirectory())) / "history.sqlite"
        first = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
        last = first + timedelta(days=1)
        start = last + timedelta(hours=4)
        day = date(2026, 12, 10)
        for index, sensor in enumerate(SENSORS):
            rows = [{"sensor": sensor, "mode": "direct", "timestamp": (first + timedelta(minutes=i)).timestamp(),
                     "temp": 10 + i, "co2": 500} for i in range(31)] if index < 10 else []
            client = Mock()
            client.fetch_page.return_value = {"rows": rows}
            result = collect_direct_window(path, client, sensor=sensor, start=first, end=last, clock=lambda: start)
            self.assertTrue(result.complete)
        with closing(connect_history_database(path)) as db:
            def basis():
                return db.execute("SELECT * FROM game_temperature_basis").fetchall()

            with db:
                page = db.execute("SELECT * FROM history_sync_pages WHERE rows_json='[]' LIMIT 1").fetchone()
                db.execute("DELETE FROM history_sync_pages WHERE window_key=?", (page[0],))
                ref, temp = db.execute("SELECT fingerprint, temperature FROM direct_history_assessments LIMIT 1").fetchone()
                db.execute("UPDATE direct_history_assessments SET temperature='broken' WHERE fingerprint=?", (ref,))
            publish_temperature_basis(path, start)
            self.assertEqual([], basis())
            with patch("game_temperature.read_temperature_dataset") as read:
                publish_temperature_basis(path, start + timedelta(minutes=5))
                read.assert_not_called()
            with db:
                db.execute("INSERT INTO history_sync_pages VALUES (?,?,?,?)", page)
                request_temperature_recheck(db, [day])
            publish_temperature_basis(path, start + timedelta(hours=1))
            self.assertEqual([], basis())
            with db:
                db.execute("UPDATE direct_history_assessments SET temperature=? WHERE fingerprint=?", (temp, ref))
                request_temperature_recheck(db, [day])
            publish_temperature_basis(path, start + timedelta(hours=2))
            published = basis()
            self.assertEqual(1, len(published))
            self.assertEqual("2026-12-10", published[0][0])
            self.assertEqual(start + timedelta(hours=2), datetime.fromisoformat(published[0][2]))
            with db:
                db.execute("DELETE FROM history_sync_pages")
                request_temperature_recheck(db, [day])
            with patch("game_temperature.read_temperature_dataset") as read:
                publish_temperature_basis(path, start + timedelta(hours=3))
                read.assert_not_called()
            self.assertEqual(published, basis())

    def test_correction_after_read_snapshot_defers_publication(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        day = date(2026, 12, 10)
        stamp = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
        dataset = SimpleNamespace(
            complete=True, valid_sensor_count=10, independent_count=300,
            records=tuple(SimpleNamespace(temperature_c=Decimal(i)) for i in range(300)),
            dataset_version="fixture-dataset",
        )

        def correct_then_calculate(values, percentile):
            with closing(connect_history_database(path)) as db, db:
                request_temperature_recheck(db, [day])
            return type7(values, percentile)

        with patch("game_temperature.read_temperature_dataset", return_value=dataset) as read:
            with patch("game_temperature.type7", side_effect=correct_then_calculate):
                publish_temperature_basis(path, stamp)
            with closing(connect_history_database(path)) as db:
                self.assertIsNone(current_basis(db, stamp.isoformat(timespec="microseconds")))
            retry_at = stamp + timedelta(minutes=1)
            publish_temperature_basis(path, retry_at)
            with closing(connect_history_database(path)) as db:
                self.assertIsNotNone(current_basis(db, retry_at.isoformat(timespec="microseconds")))
            self.assertEqual(2, read.call_count)
