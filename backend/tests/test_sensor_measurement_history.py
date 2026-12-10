import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from admin_measurement_history import metric_points, render_measurement_history
from direct_history_pipeline import collect_direct_window
from mobile_history_pipeline import collect_mobile_window
from sensor_measurement_history import (
    compare_latest_measurements, read_direct_measurement_history, read_measurement_history,
)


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

    def test_mobile_coverage_and_inclusive_nearest_comparison(self):
        sensor = "sensor 31"
        measured = NOW - timedelta(minutes=10)
        early = measured - timedelta(seconds=60)
        late = measured + timedelta(seconds=60)
        self.collect(FIRST, NOW, ([
            reading(early, sensor=sensor, temp=20),
            reading(late, sensor=sensor, temp=30),
        ], None), sensor=sensor)
        collect_mobile_window(
            self.path, HistorySource([([
                reading(measured, sensor=sensor, mode="mobile", temp=25),
            ], "continue"), TimeoutError()]),
            sensor=sensor, start=FIRST, end=NOW, clock=lambda: NOW,
        )
        direct = read_measurement_history(self.db, sensor, mode="direct", as_of=NOW)
        mobile = read_measurement_history(self.db, sensor, mode="mobile", as_of=NOW)
        self.assertEqual((), direct.missing_ranges)
        self.assertEqual(((FIRST, NOW),), mobile.missing_ranges)
        self.assertEqual(1, len(mobile.measurements))
        temp, gas = compare_latest_measurements(direct, mobile)
        self.assertEqual(early, temp.direct.measured_at)
        self.assertEqual("ECO2", gas.metric)
        self.assertIsNone(gas.direct)
        self.assertEqual("DIRECT_GAS_KIND_UNCONFIRMED", gas.unavailable_reason)
        self.assertEqual(early, gas.nearby_direct.measured_at)
        view = render_measurement_history(direct, mobile)
        self.assertIn("Mobile eCO₂", view)
        self.assertIn("60초", view)
        self.assertIn("+5 °C", view)
        self.assertIn("Mobile 조회 범위", view)
        self.assertIn("가스 종류 미확정", view)
        self.assertIn("비교 불가 · Direct 가스 종류 미확정", view)

    def test_gas_kind_must_match_and_conflicting_direct_values_are_not_compared(self):
        sensor = "sensor 31"
        measured = NOW - timedelta(minutes=5)
        direct_stamp = measured - timedelta(seconds=30)
        self.collect(FIRST, NOW, ([
            reading(direct_stamp, sensor=sensor, temp=20, co2=500),
            reading(direct_stamp, sensor=sensor, temp=21, co2=500),
        ], None), sensor=sensor)
        collect_mobile_window(
            self.path, HistorySource([([
                reading(measured, sensor=sensor, mode="mobile", temp=23, co2=550),
            ], None)]),
            sensor=sensor, start=FIRST, end=NOW, clock=lambda: NOW,
        )
        mobile = read_measurement_history(self.db, sensor, mode="mobile", as_of=NOW)
        with self.db:
            self.db.execute("UPDATE direct_history_assessments SET gas_kind='CO2' WHERE mode='direct'")
        direct = read_measurement_history(self.db, sensor, mode="direct", as_of=NOW)
        temp, gas = compare_latest_measurements(direct, mobile)
        self.assertEqual("DIRECT_VALUE_CONFLICT", temp.unavailable_reason)
        self.assertIsNone(gas.direct)
        self.assertEqual("GAS_KIND_MISMATCH", gas.unavailable_reason)
        self.assertEqual("CO2", gas.nearby_direct.gas_kind)
        self.assertIn("비교 불가 · CO₂/eCO₂ 종류 불일치", render_measurement_history(direct, mobile))
        # Future metadata can identify the same gas type. Matching is then allowed.
        with self.db:
            self.db.execute("UPDATE direct_history_assessments SET gas_kind='ECO2' WHERE mode='direct'")
        direct = read_measurement_history(self.db, sensor, mode="direct", as_of=NOW)
        temp, gas = compare_latest_measurements(direct, mobile)
        self.assertIsNone(gas.unavailable_reason)
        self.assertEqual(50, gas.mobile.usable_value("ECO2") - gas.direct.usable_value("ECO2"))

    def test_valid_direct_gas_outside_time_limit_has_separate_unavailable_reason(self):
        sensor = "sensor 31"
        measured = NOW - timedelta(minutes=10)
        outside = measured - timedelta(seconds=60, microseconds=1000)
        within = measured - timedelta(seconds=20)
        self.collect(FIRST, NOW, ([
            reading(outside, sensor=sensor, co2=500),
            reading(within, sensor=sensor, co2=65000),
        ], None), sensor=sensor)
        with self.db:
            self.db.execute("UPDATE direct_history_assessments SET gas_kind='ECO2' WHERE mode='direct'")
        collect_mobile_window(
            self.path, HistorySource([([
                reading(measured, sensor=sensor, mode="mobile", co2=550),
            ], None)]),
            sensor=sensor, start=FIRST, end=NOW, clock=lambda: NOW,
        )
        direct = read_measurement_history(self.db, sensor, mode="direct", as_of=NOW)
        mobile = read_measurement_history(self.db, sensor, mode="mobile", as_of=NOW)
        temp, gas = compare_latest_measurements(direct, mobile)
        self.assertEqual(within, temp.direct.measured_at)
        self.assertEqual("NO_VALID_DIRECT_WITHIN_60_SECONDS", gas.unavailable_reason)
        self.assertIsNone(gas.direct)
        self.assertIsNone(gas.nearby_direct)
        self.assertIn("비교 불가 · 60초 이내 유효 Direct 측정값 없음",
                      render_measurement_history(direct, mobile))

    def test_unknown_mobile_gas_displays_reference_time_but_cannot_compare_values(self):
        measured = NOW - timedelta(minutes=10)
        reference_at = measured - timedelta(seconds=30)
        self.collect(FIRST, NOW, ([reading(reference_at, co2=500)], None))
        collect_mobile_window(
            self.path, HistorySource([([reading(measured, mode="mobile", co2=550)], None)]),
            sensor=SENSOR, start=FIRST, end=NOW, clock=lambda: NOW,
        )
        direct = read_measurement_history(self.db, SENSOR, mode="direct", as_of=NOW)
        mobile = read_measurement_history(self.db, SENSOR, mode="mobile", as_of=NOW)
        temp, gas = compare_latest_measurements(direct, mobile)
        self.assertEqual("MOBILE_GAS_KIND_UNCONFIRMED", gas.unavailable_reason)
        self.assertIsNone(gas.direct)
        self.assertEqual(reference_at, gas.nearby_direct.measured_at)
        self.assertEqual(550, gas.mobile.gas.value)
        page = render_measurement_history(direct, mobile)
        self.assertIn("비교 불가 · Mobile 가스 종류 미확정", page)
        self.assertNotIn("+50 ppm", page)

    def test_mobile_direct_cross_mode_response_is_excluded(self):
        sample = reading(NOW - timedelta(minutes=5), mode="mobile")
        self.collect(FIRST, NOW, ([sample], None))
        mobile = read_measurement_history(self.db, SENSOR, mode="mobile", as_of=NOW)
        self.assertEqual((), mobile.measurements)
        collect_mobile_window(
            self.path, HistorySource([([sample], None)]),
            sensor=SENSOR, start=FIRST, end=NOW, clock=lambda: NOW,
        )
        direct = read_measurement_history(self.db, SENSOR, mode="direct", as_of=NOW)
        mobile = read_measurement_history(self.db, SENSOR, mode="mobile", as_of=NOW)
        self.assertEqual((), direct.measurements)
        self.assertEqual(1, len(mobile.measurements))
