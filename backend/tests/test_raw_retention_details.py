"""Detailed raw preservation inventory follows the approved #39 read-only policy."""
import io
import json
import sqlite3
import unittest
from collections import Counter
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from direct_history_pipeline import collect_direct_window
from mobile_history_pipeline import collect_mobile_window
from raw_retention_audit import REVIEW, audit_retention
from raw_retention_details import audit_retention_details, main
from repair_history_timestamps import LEGACY_VERSION
from test_sensor_read_model import HistorySource

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=9)
SENSOR = "sensor 01"


class RawRetentionDetailsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "raw.sqlite3"

    def collect(self, *, sensor=SENSOR, mode="direct", end=OLD, empty=False):
        raw = {"sensor": sensor, "mode": mode, "timestamp": (end-timedelta(minutes=1)).timestamp(),
               "temp": 21, "co2": 510, "sender": "private-sender"}
        collect = collect_direct_window if mode == "direct" else collect_mobile_window
        result = collect(self.path, HistorySource([] if empty else [raw]), sensor=sensor,
                         start=end-timedelta(hours=1), end=end, clock=lambda: end)
        self.assertTrue(result.complete)
        return raw

    def update(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql, args)

    def mark_pending(self, raw):
        from sensor_analysis.history import history_row_fingerprint
        self.update("""UPDATE direct_history_assessments SET rule_version=?,measured_at=NULL,
            input_errors='["INVALID_TIMESTAMP"]' WHERE fingerprint=?""",
            (LEGACY_VERSION, history_row_fingerprint(raw)))

    def audit(self, **kwargs):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            report = audit_retention_details(db, as_of=NOW, **kwargs)
            self.assertFalse(db.in_transaction)
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(report["deletion_allowed"])
        self.assertTrue(all(not w["deletion_allowed"] for w in report["windows"]))
        self.assertNotIn("private-sender", json.dumps(report))
        return report

    def test_pending_repair_marks_other_old_windows_on_same_path(self):
        normal = OLD-timedelta(days=2)
        empty = OLD-timedelta(days=1)
        self.collect(end=normal)
        self.collect(end=empty, empty=True)
        raw = self.collect()
        self.collect(mode="mobile")
        self.collect(sensor="sensor 02")
        self.mark_pending(raw)
        report = self.audit(older_only=True)
        self.assertEqual(5, report["total_matching_windows"])
        self.assertEqual(1, report["legacy_timestamp_backlog"]["total"])
        by_end = {w["end_at"]: w for w in report["windows"]
                  if w["sensor_id"] == SENSOR and w["mode"] == "direct"}
        for end in (normal, empty, OLD):
            window = by_end[end.isoformat(timespec="microseconds")]
            self.assertEqual((end-timedelta(hours=1)).isoformat(timespec="microseconds"),
                             window["start_at"])
            self.assertIn("PENDING_LEGACY_TIMESTAMP_REPAIR_PATH", window["preservation_reasons"])
            self.assertIn("FUTURE_TIMESTAMP_OR_QUALITY_REPLAY_SOURCE", window["preservation_reasons"])
            self.assertEqual(1, window["pending_legacy_assessments_on_path"])
            self.assertEqual(int(end==OLD), window["pending_legacy_raw_refs_in_window"]["unique_matches"])
            if end != OLD:
                self.assertEqual(REVIEW, window["aggregate_reason"])
        for window in report["windows"]:
            if (window["sensor_id"], window["mode"]) != (SENSOR, "direct"):
                self.assertEqual(0, window["pending_legacy_assessments_on_path"])
                self.assertNotIn("PENDING_LEGACY_TIMESTAMP_REPAIR_PATH", window["preservation_reasons"])
                self.assertIn("FUTURE_TIMESTAMP_OR_QUALITY_REPLAY_SOURCE", window["preservation_reasons"])

    def test_actual_raw_membership_across_windows_not_assessment_path(self):
        raw = self.collect()
        self.collect(mode="mobile")
        self.mark_pending(raw)
        self.update("UPDATE history_sync_pages SET rows_json=? WHERE window_key LIKE '%mobile-analysis%'",
                    (json.dumps([raw, raw, "invalid entry"]),))
        row = self.audit(sensor=SENSOR, mode="mobile")["windows"][0]
        self.assertEqual(0, row["pending_legacy_assessments_on_path"])
        self.assertEqual("PARTIAL", row["pending_legacy_raw_refs_in_window"]["status"])
        self.assertEqual(1, row["pending_legacy_raw_refs_in_window"]["unique_matches"])
        self.assertEqual([{"sensor_id": SENSOR, "mode": "direct", "unique_matches": 1}],
                         row["pending_legacy_raw_refs_in_window"]["assessment_paths"])
        self.assertIn("PENDING_LEGACY_TIMESTAMP_RAW_REFERENCE", row["preservation_reasons"])

    def test_metadata_only_completed_window_is_visible_not_counted(self):
        self.collect(end=OLD-timedelta(days=1))
        raw = self.collect()
        self.mark_pending(raw)
        # Deliberately incomplete synthetic fixture; never a production deletion.
        self.update("DELETE FROM history_sync_pages WHERE window_key LIKE ?",
                    ("%"+(OLD-timedelta(days=1)).isoformat()+"%",))
        rows = self.audit()["windows"]
        self.assertEqual(2, len(rows))
        row, = (w for w in rows if not w["counted_in_aggregate"])
        self.assertIsNone(row["aggregate_reason"])
        self.assertEqual("COMPLETED_WINDOW_RAW_MISSING", row["raw_status"])
        self.assertIn("PENDING_LEGACY_TIMESTAMP_REPAIR_PATH", row["preservation_reasons"])
        self.assertIsNone(row["pending_legacy_raw_refs_in_window"]["unique_matches"])

    def test_unknown_corrupt_sources_and_backlog_do_not_look_safe(self):
        raw = self.collect()
        self.mark_pending(raw)
        self.update("UPDATE direct_history_assessments SET input_errors='{broken'")
        self.update("UPDATE history_sync_pages SET rows_json='{broken'")
        self.update("INSERT INTO history_sync_pages VALUES('private-unknown-key',1,'[]',NULL)")
        report = self.audit()
        self.assertEqual("PARTIAL", report["legacy_timestamp_backlog"]["status"])
        self.assertEqual(1, report["legacy_timestamp_backlog"]["malformed"])
        self.assertNotIn("private-unknown-key", json.dumps(report))
        rows = {w["mode"]:w for w in report["windows"]}
        self.assertEqual("PARTIAL", rows["direct"]["pending_legacy_raw_refs_in_window"]["status"])
        self.assertIn("REPAIR_BACKLOG_NOT_FULLY_CONFIRMED", rows["direct"]["preservation_reasons"])
        self.assertEqual("UNCONFIRMED", rows["unknown"]["identity_status"])
        self.assertIsNone(rows["unknown"]["sensor_id"])
        self.assertIsNone(rows["unknown"]["start_at"])

    def test_filter_pagination_boundary_and_aggregate_counts(self):
        self.collect()
        self.collect(mode="mobile")
        self.collect(sensor="sensor 02", end=NOW-timedelta(days=7))
        self.collect(sensor="sensor 03", end=NOW-timedelta(hours=1))
        report = self.audit()
        with closing(sqlite3.connect(self.path)) as db:
            totals = audit_retention(db, as_of=NOW)["history"]["by_mode"]
        counts = Counter((w["mode"], w["aggregate_reason"]) for w in report["windows"])
        self.assertEqual(counts, Counter({(mode, reason): count["windows"]
                         for mode, reasons in totals.items() for reason,count in reasons.items()}))
        older = self.audit(older_only=True)
        self.assertEqual(2, older["total_matching_windows"])
        first = self.audit(older_only=True, limit=1)
        second = self.audit(older_only=True, limit=1, offset=first["next_offset"])
        self.assertEqual(older["windows"], first["windows"]+second["windows"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(1, self.audit(sensor=SENSOR, mode="direct", older_only=True)["total_matching_windows"])

    def test_missing_schema_transaction_and_cli_read_only(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            db.execute("CREATE TABLE caller_owned(value)")
            self.assertEqual("NOT_AVAILABLE", audit_retention_details(db, as_of=NOW)["status"])
            self.assertTrue(db.in_transaction)
            db.rollback()
        self.collect()
        before = self.path.read_bytes()
        with patch("sys.argv", ["raw_retention_details", "--db",str(self.path),
                               "--sensor", SENSOR,"--mode","direct"]), redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(0, main())
        report = json.loads(stdout.getvalue())
        self.assertEqual(1, report["total_matching_windows"])
        self.assertFalse(report["deletion_allowed"])
        self.assertEqual(before, self.path.read_bytes())
        missing = self.path.with_name("missing.sqlite3")
        for args in (["--db",str(missing)], ["--db",str(self.path),"--apply"],
                     ["--db",str(self.path),"--limit","0"]):
            with patch("sys.argv", ["raw_retention_details",*args]), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(2, error.exception.code)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
