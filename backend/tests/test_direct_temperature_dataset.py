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
