import json
import sqlite3
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from direct_history_pipeline import collect_direct_window
from direct_temperature_dataset import read_temperature_dataset
from history_page_payload import page_members
from measurement_quality_store import read_quality_checkpoints
from mobile_history_pipeline import collect_mobile_window
from raw_retention_audit import audit_retention
from raw_retention_cleanup import run_cleanup
from repair_history_timestamps import LEGACY_VERSION, rebuild_path
from sensor_measurement_history import read_measurement_history
from test_direct_temperature_dataset import HistorySource


SENSOR = "sensor 01"
DAY = date(2026, 12, 10)
START = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
END = START + timedelta(days=1)
NOW = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)


class RawRetentionCleanupTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "retention.sqlite3"

    def collect(self, *, mode="direct", start=START, end=END, checked=None, partial=False, bad_time=False):
        collect = collect_direct_window if mode == "direct" else collect_mobile_window
        row = {"sensor": SENSOR, "mode": mode, "timestamp": "unparseable" if bad_time else start.timestamp(),
               "temp": 19, "co2": 540, "sender": "original-lab-sender"}
        pages = [([row], "resume")]
        pages.append(TimeoutError() if partial else ([{**row, "temp": 23, "timestamp": (
            "also-unparseable" if bad_time else (start + timedelta(minutes=5)).timestamp())}], None))
        return collect(self.path, HistorySource(pages), sensor=SENSOR, start=start, end=end,
                       clock=lambda: checked or end)

    def test_compaction_preserves_history_temperature_cursor_and_quality_rebuild(self):
        self.assertTrue(self.collect().complete)
        self.assertTrue(self.collect(mode="mobile").complete)
        with closing(sqlite3.connect(self.path)) as db:
            def read(mode):
                return read_measurement_history(db, SENSOR, mode=mode, as_of=NOW, start=START, end=END)

            def dataset():
                return read_temperature_dataset(db, DAY, sensors=(SENSOR,), evaluated_at=NOW)

            before_db = self.path.read_bytes()
            preview = run_cleanup(db, as_of=NOW)
            self.assertFalse(preview["applied"])
            self.assertEqual(before_db, self.path.read_bytes())
            before = {mode: read(mode) for mode in ("direct", "mobile")}
            temperature = dataset()
            self.assertTrue(temperature.complete)
            quality = read_quality_checkpoints(db, as_of=NOW)
            applied = run_cleanup(db, as_of=NOW, apply=True)
            self.assertEqual(preview["history"], applied["history"])
            self.assertEqual((2, 4), (applied["history"]["windows"], applied["history"]["pages"]))
            self.assertNotIn(b"original-lab-sender", self.path.read_bytes())
            pages = db.execute("SELECT rows_json,next_cursor FROM history_sync_pages ORDER BY window_key,page_number")
            self.assertEqual(["resume", None, "resume", None], [cursor for page, cursor in pages
                             if page_members(page)[0]])
            self.assertEqual(temperature, dataset())
            for mode, original in before.items():
                after = read(mode)
                self.assertEqual(original.confirmed, after.confirmed)
                self.assertEqual(original.checked_at, after.checked_at)
                self.assertEqual([row.fingerprint for row in original.measurements],
                                 [row.fingerprint for row in after.measurements])
                self.assertEqual([row.temperature for row in original.measurements],
                                 [row.temperature for row in after.measurements])
                self.assertTrue(all(not row.raw for row in after.measurements))
            self.assertEqual(0, run_cleanup(db, as_of=NOW, apply=True)["history"]["windows"])
            audit = audit_retention(db, as_of=NOW)
            self.assertIn("RAW_RETAINED_AS_REFERENCES", audit["history"]["by_mode"]["direct"])
            db.execute("BEGIN")
            rebuild_path(db, SENSOR, "direct")
            rebuild_path(db, SENSOR, "mobile")
            self.assertEqual(quality, read_quality_checkpoints(db, as_of=NOW))
            db.rollback()

    def test_preserves_boundary_late_collection_incomplete_and_timestamp_repair_sources(self):
        self.collect(start=START - timedelta(days=2), end=END - timedelta(days=2), bad_time=True)
        self.collect(start=START - timedelta(days=1), end=END - timedelta(days=1), partial=True)
        self.collect(checked=NOW - timedelta(days=1))
        cutoff = NOW - timedelta(days=7)
        self.collect(start=cutoff - timedelta(hours=1), end=cutoff, mode="mobile")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE direct_history_assessments SET rule_version=? WHERE measured_at IS NULL",
                       (LEGACY_VERSION,))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(0, run_cleanup(db, as_of=NOW, apply=True)["history"]["windows"])
            self.assertTrue(all(isinstance(json.loads(page), list) for (page,) in db.execute(
                "SELECT rows_json FROM history_sync_pages")))

    def test_rolls_back_history_if_later_stage_fails(self):
        self.collect()
        with closing(sqlite3.connect(self.path)) as db:
            before = db.execute("SELECT rows_json FROM history_sync_pages").fetchall()
            with patch("raw_retention_cleanup.compact_observations", side_effect=sqlite3.OperationalError):
                with self.assertRaises(sqlite3.OperationalError):
                    run_cleanup(db, as_of=NOW, apply=True)
            self.assertFalse(db.in_transaction)
            self.assertEqual(before, db.execute("SELECT rows_json FROM history_sync_pages").fetchall())
