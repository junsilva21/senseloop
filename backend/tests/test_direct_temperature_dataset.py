import sqlite3
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from direct_history_pipeline import collect_direct_window
from direct_temperature_dataset import read_temperature_dataset


DAY = date(2026, 12, 8)
FIRST = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
LAST = FIRST + timedelta(days=1)
NOW = LAST + timedelta(hours=1)
SENSORS = ("sensor 01", "sensor 31")


def reading(stamp, **fields):
    return {"sensor": SENSORS[0], "mode": "direct", "timestamp": stamp.timestamp(),
            "temp": 20, "co2": 500, **fields}


class HistorySource:
    def __init__(self, pages):
        self.pages = iter(pages)

    def fetch_page(self, **_):
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        rows, cursor = page
        return {"rows": rows, "next_cursor": cursor}


class DirectTemperatureDatasetTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def collect(self, sensor, start, end, *pages):
        return collect_direct_window(
            self.path, HistorySource(pages), sensor=sensor, start=start, end=end, clock=lambda: NOW,
        )

    def dataset(self):
        return read_temperature_dataset(self.db, DAY, sensors=SENSORS, evaluated_at=NOW)

    def test_kst_edges_distinct_measurements_and_multiple_completed_windows(self):
        midway = FIRST + timedelta(hours=8)
        first = reading(FIRST)
        self.collect(SENSORS[0], FIRST, midway, ([
            reading(FIRST - timedelta(seconds=1)), first,
            reading(FIRST, co2=601),  # Same sensor/time and valid temperature despite different gas.
            reading(FIRST + timedelta(seconds=1)),
            reading(FIRST + timedelta(seconds=2), mode="mobile"),
            reading(FIRST + timedelta(seconds=3), temp=-50),
            reading(midway),  # Outside this page's requested window.
        ], None))
        self.collect(SENSORS[0], midway, LAST, ([reading(midway), reading(LAST)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([
            reading(FIRST, sensor="opensrc3", temp=0),
        ], None))
        dataset = self.dataset()
        self.assertTrue(dataset.complete)
        self.assertEqual(1, dataset.valid_sensor_count)
        self.assertEqual(3, dataset.independent_count)
        self.assertEqual(2, len(dataset.records[0].raw_refs))
        self.assertEqual((FIRST, FIRST + timedelta(seconds=1), midway),
                         tuple(record.measured_at for record in dataset.records))
        self.assertEqual({SENSORS[0]: 3, SENSORS[1]: 0}, dataset.counts_by_sensor)

    def test_cursor_failure_is_incomplete_until_all_target_ranges_finish(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], "rest"), TimeoutError())
        incomplete = self.dataset()
        self.assertFalse(incomplete.complete)
        self.assertEqual(1, incomplete.independent_count)
        self.assertEqual(["HISTORY_CONNECTION_FAILED", "HISTORY_NOT_CHECKED"],
                         [item.reason for item in incomplete.incomplete])
        self.collect(SENSORS[0], FIRST, LAST, ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        resumed = self.dataset()
        self.assertTrue(resumed.complete)
        self.assertEqual(1, resumed.independent_count)
        self.assertNotEqual(incomplete.dataset_version, resumed.dataset_version)

    def test_rolling_window_does_not_cover_untested_start_of_kst_day(self):
        begin = FIRST + timedelta(minutes=30)
        self.collect(SENSORS[0], begin, LAST, ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        result = self.dataset()
        self.assertFalse(result.complete)
        (issue,) = result.incomplete
        self.assertEqual(FIRST, issue.start)
        self.assertEqual(begin, issue.end)

    def test_conflicting_temperatures_at_one_timestamp_are_excluded(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST), reading(FIRST, temp=22)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        result = self.dataset()
        self.assertTrue(result.complete)
        self.assertEqual(1, result.conflicting_timestamp_count)
        self.assertEqual(0, result.independent_count)

    def test_missing_pages_do_not_leave_a_complete_dataset(self):
        self.collect(SENSORS[0], FIRST, LAST, ([], "last"), ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        self.db.execute("DELETE FROM history_sync_pages WHERE page_number=1 AND next_cursor='last'")
        dataset = self.dataset()
        self.assertFalse(dataset.complete)
        self.assertEqual("HISTORY_PAGES_UNAVAILABLE", dataset.incomplete[0].reason)

    def test_missing_assessment_makes_completed_window_incomplete(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST), reading(FIRST+timedelta(seconds=1))], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        original = self.dataset()
        self.assertTrue(original.complete)
        self.db.execute("DELETE FROM direct_history_assessments WHERE measured_at=?", (FIRST.isoformat(),))
        result = self.dataset()
        self.assertFalse(result.complete)
        self.assertEqual(1, result.independent_count)
        self.assertEqual([(SENSORS[0], FIRST, LAST, "HISTORY_ASSESSMENTS_UNAVAILABLE")],
                         [(issue.sensor_id,issue.start,issue.end,issue.reason) for issue in result.incomplete])
        self.assertNotEqual(original.dataset_version, result.dataset_version)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(original.dataset_version, self.dataset().dataset_version)

    def test_early_final_page_is_not_complete(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], "next"), ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        self.db.execute("UPDATE history_sync_pages SET next_cursor=NULL WHERE next_cursor='next'")
        result = self.dataset()
        self.assertFalse(result.complete)
        self.assertEqual("HISTORY_PAGES_UNAVAILABLE", result.incomplete[0].reason)
        self.assertEqual(1, result.independent_count)

    def test_empty_and_rejected_rows_are_assessed_not_missing(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST, timestamp="bad"),
                                               reading(FIRST, temp=-50)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        result = self.dataset()
        self.assertTrue(result.complete)
        self.assertEqual(0, result.independent_count)
        self.assertEqual((), result.incomplete)

    def test_missing_assessment_table_does_not_certify_nonempty_windows(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        self.db.execute("DROP TABLE direct_history_assessments")
        result = self.dataset()
        self.assertFalse(result.complete)
        self.assertEqual(0, result.independent_count)
        self.assertEqual("HISTORY_ASSESSMENTS_UNAVAILABLE", result.incomplete[0].reason)
        self.assertEqual(SENSORS[0], result.incomplete[0].sensor_id)

    def test_bad_payload_duplicate_cursor_and_unavailable_assessment(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], "one"),
                     ([reading(FIRST+timedelta(seconds=1))], "two"), ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        for update, reason in (
            ("UPDATE history_sync_pages SET next_cursor='one' WHERE next_cursor='two'",
             "HISTORY_PAGES_UNAVAILABLE"),
            ("UPDATE history_sync_pages SET rows_json='{bad' WHERE next_cursor='two'",
             "HISTORY_PAGES_UNAVAILABLE"),
            ("UPDATE history_sync_pages SET rows_json='[null]' WHERE next_cursor='two'",
             "HISTORY_PAGES_UNAVAILABLE"),
            ("UPDATE direct_history_assessments SET temperature='{bad'",
             "HISTORY_ASSESSMENTS_UNAVAILABLE"),
        ):
            with self.subTest(update=update):
                self.db.execute(update)
                result = self.dataset()
                self.assertFalse(result.complete)
                self.assertEqual(reason, result.incomplete[0].reason)
                self.db.rollback()
                self.assertTrue(self.dataset().complete)

    def test_assessment_written_after_completion_is_not_confirmed(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        self.db.execute("UPDATE direct_history_assessments SET evaluated_at=?",
                        ((NOW+timedelta(seconds=1)).isoformat(),))
        result = read_temperature_dataset(self.db, DAY, sensors=SENSORS,
                                          evaluated_at=NOW+timedelta(hours=1))
        self.assertFalse(result.complete)
        self.assertEqual(0, result.independent_count)
        self.assertEqual("HISTORY_ASSESSMENTS_UNAVAILABLE", result.incomplete[0].reason)

    def test_damaged_completed_window_not_hidden_by_overlapping_coverage(self):
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], None))
        middle = FIRST+timedelta(hours=12)
        self.collect(SENSORS[0], FIRST, middle, ([], None))
        self.collect(SENSORS[0], middle, LAST, ([], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        self.db.execute("DELETE FROM direct_history_assessments")
        result = self.dataset()
        self.assertFalse(result.complete)
        self.assertEqual(SENSORS[0], result.incomplete[0].sensor_id)
        self.assertTrue(all(issue.reason == "HISTORY_ASSESSMENTS_UNAVAILABLE"
                            for issue in result.incomplete))

    def test_read_uses_one_snapshot_and_leaves_caller_transaction_alone(self):
        from contextlib import closing
        from unittest.mock import patch
        import direct_temperature_dataset as module

        self.db.execute("PRAGMA journal_mode=WAL")
        self.collect(SENSORS[0], FIRST, LAST, ([reading(FIRST)], None))
        self.collect(SENSORS[1], FIRST, LAST, ([], None))
        original = module._scan_window
        calls = []
        def scan(*args, **kwargs):
            if not calls:
                with closing(sqlite3.connect(self.path)) as writer, writer:
                    writer.execute("DELETE FROM direct_history_assessments")
            calls.append(True)
            return original(*args, **kwargs)
        self.assertFalse(self.db.in_transaction)
        with patch.object(module, "_scan_window", side_effect=scan):
            before = self.dataset()
        self.assertTrue(before.complete)
        self.assertEqual(1, before.independent_count)
        self.assertFalse(self.db.in_transaction)
        after = self.dataset()
        self.assertFalse(after.complete)
        self.assertEqual(0, after.independent_count)
        self.assertFalse(self.db.in_transaction)

    def test_read_failure_flag_corruption_cannot_create_300th_sample(self):
        from sensor_analysis.history import SENSORS as MANAGED
        from decimal import Decimal

        for index, sensor in enumerate(MANAGED):
            # 34 complete sensors, 300 raw rows: 299 legitimate values and one
            # explicitly rejected -50 C read failure.
            count = 9 if index < 28 else 8
            rows = [reading(FIRST+timedelta(seconds=i),sensor=sensor,temp=20+index)
                    for i in range(count)]
            if index == 0:
                rows[-1]["temp"] = -50
            self.assertTrue(self.collect(sensor,FIRST,LAST,(rows,None)).complete)
        def full_day():
            return read_temperature_dataset(self.db,DAY,sensors=MANAGED,evaluated_at=NOW)
        before = full_day()
        self.assertTrue(before.complete)
        self.assertEqual(299,before.independent_count)
        self.assertEqual(34,before.valid_sensor_count)
        self.assertNotIn(Decimal("-50"),[r.temperature_c for r in before.records])
        # Emulate the reported damaged stored assessment, not a raw mutation.
        self.db.execute("""UPDATE direct_history_assessments
            SET temperature=json_set(temperature,'$.error',NULL)
            WHERE json_extract(temperature,'$.error')='READ_FAILURE'""")
        damaged = full_day()
        self.assertFalse(damaged.complete)
        self.assertEqual(299,damaged.independent_count)
        self.assertEqual("HISTORY_ASSESSMENTS_UNAVAILABLE",damaged.incomplete[0].reason)
        self.assertNotIn(Decimal("-50"),[r.temperature_c for r in damaged.records])
        self.db.rollback()
        self.assertEqual(before.dataset_version,full_day().dataset_version)

    def test_stored_temperature_version_and_inclusive_bounds(self):
        from decimal import Decimal
        from sensor_analysis.history import RULE_VERSION
        self.collect(SENSORS[0],FIRST,LAST,([reading(FIRST,temp=-40),
                     reading(FIRST+timedelta(seconds=1),temp=85),
                     reading(FIRST+timedelta(seconds=2),temp=86)],None))
        self.collect(SENSORS[1],FIRST,LAST,([],None))
        # Legacy timestamp rule used the same temperature bounds.
        for version in (RULE_VERSION,"history-input-2026-11-24"):
            with self.subTest(version=version):
                self.db.execute("UPDATE direct_history_assessments SET rule_version=?",(version,))
                before=self.dataset()
                self.assertTrue(before.complete)
                self.assertEqual([Decimal("-40"),Decimal("85")],
                                 [row.temperature_c for row in before.records])
                self.db.execute("""UPDATE direct_history_assessments
                    SET temperature=json_set(temperature,'$.error',NULL)
                    WHERE json_extract(temperature,'$.error')='OUT_OF_RANGE'""")
                damaged=self.dataset()
                self.assertFalse(damaged.complete)
                self.assertEqual(2,damaged.independent_count)
                self.assertEqual("HISTORY_ASSESSMENTS_UNAVAILABLE",damaged.incomplete[0].reason)
                self.db.rollback()
        self.db.execute("UPDATE direct_history_assessments SET rule_version='unverified-future-rule'")
        unknown=self.dataset()
        self.assertFalse(unknown.complete)
        self.assertEqual(0,unknown.independent_count)
        self.assertEqual("HISTORY_ASSESSMENTS_UNAVAILABLE",unknown.incomplete[0].reason)
