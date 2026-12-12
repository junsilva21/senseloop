from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from direct_history_pipeline import collect_direct_window
from game_temperature import (
    current_basis, prepare_temperature_basis, publish_temperature_basis, read_evaluations, type7,
)
from history_database import connect_history_database
from sensor_analysis.history import SENSORS
from temperature_recheck_requests import request_temperature_rechecks
from temperature_review_worker import main as run_temperature_review


def dataset_fixture(values, *, complete=True, sensors=10):
    records = tuple(SimpleNamespace(temperature_c=Decimal(value)) for value in values)
    return SimpleNamespace(
        complete=complete,
        incomplete=() if complete else (SimpleNamespace(reason="HISTORY_NOT_CHECKED"),),
        records=records, dataset_version="fixture-dataset", conflicting_timestamp_count=0,
        valid_sensor_count=sensors, independent_count=len(records),
        counts_by_sensor={sensor: len(records) // sensors for sensor in SENSORS[:sensors]},
    )


class GameTemperatureTest(TestCase):
    def test_standalone_review_at_kst_scheduled_boundaries_without_collection(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        with closing(connect_history_database(path)):
            pass
        at = datetime(2026, 12, 10, 15, 29, tzinfo=timezone.utc)
        for minutes, evaluations in ((0, 0), (1, 1), (180, 1), (181, 2), (182, 2)):
            self.assertEqual(0, run_temperature_review(["--db", str(path)], clock=lambda: at+timedelta(minutes=minutes)))
            with closing(connect_history_database(path)) as db:
                self.assertEqual(evaluations, len(read_evaluations(db, 10)))

    def test_type7_and_late_complete_dataset_publish_once(self):
        self.assertEqual(Decimal("33"), type7([Decimal(0), Decimal(100)], 33))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "temperature.sqlite"
            start = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
            incomplete = dataset_fixture(range(299), complete=False, sensors=9)
            complete = dataset_fixture(range(300))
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
                    passed, failed = read_evaluations(db, 2)
                    self.assertEqual({"ICE":99,"EARTH":102,"FIRE":99}, passed["elementCounts"])
                    self.assertEqual(300, passed["independentCount"])
                    self.assertEqual(10, len(passed["countsBySensor"]))
                    self.assertEqual(["INCOMPLETE_DATASET", "INSUFFICIENT_VALID_SENSORS",
                                      "INSUFFICIENT_MEASUREMENTS"], failed["failureReasons"])
                    self.assertEqual("EARTH", failed["fallback"])

    def test_tied_quantiles_record_failed_evaluation_and_prior_basis(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        stamp = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
        with patch("game_temperature.read_temperature_dataset", side_effect=(
                dataset_fixture(range(300)), dataset_fixture([12]*300))):
            publish_temperature_basis(path, stamp)
            publish_temperature_basis(path, stamp+timedelta(days=1))
        with closing(connect_history_database(path)) as db:
            failed, passed = read_evaluations(db, 2)
            self.assertEqual(["DEGENERATE_QUANTILES"], failed["failureReasons"])
            self.assertEqual(("12.00","12.00"), (failed["q33"],failed["q67"]))
            self.assertIsNone(failed["elementCounts"])
            self.assertEqual(passed["publishedVersion"], failed["fallbackVersion"])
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
                request_temperature_rechecks(db, [day], requested_at=start + timedelta(hours=1))
            publish_temperature_basis(path, start + timedelta(hours=1))
            self.assertEqual([], basis())
            with db:
                db.execute("UPDATE direct_history_assessments SET temperature=? WHERE fingerprint=?", (temp, ref))
                request_temperature_rechecks(db, [day], requested_at=start + timedelta(hours=2))
            publish_temperature_basis(path, start + timedelta(hours=2))
            published = basis()
            self.assertEqual(1, len(published))
            self.assertEqual("2026-12-10", published[0][0])
            self.assertEqual(start + timedelta(hours=2), datetime.fromisoformat(published[0][2]))
            with db:
                db.execute("DELETE FROM history_sync_pages")
                request_temperature_rechecks(db, [day], requested_at=start + timedelta(hours=3))
            with patch("game_temperature.read_temperature_dataset") as read:
                publish_temperature_basis(path, start + timedelta(hours=3))
                read.assert_not_called()
            self.assertEqual(published, basis())

    def test_correction_after_read_snapshot_defers_publication(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        day = date(2026, 12, 10)
        stamp = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
        dataset = dataset_fixture(range(300))

        def correct_then_calculate(values, percentile):
            with closing(connect_history_database(path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                request_temperature_rechecks(db, [day], requested_at=stamp)
            return type7(values, percentile)

        with patch("game_temperature.read_temperature_dataset", return_value=dataset) as read:
            with patch("game_temperature.type7", side_effect=correct_then_calculate):
                publish_temperature_basis(path, stamp)
            with closing(connect_history_database(path)) as db:
                self.assertIsNone(current_basis(db, stamp.isoformat(timespec="microseconds")))
                self.assertEqual([], read_evaluations(db, 1))
            retry_at = stamp + timedelta(minutes=1)
            publish_temperature_basis(path, retry_at)
            with closing(connect_history_database(path)) as db:
                self.assertIsNotNone(current_basis(db, retry_at.isoformat(timespec="microseconds")))
            self.assertEqual(2, read.call_count)

    def test_producer_revision_rechecks_legacy_pending_date_without_changing_coverage(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        day = date(2026, 12, 9)
        stamp = datetime(2026, 12, 11, 0, 10, tzinfo=timezone.utc)
        with closing(connect_history_database(path)) as db, db:
            prepare_temperature_basis(db)
            db.execute("CREATE TABLE game_temperature_review_requests (day TEXT PRIMARY KEY, revision INTEGER)")
            db.execute("INSERT INTO game_temperature_review_requests VALUES (?,1)", (day.isoformat(),))

        incomplete = dataset_fixture([], complete=False)
        with patch("game_temperature.read_temperature_dataset", return_value=incomplete) as read:
            publish_temperature_basis(path, stamp)
            self.assertIn(day, [call.args[1] for call in read.call_args_list])
            read.reset_mock()

            with closing(connect_history_database(path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual({day: 1}, request_temperature_rechecks(db, [day], requested_at=stamp))
            publish_temperature_basis(path, stamp + timedelta(minutes=1))
            publish_temperature_basis(path, stamp + timedelta(minutes=2))
            self.assertEqual([day], [call.args[1] for call in read.call_args_list])

        with closing(connect_history_database(path)) as db:
            self.assertEqual([(day.isoformat(), 1)], db.execute(
                "SELECT day,revision FROM game_temperature_review_requests").fetchall())
            self.assertEqual([(day.isoformat(), 1)], db.execute(
                "SELECT day,revision FROM temperature_dataset_recheck_requests").fetchall())

    def test_dataset_request_rechecks_older_day_without_a_legacy_marker(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "temperature.sqlite"
        day = date(2026, 12, 8)
        stamp = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)
        with closing(connect_history_database(path)) as db, db:
            db.execute("BEGIN")
            request_temperature_rechecks(db, [day], requested_at=stamp)

        def read_dataset(db, requested_day, *, evaluated_at):
            return dataset_fixture(range(300), complete=requested_day == day)

        with patch("game_temperature.read_temperature_dataset", side_effect=read_dataset) as read:
            publish_temperature_basis(path, stamp)
            self.assertEqual([day, date(2026, 12, 10)], [call.args[1] for call in read.call_args_list])
            publish_temperature_basis(path, stamp + timedelta(minutes=1))
            self.assertEqual(2, read.call_count)
        with closing(connect_history_database(path)) as db:
            self.assertEqual([(day.isoformat(),)], db.execute("SELECT day FROM game_temperature_basis").fetchall())
            self.assertEqual([(1,)], db.execute("SELECT revision FROM temperature_dataset_recheck_requests").fetchall())
