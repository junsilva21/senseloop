import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from admin_measurement_history import metric_points, render_measurement_history
from direct_history_pipeline import collect_direct_window
from sensor_measurement_history import read_direct_measurement_history


NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
FIRST = NOW - timedelta(days=1)
SENSOR = "sensor 01"


def reading(stamp, **fields):
    return {
        "sensor": SENSOR, "mode": "direct", "timestamp": stamp.timestamp(),
        "temp": 20, "co2": 500, **fields,
    }


class HistorySource:
    def __init__(self, pages):
        self.pages = iter(pages)

    def fetch_page(self, **_):
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        rows, cursor = page
        return {"rows": rows, "next_cursor": cursor}


class SensorMeasurementHistoryTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def collect(self, start, end, *pages, sensor=SENSOR, now=NOW):
        return collect_direct_window(
            self.path, HistorySource(pages), sensor=sensor,
            start=start, end=end, clock=lambda: now,
        )

    def history(self):
        return read_direct_measurement_history(self.db, SENSOR, as_of=NOW)

    def test_empty_db_is_unconfirmed_and_has_no_synthetic_measurements(self):
        history = self.history()
        self.assertEqual((), history.measurements)
        self.assertEqual(((FIRST, NOW),), history.missing_ranges)
        view = render_measurement_history(history)
        self.assertIn("미확인 24시간", view)
        self.assertIn("유효 측정값 없음", view)
        self.assertNotIn("<circle", view)

    def test_deduplicates_and_clips_windows_with_item_level_validation(self):
        shared = reading(FIRST + timedelta(hours=2))
        start = FIRST + timedelta(hours=1)
        finish = FIRST + timedelta(hours=4)
        self.collect(FIRST - timedelta(hours=1), FIRST + timedelta(hours=3), ([
            reading(FIRST - timedelta(seconds=1)), reading(FIRST),
            shared, reading(FIRST + timedelta(minutes=2), temp=-50),
            reading(FIRST + timedelta(minutes=3), co2=65000),
            reading(FIRST + timedelta(minutes=4), timestamp="bad"),
            reading(FIRST + timedelta(minutes=5), mode="mobile"),
            reading(FIRST + timedelta(minutes=6), sensor="sensor 02"),
            reading(NOW),
        ], None))
        self.collect(start, finish, ([shared, reading(FIRST + timedelta(hours=3), temp=25)], None))
        history = self.history()
        self.assertEqual(((FIRST, finish),), history.confirmed)
        self.assertEqual(((finish, NOW),), history.missing_ranges)
        self.assertEqual(6, len(history.measurements))
        temp = metric_points(history, "TEMP")
        gas = metric_points(history, "UNKNOWN")
        self.assertEqual(4, len(temp))
        self.assertEqual(4, len(gas))
        self.assertEqual(FIRST, temp[0][0])
        view = render_measurement_history(history)
        self.assertIn("센서 읽기 실패", view)
        self.assertIn("측정 포화", view)
        self.assertIn("측정 시각 오류", view)
        self.assertIn("Direct 가스 종류 미확정", view)
        self.assertNotIn("Direct CO₂ (ppm)", view)
        self.assertNotIn("<polyline", view)

    def test_partial_saved_measurement_does_not_confirm_the_whole_range(self):
        self.collect(FIRST, NOW, ([reading(FIRST)], "resume"), TimeoutError())
        history = self.history()
        self.assertEqual(1, len(history.measurements))
        self.assertEqual(((FIRST, NOW),), history.missing_ranges)
        self.collect(FIRST, NOW, ([], None))
        self.assertEqual((), self.history().missing_ranges)
        with self.db:
            self.db.execute("DELETE FROM history_sync_pages WHERE page_number=1")
        self.assertEqual(((FIRST, NOW),), self.history().missing_ranges)

    def test_record_must_come_from_a_page_for_its_own_sensor_and_time(self):
        sample = reading(FIRST + timedelta(minutes=30))
        self.collect(FIRST, NOW, ([sample], None), sensor="sensor 02")
        self.assertEqual((), self.history().measurements)
        self.collect(FIRST + timedelta(hours=1), NOW, ([sample], None))
        self.assertEqual((), self.history().measurements)
        self.collect(FIRST, FIRST + timedelta(hours=1), ([sample], None))
        self.assertEqual(1, len(self.history().measurements))

    def test_confirmed_empty_and_newer_partial_coverage_are_distinct(self):
        middle = FIRST + timedelta(hours=12)
        self.collect(FIRST, middle, ([], None))
        self.collect(middle, NOW, ([], "next"), TimeoutError())
        history = self.history()
        self.assertEqual(((FIRST, middle),), history.confirmed)
        self.assertEqual(((middle, NOW),), history.missing_ranges)
        self.assertEqual((), history.measurements)
        view = render_measurement_history(history)
        self.assertIn("조회 완료 12시간", view)
        self.assertIn("미확인 12시간", view)
