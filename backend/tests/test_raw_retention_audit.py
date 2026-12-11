"""Retention inventory must never write or authorize raw deletion."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from direct_history_pipeline import collect_direct_window
from field_ble_quality_store import refresh_field_ble_checkpoints
from mobile_history_pipeline import collect_mobile_window
from raw_retention_audit import REVIEW, audit_retention, main
from test_ble_measurement_time import binding, event
from test_sensor_read_model import HistorySource

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=9)
SENSOR = "sensor 01"


class PartialSource:
    def __init__(self, row):
        self.row = row

    def fetch_page(self, **kwargs):
        if kwargs.get("cursor") is None:
            return {"rows": [self.row], "next_cursor": "private-cursor"}
        raise TimeoutError()


class RawRetentionAuditTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "retention.sqlite3"

    def collect(self, mode="direct", sensor=SENSOR, end=OLD, checked=None, *, partial=False, invalid=False,
                empty=False):
        raw = {"sensor": sensor, "mode": mode, "timestamp": (end-timedelta(minutes=1)).timestamp(),
               "temp": 21, "co2": 510, "sender": "private-sender"}
        if invalid:
            raw["timestamp"] = "invalid"
        source = PartialSource(raw) if partial else HistorySource([] if empty else [raw])
        collect = collect_direct_window if mode == "direct" else collect_mobile_window
        return collect(self.path, source, sensor=sensor, start=end-timedelta(hours=1),
                       end=end, clock=lambda: checked or end)

    def audit(self, days=7):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            result = audit_retention(db, as_of=NOW, days=days)
            self.assertFalse(db.in_transaction)
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["deletion_allowed"])
        return result

    def update(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql, args)

    def test_complete_old_direct_and_mobile_are_review_only(self):
        self.assertTrue(self.collect().complete)
        self.assertTrue(self.collect(mode="mobile").complete)
        report = self.audit()
        for mode in ("direct", "mobile"):
            item = report["history"]["by_mode"][mode][REVIEW]
            self.assertEqual(1, item["windows"])
            self.assertEqual(1, item["pages"])
            self.assertEqual(1, item["known_raw_rows"])
            self.assertGreater(item["payload_bytes"], 0)
        self.assertIn("attempts", report["protected_tables"])
        self.assertNotIn("private-sender", json.dumps(report))
        self.assertIn("Preserve temperature dataset", " ".join(report["review_requirements"]))

    def test_partial_old_cursor_is_preserved(self):
        self.assertFalse(self.collect(partial=True).complete)
        audit = self.audit()["history"]
        report = audit["by_mode"]["direct"]
        self.assertEqual(1, report["WINDOW_INCOMPLETE"]["pages"])
        self.assertEqual(1, audit["age_by_window_end"]["direct"]["OLDER_THAN_CUTOFF"]["pages"])
        self.assertNotIn(REVIEW, report)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual("private-cursor", db.execute("SELECT next_cursor FROM history_sync_pages").fetchone()[0])

    def test_late_collected_and_exact_cutoff_remain_retained(self):
        self.collect(sensor="sensor 02", checked=NOW-timedelta(days=2))
        self.collect(sensor="sensor 03", end=NOW-timedelta(days=7))
        audit = self.audit()["history"]
        report = audit["by_mode"]["direct"]
        self.assertEqual(2, report["WITHIN_RETENTION_OR_LATE_COLLECTION"]["windows"])
        self.assertEqual(1, audit["age_by_window_end"]["direct"]["OLDER_THAN_CUTOFF"]["windows"])
        self.assertEqual(1, audit["age_by_window_end"]["direct"]["AT_OR_AFTER_CUTOFF"]["windows"])

    def test_short_config_still_protects_yesterday_kst_and_recent_graph(self):
        self.collect(end=NOW-timedelta(hours=26))
        report = self.audit(days=1)["history"]["by_mode"]["direct"]
        self.assertEqual(1, report["RECENT_GRAPH_OR_PREVIOUS_KST_DAY"]["pages"])
        self.assertNotIn(REVIEW, report)

    def test_missing_assessment_or_quality_ledger_blocks_candidate(self):
        self.collect()
        self.update("DELETE FROM measurement_quality_seen")
        report = self.audit()["history"]["by_mode"]["direct"]
        self.assertIn("ASSESSMENT_OR_QUALITY_LEDGER_UNCONFIRMED", report)

    def test_incompatible_or_incomplete_quality_checkpoint_blocks_candidate(self):
        self.collect()
        self.update("UPDATE measurement_quality_checkpoints SET bootstrap_incomplete=1")
        self.assertIn("QUALITY_CHECKPOINT_UNCONFIRMED", self.audit()["history"]["by_mode"]["direct"])
        self.update("UPDATE measurement_quality_checkpoints SET bootstrap_incomplete=0, rule_version='old'")
        self.assertIn("QUALITY_CHECKPOINT_UNCONFIRMED", self.audit()["history"]["by_mode"]["direct"])

    def test_missing_or_invalid_page_chain_and_malformed_payload_are_reported(self):
        self.collect(sensor="sensor 01")
        self.collect(sensor="sensor 02")
        self.update("UPDATE history_sync_pages SET page_number=3 WHERE window_key LIKE '%sensor 01%'")
        self.update("UPDATE history_sync_pages SET rows_json='{broken' WHERE window_key LIKE '%sensor 02%'")
        report = self.audit()["history"]["by_mode"]["direct"]["PAGE_CHAIN_OR_PAYLOAD_UNCONFIRMED"]
        self.assertEqual(2, report["windows"])
        self.assertEqual(1, report["unreadable_pages"])

    def test_unconfirmed_source_time_and_unknown_window_are_not_candidates(self):
        self.collect(invalid=True)
        self.update("INSERT INTO history_sync_pages VALUES('legacy',1,'[]',NULL)")
        report = self.audit()["history"]["by_mode"]
        self.assertIn("ASSESSMENT_OR_QUALITY_LEDGER_UNCONFIRMED", report["direct"])
        self.assertIn("WINDOW_IDENTITY_UNKNOWN", report["unknown"])

    def make_ble(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
            for session, state, completed in (
                ("old", "COMPLETED", OLD+timedelta(minutes=2)),
                ("pending", "COMPLETION_PENDING", None),
                ("late", "COMPLETED", NOW-timedelta(days=1)),
            ):
                snapshot = {"sensorBinding":binding()}
                if completed:
                    snapshot["completion"] = {"completedAt":completed.isoformat(timespec="microseconds")}
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                           (session,SENSOR,"private-user",state,json.dumps(snapshot),OLD.isoformat(),None))
                observed = OLD+timedelta(seconds=30)
                evidence = event(f"{session}-event", observed, observed)
                db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                           (session,evidence["eventId"],json.dumps(evidence),"ACTIVE_QUALIFIED",None))
        refresh_field_ble_checkpoints(self.path, as_of=OLD+timedelta(minutes=3))
        # An orphan/late arrival was not present at the refresh.
        evidence = event("unimported", OLD+timedelta(seconds=60), OLD)
        self.update("INSERT INTO observations VALUES(?,?,?,?,?)",
                    ("old","unimported",json.dumps(evidence),"ACTIVE_QUALIFIED",None))
        self.update("INSERT INTO observations VALUES(?,?,?,?,?)",
                    ("orphan","orphan",json.dumps(evidence),"ACTIVE_QUALIFIED",None))

    def test_ble_candidate_requires_final_old_completion_and_import(self):
        self.make_ble()
        report = self.audit()["ble"]
        self.assertEqual("AVAILABLE", report["checkpoint_status"])
        counts = {key:value["observations"] for key,value in report["by_reason"].items()}
        self.assertEqual({REVIEW:1, "SESSION_OR_FINAL_COMPLETION_UNCONFIRMED":1,
                          "RECENT_COMPLETION":1, "BLE_INPUT_NOT_CONFIRMED_IMPORTED":1,
                          "SESSION_UNCONFIRMED":1}, counts)
        self.assertEqual(5, report["age_by_observed_at"]["OLDER_THAN_CUTOFF"]["observations"])
        self.assertNotIn("private-user", json.dumps(report))

    def test_ble_checkpoint_version_mismatch_never_marks_candidate(self):
        self.make_ble()
        self.update("UPDATE field_ble_meta SET version='unsupported'")
        report = self.audit()["ble"]
        self.assertEqual("VERSION_MISMATCH", report["checkpoint_status"])
        self.assertNotIn(REVIEW, report["by_reason"])
        self.assertEqual(2, report["by_reason"]["BLE_CHECKPOINT_UNCONFIRMED"]["observations"])

    def test_missing_tables_and_caller_transaction_are_read_only(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            db.execute("CREATE TABLE uncommitted(value TEXT)")
            report = audit_retention(db, as_of=NOW)
            self.assertEqual("NOT_AVAILABLE", report["history"]["status"])
            self.assertEqual("NOT_AVAILABLE", report["ble"]["status"])
            self.assertTrue(db.in_transaction)
            db.rollback()
            self.assertEqual([], db.execute("SELECT name FROM sqlite_master").fetchall())

    def test_cli_missing_db_and_unsupported_delete_do_not_create_files(self):
        for args in (["--db",str(self.path)], ["--db",str(self.path),"--apply"]):
            with patch("sys.argv", ["raw_retention_audit",*args]), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(2,error.exception.code)
            self.assertFalse(self.path.exists())

    def test_cli_reports_only_aggregates_without_mutating_db(self):
        self.collect()
        before=self.path.read_bytes()
        out=io.StringIO()
        with patch("sys.argv",["raw_retention_audit","--db",str(self.path),"--days","7"]), redirect_stdout(out):
            self.assertEqual(0,main())
        report=json.loads(out.getvalue())
        self.assertEqual(7,report["retention_days"])
        self.assertFalse(report["deletion_allowed"])
        self.assertNotIn("private-sender",out.getvalue())
        self.assertEqual(before,self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
