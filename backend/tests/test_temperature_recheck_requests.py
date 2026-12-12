from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from temperature_recheck_requests import (
    TABLE, read_temperature_recheck_requests, request_temperature_rechecks,
)
from repair_history_timestamps import RepairError, run
from direct_history_pipeline import collect_direct_window
from mobile_history_pipeline import collect_mobile_window
from test_history_timestamp_repair import AT, START, END, NOW, SENSOR, Source, raw, legacy_assess


DAY = date(2026, 11, 15)
PREVIOUS = DAY - timedelta(days=1)


class TemperatureRecheckRequestTest(TestCase):
    def test_uninitialized_read_and_rollback_are_read_only(self):
        with closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual({}, read_temperature_recheck_requests(db))
            self.assertFalse(db.in_transaction)
            with self.assertRaises(ValueError):
                request_temperature_rechecks(db, [DAY], requested_at=NOW)
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual({}, request_temperature_rechecks(db, [], requested_at=NOW))
            self.assertEqual({}, read_temperature_recheck_requests(db))
            self.assertEqual({DAY: 1}, request_temperature_rechecks(db, [DAY, DAY], requested_at=NOW))
            self.assertEqual({DAY: 1}, read_temperature_recheck_requests(db))
            db.rollback()
            self.assertEqual({}, read_temperature_recheck_requests(db))
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone())

    def test_distinct_days_revisions_and_rollback(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("BEGIN")
            request_temperature_rechecks(db, [DAY, PREVIOUS, DAY], requested_at=NOW)
            db.commit()
            db.execute("BEGIN")
            self.assertEqual({DAY: 2}, request_temperature_rechecks(db, [DAY], requested_at=NOW))
            db.commit()
            db.execute("BEGIN")
            request_temperature_rechecks(db, [DAY], requested_at=NOW)
            db.rollback()
            self.assertEqual({PREVIOUS: 1, DAY: 2}, read_temperature_recheck_requests(db))
            self.assertEqual(2, db.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0])

    def test_invalid_input_does_not_write(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("BEGIN")
            for days, stamp in (([DAY, NOW], NOW), ([DAY], NOW.replace(tzinfo=None))):
                with self.assertRaises(ValueError):
                    request_temperature_rechecks(db, days, requested_at=stamp)
            self.assertEqual({}, read_temperature_recheck_requests(db))

    def test_actual_repair_requests_only_direct_kst_dates_and_preserves_basis(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "history.sqlite3"
            def collect(mode, rows, start, end):
                fn = collect_direct_window if mode == "direct" else collect_mobile_window
                with patch("direct_history_pipeline.assess_history", side_effect=legacy_assess):
                    self.assertTrue(fn(path, Source((rows,None)), sensor=SENSOR,
                                       start=start, end=end, clock=lambda: NOW).complete)
            previous = raw("1794668399.999999999")
            collect("direct", [previous, raw(), raw(temp=23)], START-timedelta(minutes=1), END)
            # Mobile-only KST date is not a Direct temperature change.
            old = START-timedelta(days=2)
            collect("mobile", [raw(str(int(old.timestamp()))+".123456789",mode="mobile")],
                    old, old+timedelta(minutes=1))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE game_temperature_basis(day TEXT PRIMARY KEY, q33 TEXT, q67 TEXT)")
                db.execute("INSERT INTO game_temperature_basis VALUES (?, '20','25')",(DAY.isoformat(),))
                before = db.execute("SELECT window_key,checked_at FROM direct_history_windows").fetchall()
                basis = db.execute("SELECT * FROM game_temperature_basis").fetchall()
            preview = run(path)
            self.assertEqual([PREVIOUS.isoformat(),DAY.isoformat()],preview["temperatureRecheckDays"])
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual({},read_temperature_recheck_requests(db))
            result = run(path,apply=True,backup=Path(folder)/"backup.sqlite3")
            self.assertEqual(preview["temperatureRecheckDays"],result["temperatureRecheckDays"])
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual({PREVIOUS:1,DAY:1},read_temperature_recheck_requests(db))
                self.assertEqual(before,db.execute("SELECT window_key,checked_at FROM direct_history_windows").fetchall())
                self.assertEqual(basis,db.execute("SELECT * FROM game_temperature_basis").fetchall())
            self.assertEqual([],run(path,apply=True,backup=Path(folder)/"second.sqlite3")["temperatureRecheckDays"])
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual({PREVIOUS:1,DAY:1},read_temperature_recheck_requests(db))

    def test_repair_failure_rolls_back_requests_and_assessments(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"history.sqlite3"
            with patch("direct_history_pipeline.assess_history",side_effect=legacy_assess):
                collect_direct_window(path,Source(([raw()],None)),sensor=SENSOR,
                                      start=START,end=END,clock=lambda:NOW)
            with closing(sqlite3.connect(path)) as db:
                before=list(db.iterdump())
            # Fail after requests have been written, before the outer commit.
            from repair_history_timestamps import request_temperature_rechecks as original
            def fail(db,days,**kwargs):
                original(db,days,**kwargs)
                raise RepairError("fixture after queue write")
            with patch("repair_history_timestamps.request_temperature_rechecks",side_effect=fail):
                with self.assertRaises(RepairError):
                    run(path,apply=True,backup=Path(folder)/"backup.sqlite3")
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(before,list(db.iterdump()))
                self.assertEqual({},read_temperature_recheck_requests(db))
