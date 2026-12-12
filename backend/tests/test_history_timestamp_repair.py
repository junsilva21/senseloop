import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from admin_measurement_history import metric_points, render_measurement_history
from admin_sensor_view import create_admin_router
from direct_history_pipeline import collect_direct_window
from direct_temperature_dataset import read_temperature_dataset
from history_database import HistoryDatabaseUnavailable
from measurement_quality_store import read_quality_checkpoints, read_recent_quality_transitions
from mobile_history_pipeline import collect_mobile_window
from repair_history_timestamps import LEGACY_VERSION, RepairError, run
from sensor_analysis.history import RULE_VERSION, SENSORS, assess_history, measurement_time, number
from sensor_read_model import read_direct_snapshots
from sensor_measurement_history import read_measurement_history

UTC = timezone.utc
SENSOR = "sensor 01"
AT = datetime(2026, 11, 14, 15, 0, 7, 28880, tzinfo=UTC)
START = AT.replace(second=0, microsecond=0)
END = START + timedelta(minutes=5)
NOW = END + timedelta(seconds=10)


def raw(timestamp=1794668407.0288808, **extra):
    return dict(sensor=SENSOR, mode="direct", timestamp=timestamp, temp=21, co2=530) | extra


def legacy_assess(row, evaluated):
    item = assess_history(row, evaluated)
    seconds = number(row.get("timestamp"))
    if seconds is not None and seconds * 1_000_000 != (seconds * 1_000_000).to_integral_value():
        errors = tuple(e for e in item.input_errors if e not in ("FUTURE_TIMESTAMP", "INVALID_TIMESTAMP"))
        item = replace(item, measured_at=None, input_errors=errors + ("INVALID_TIMESTAMP",))
    return replace(item, rule_version=LEGACY_VERSION)


class Source:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.cursors = []

    def fetch_page(self, *, cursor, **_):
        self.cursors.append(cursor)
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        rows, cursor = page
        return {"rows": rows, "next_cursor": cursor}


class TimestampPrecisionTest(unittest.TestCase):
    def test_real_api_fraction_float_and_string(self):
        for value in (1794668407.0288808, "1794668407.0288808"):
            with self.subTest(value=value):
                row = assess_history(raw(value), NOW)
                self.assertEqual(AT, row.measured_at)
                self.assertEqual((), row.input_errors)
                self.assertEqual(21, row.usable_value("TEMP"))
                self.assertEqual(value, row.raw["timestamp"])
                self.assertEqual(RULE_VERSION, row.rule_version)

    def test_fractional_future_limit_exact_before_normalization(self):
        clock = START
        base = int(clock.timestamp()) + 30
        for value, expected in ((f"{base}.000000000000000000000000001", "FUTURE_TIMESTAMP"),
                                (str(base), None), (f"{base-1}.9999999999", None)):
            self.assertEqual(expected, measurement_time(value, clock)[1])

    def test_floors_without_crossing_second_or_day_and_handles_negative(self):
        self.assertEqual(START-timedelta(microseconds=1),
                         measurement_time("1794668399.999999999", NOW)[0])
        self.assertEqual(datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
                         measurement_time("-0.0000001", NOW)[0])
        self.assertEqual(datetime.max.replace(tzinfo=UTC),
                         measurement_time("253402300799.999999999", NOW)[0])
        self.assertEqual(datetime.min.replace(tzinfo=UTC),
                         measurement_time("-62135596800", NOW)[0])
        for value in ("253402300800", "-62135596800.000000001", "NaN", "Infinity", True, None, "bad"):
            self.assertEqual((None, "INVALID_TIMESTAMP"), measurement_time(value, NOW))


class TimestampRepairTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history.sqlite3"
        self.backup = Path(folder.name) / "original.sqlite3"

    def collect(self, *pages, mode="direct", start=START, end=END, now=NOW, sensor=SENSOR, legacy=True):
        fn = collect_direct_window if mode == "direct" else collect_mobile_window
        src = Source(*pages)
        if legacy:
            with patch("direct_history_pipeline.assess_history", side_effect=legacy_assess):
                result = fn(self.path, src, sensor=sensor, start=start, end=end, clock=lambda: now)
        else:
            result = fn(self.path, src, sensor=sensor, start=start, end=end, clock=lambda: now)
        return result, src.cursors

    def rows(self, statement, params=(), path=None):
        with closing(sqlite3.connect(path or self.path)) as db:
            return db.execute(statement, params).fetchall()

    def dump(self):
        with closing(sqlite3.connect(self.path)) as db:
            return list(db.iterdump())

    def apply(self):
        return run(self.path, apply=True, backup=self.backup)

    def test_existing_and_new_records_admin_latest_graph_and_dataset(self):
        self.collect(([raw()], None))
        with closing(sqlite3.connect(self.path)) as db:
            before = read_measurement_history(db, SENSOR, mode="direct", as_of=NOW)
            self.assertEqual([], metric_points(before, "TEMP"))
            self.assertIsNone(read_direct_snapshots(db, as_of=NOW)[SENSOR].last_direct_at)
            self.assertIn("측정 시각 오류", render_measurement_history(before))
        original = self.rows("SELECT * FROM direct_history_assessments")
        raw_pages = self.rows("SELECT * FROM history_sync_pages")
        original_dump = self.dump()
        preview = run(self.path)
        self.assertFalse(preview["applied"])
        self.assertEqual(1, preview["usableTimestampAndIdentity"])
        self.assertEqual(original_dump, self.dump())
        result = self.apply()
        self.assertEqual(1, result["timestampReassessed"])
        self.assertEqual([("2026-11-15", 1)], self.rows("SELECT day, revision FROM temperature_dataset_recheck_requests"))
        self.assertEqual(original, self.rows("SELECT * FROM direct_history_assessments", path=self.backup))
        self.assertEqual(raw_pages, self.rows("SELECT * FROM history_sync_pages"))
        repaired = self.rows("SELECT * FROM direct_history_assessments")[0]
        self.assertEqual(original[0][:6], repaired[:6])
        self.assertEqual(original[0][7], repaired[7])  # original evaluated_at
        self.assertEqual(original[0][10:], repaired[10:])  # original per-field decisions
        self.assertEqual(AT.isoformat(), repaired[6])
        self.assertEqual(RULE_VERSION, repaired[8])
        self.assertEqual("[]", repaired[9])
        with closing(sqlite3.connect(self.path)) as db:
            history = read_measurement_history(db, SENSOR, mode="direct", as_of=NOW)
            self.assertEqual([(AT, 21)], metric_points(history, "TEMP"))
            self.assertEqual([(AT, 530)], metric_points(history, "UNKNOWN"))
            snapshot = read_direct_snapshots(db, as_of=NOW)[SENSOR]
            self.assertEqual(AT, snapshot.last_direct_at)
            self.assertEqual(NOW, snapshot.checked_at)
            self.assertEqual((), history.measurements[0].input_errors)
            self.assertEqual(NOW, history.measurements[0].evaluated_at)
            data = read_temperature_dataset(db, datetime(2026, 11, 15).date(),
                                            evaluated_at=START+timedelta(days=1), sensors=[SENSOR])
            self.assertEqual(1, data.independent_count)
            self.assertFalse(data.complete)  # only 5 minutes collected
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            html = endpoint(sensor=SENSOR, need="ALL", _=None).body.decode()
        self.assertIn("2026-11-15 00:00:07", html)
        self.assertIn('class="measurement-point"', html)
        # Filter choices are not active sensor findings.
        self.assertNotIn("측정 시각 오류", html.split("</form>", 1)[1])
        self.assertNotIn("<th scope=\"col\">전처리 판정 시각", html)
        self.assertEqual(0, run(self.path)["timestampReassessed"])
        later = raw("1794668707.123456789", temp=22)
        self.collect(([later], None), start=END, end=END+timedelta(minutes=5),
                     now=NOW+timedelta(minutes=5), legacy=False)
        with closing(sqlite3.connect(self.path)) as db:
            history = read_measurement_history(db, SENSOR, mode="direct", as_of=NOW+timedelta(minutes=5))
            self.assertEqual(2, len(metric_points(history, "TEMP")))
            self.assertEqual(2, len(metric_points(history, "UNKNOWN")))
            self.assertEqual(datetime(2026,11,14,15,5,7,123456,tzinfo=UTC),
                             read_direct_snapshots(db, as_of=NOW+timedelta(minutes=5))[SENSOR].last_direct_at)

    def test_only_timestamp_error_repaired_future_and_bad_data_stay_invalid(self):
        self.collect(([raw(temp=-50), raw("garbage"), raw(str(int(NOW.timestamp())+31)+".1234567")], None))
        self.apply()
        rows = self.rows("SELECT measured_at,input_errors,temperature FROM direct_history_assessments")
        self.assertEqual(3, len(rows))
        self.assertTrue(any(stamp == AT.isoformat() and errors == "[]" and
                            json.loads(temp)["error"] == "READ_FAILURE" for stamp, errors, temp in rows))
        self.assertTrue(any(stamp is None and "INVALID_TIMESTAMP" in errors for stamp, errors, _ in rows))
        self.assertTrue(any(stamp is not None and "FUTURE_TIMESTAMP" in errors for stamp, errors, _ in rows))
        self.assertEqual(2, self.rows("SELECT count(*) FROM history_timestamp_repairs")[0][0])

    def test_rebuild_quality_history_and_keep_other_paths(self):
        errors = [raw(f"{int(START.timestamp())+n}.1234567", temp=-50) for n in (1,2,3)]
        normals = [raw(f"{int(END.timestamp())+n}.1234567") for n in (1,2,3)]
        self.collect((errors, None))
        self.collect((normals, None), start=END, end=END+timedelta(minutes=5),
                     now=NOW+timedelta(minutes=5))
        self.collect(([raw(int(START.timestamp())+1, mode="mobile", temp=-50)], None), mode="mobile")
        unaffected = self.rows("SELECT * FROM measurement_quality_checkpoints WHERE mode='mobile'")
        self.apply()
        self.assertEqual(unaffected, self.rows("SELECT * FROM measurement_quality_checkpoints WHERE mode='mobile'"))
        with closing(sqlite3.connect(self.path)) as db:
            check = read_quality_checkpoints(db, as_of=NOW+timedelta(minutes=5))[(SENSOR,"direct")]
            self.assertTrue(all(not snap.reasons for snap in check.report.snapshots.values()))
            changes = read_recent_quality_transitions(db, SENSOR, as_of=NOW+timedelta(minutes=5))
            self.assertEqual(["CLEARED","ACTIVATED"], [t.action for t, _ in changes
                if t.code == "PERSISTENT_MEASUREMENT_ERROR" and t.scope.mode == "direct"])
            self.assertTrue(all(t.code != "TIMESTAMP_ERROR" for t, _ in changes if t.scope.mode == "direct"))
        self.assertEqual(0, run(self.path)["timestampReassessed"])

    def test_partial_mobile_window_resumes_without_refetch_or_marking_complete(self):
        row = raw(mode="mobile")
        self.collect(([row], "next"), TimeoutError(), mode="mobile")
        self.apply()
        self.assertEqual([], self.rows("SELECT name FROM sqlite_master WHERE name='temperature_dataset_recheck_requests'"))
        self.assertEqual([(AT.isoformat(), None)], self.rows("SELECT last_mobile_at,checked_at FROM mobile_history_windows"))
        self.assertEqual([("next",)], self.rows("SELECT next_cursor FROM history_sync_pages"))
        result, cursors = self.collect(([row], None), mode="mobile", now=NOW+timedelta(seconds=1), legacy=False)
        self.assertEqual(["next"], cursors)
        self.assertTrue(result.complete)
        self.assertEqual(AT, result.last_mobile_at)
        self.assertEqual([(AT.isoformat(),)], self.rows("SELECT measured_at FROM direct_history_assessments"))

    def test_contiguous_empty_window_latest_is_restored_and_failures_unchanged(self):
        self.collect(([raw()], None))
        end2 = END+timedelta(minutes=5)
        self.collect(([], None), start=END, end=end2, now=end2)
        self.collect(TimeoutError(), start=end2, end=end2+timedelta(minutes=5), now=end2+timedelta(minutes=5))
        failures = self.rows("SELECT * FROM direct_history_failures")
        self.apply()
        self.assertEqual(failures, self.rows("SELECT * FROM direct_history_failures"))
        with closing(sqlite3.connect(self.path)) as db:
            snapshot = read_direct_snapshots(db, as_of=end2+timedelta(minutes=5))[SENSOR]
            self.assertEqual(AT, snapshot.last_direct_at)
            self.assertFalse(snapshot.latest_available)
            self.assertEqual("DIRECT_DELAYED", snapshot.reason.value)

    def test_34_sensors_restore_old_and_new_measurements_and_keep_game_data(self):
        for sensor in SENSORS:
            first = raw(sensor=sensor)
            second = raw("1794668427.9999999", sensor=sensor, temp=23)
            self.collect(([first], "next"), ([first, second], None), sensor=sensor)
        with closing(sqlite3.connect(self.path)) as db, db:
            # Unrelated tables must not be changed by the migration.
            db.execute("CREATE TABLE attempts(session_id TEXT PRIMARY KEY, snapshot TEXT)")
            db.execute("INSERT INTO attempts VALUES ('mission-1','original')")
            db.execute("CREATE TABLE observations(event_id TEXT PRIMARY KEY, payload TEXT)")
            db.execute("INSERT INTO observations VALUES ('event-1','original')")
        pages = self.rows("SELECT * FROM history_sync_pages")
        report = self.apply()
        self.assertEqual(68, report["timestampReassessed"])
        self.assertEqual(34, report["affectedPaths"])
        self.assertEqual(pages, self.rows("SELECT * FROM history_sync_pages"))
        self.assertEqual([("mission-1", "original")], self.rows("SELECT * FROM attempts"))
        self.assertEqual([("event-1", "original")], self.rows("SELECT * FROM observations"))
        old_latest = datetime(2026,11,14,15,0,27,999999,tzinfo=UTC)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual({old_latest}, {s.last_direct_at for s in read_direct_snapshots(db, as_of=NOW).values()})
        second_backup = self.backup.with_name("again.sqlite3")
        before = self.dump()
        self.assertEqual(0, run(self.path, apply=True, backup=second_backup)["timestampReassessed"])
        self.assertEqual(before, self.dump())
        for sensor in SENSORS:
            self.collect(([raw("1794668707.123456789", sensor=sensor)], None), sensor=sensor,
                         start=END, end=END+timedelta(minutes=5),
                         now=NOW+timedelta(minutes=5), legacy=False)
        with closing(sqlite3.connect(self.path)) as db:
            snapshots = read_direct_snapshots(db, as_of=NOW+timedelta(minutes=5))
            self.assertEqual({datetime(2026,11,14,15,5,7,123456,tzinfo=UTC)},
                             {s.last_direct_at for s in snapshots.values()})
            for sensor in SENSORS:
                history = read_measurement_history(db, sensor, mode="direct", as_of=NOW+timedelta(minutes=5))
                self.assertEqual(3, len(metric_points(history, "TEMP")))
                self.assertEqual(3, len(metric_points(history, "UNKNOWN")))

    def test_missing_pages_aborts_atomically_and_keeps_backup(self):
        self.collect(([raw()], None))
        self.collect(([], None), start=END, end=END+timedelta(minutes=5), now=NOW+timedelta(minutes=5))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM history_sync_pages WHERE rows_json='[]'")
        before = self.dump()
        with self.assertRaises(RepairError):
            self.apply()
        self.assertEqual(before, self.dump())
        self.assertTrue(self.backup.is_file())

    def test_missing_raw_no_create_and_existing_backup_not_overwritten(self):
        with self.assertRaises(HistoryDatabaseUnavailable):
            run(self.path)
        self.assertFalse(self.path.exists())
        self.collect(([raw()], None))
        self.backup.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            self.apply()
        self.assertEqual(b"keep", self.backup.read_bytes())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM history_sync_pages")
        before = self.dump()
        with self.assertRaises(RepairError):
            run(self.path)
        self.assertEqual(before, self.dump())


if __name__ == "__main__":
    unittest.main()
