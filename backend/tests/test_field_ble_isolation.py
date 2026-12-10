"""A broken optional BLE materialization must not take down Research collection."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from admin_sensor_view import create_admin_router, display_time
from direct_sync_worker import main, run_mode_cycle
from field_ble_quality_store import (
    BleCheckpointIncompatible, STORE_VERSION, read_field_ble_checkpoint,
    refresh_field_ble_checkpoints,
)
from sensor_read_model import DirectSnapshot, read_field_evidence, summarize_confirmed_reasons
from test_field_ble_quality import SENSOR, at, binding, event, reasons, PERSISTENT


class FieldBleIsolationTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "shared.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY, sensor_id, user_id, status, snapshot,
                                      started_at, reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                       ("s1", SENSOR, "user1", "ACTIVE", json.dumps({"sensorBinding": binding()}),
                        at(0).isoformat(), None))
            for minute in (0, 1, 2):
                item = event(f"err-{minute}", minute, temp=-5000)
                db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                           ("s1", item["eventId"], json.dumps(item), "ACTIVE_QUALIFIED", None))
        refresh_field_ble_checkpoints(self.path, as_of=at(10))
        self.modify("UPDATE field_ble_meta SET version='future-unsupported'")
        self.requests = []
        self.clock = at(20)

    def modify(self, sql, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql, params)

    def rows(self, sql, params=()):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql, params).fetchall()

    def ledger(self):
        return {table: self.rows(f"SELECT * FROM {table} ORDER BY 1,2")
                for table in ("field_ble_meta", "field_ble_inputs", "field_ble_checkpoints",
                              "field_ble_transitions", "observations", "attempts")}

    def field(self, now=at(21)):
        with closing(sqlite3.connect(self.path)) as db:
            return read_field_evidence(db, as_of=now, sensors=(SENSOR,))[SENSOR]

    def admin(self, sensor=None, now=at(21)):
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            return endpoint(sensor=sensor, need="ALL", _=None)

    def fake_history(self, request, timeout):
        query = parse_qs(urlsplit(request.full_url).query)
        mode, sensor = query["mode"][0], query["sensor"][0]
        stamp = datetime.fromisoformat(query["end"][0]) - timedelta(minutes=1)
        self.requests.append((mode, sensor, stamp))
        return io.BytesIO(json.dumps({"rows": [{
            "sensor": sensor, "mode": mode, "timestamp": stamp.timestamp(),
            "temp": 21, "co2": 500,
        }], "next_cursor": None}).encode())

    def cli(self, *, mobile=False, once=True, on_sleep=None):
        # The real worker and both real collection pipelines run, using fake HTTP
        # responses only. Fix the schedule clock, without modifying DB state.
        def mode_cycle(*args, **kwargs):
            return run_mode_cycle(*args, **{**kwargs, "clock": lambda: self.clock})
        with patch.dict("os.environ", {"RESEARCH_BASE_URL": "https://research.example",
                                      "RESEARCH_API_KEY": "test-key"}), \
                patch("sys.argv", ["direct_sync_worker", "--db", str(self.path),
                                   "--require-existing-db", *(["--once"] if once else []),
                                   *(["--include-mobile"] if mobile else [])]), \
                patch("history_client.urlopen", side_effect=self.fake_history), \
                patch("history_client.sleep"), \
                patch("direct_sync_worker.run_mode_cycle", side_effect=mode_cycle), \
                patch("direct_sync_worker.sleep", side_effect=on_sleep), \
                redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            if once:
                code = main()
            else:
                # Interrupt after two completed cycles, not while collecting.
                with self.assertRaises(KeyboardInterrupt):
                    main()
                code = 0
        return code, [json.loads(line) for line in stdout.getvalue().splitlines()], stderr.getvalue()

    def test_version_mismatch_does_not_block_direct_or_mobile_worker_and_admin(self):
        before = self.ledger()
        # Reproduce the actual reviewer issue, with only rule version changed.
        with self.assertRaises(BleCheckpointIncompatible) as exc:
            refresh_field_ble_checkpoints(self.path, as_of=at(20))
        self.assertEqual("VERSION_MISMATCH", exc.exception.code)
        code, reports, logs = self.cli()
        self.assertEqual(0, code)
        self.assertTrue(reports and all(report["complete"] for report in reports))
        self.assertIn("[VERSION_MISMATCH]", logs)
        self.assertIn("Research collection continues", logs)
        self.assertEqual({"direct"}, {mode for mode, _, _ in self.requests})
        self.assertEqual(34, len({sensor for _, sensor, _ in self.requests}))
        self.assertEqual(before, self.ledger())

        self.clock = at(25)
        self.requests.clear()
        code, reports, logs = self.cli(mobile=True)
        self.assertEqual(0, code)
        self.assertEqual({"direct", "mobile"}, {report["mode"] for report in reports})
        self.assertTrue(all(report["complete"] for report in reports))
        self.assertEqual({"direct", "mobile"}, {mode for mode, _, _ in self.requests})
        self.assertEqual(before, self.ledger())
        for mode in ("direct", "mobile"):
            self.assertEqual([(34,)], self.rows(
                f"SELECT count(DISTINCT sensor) FROM {mode}_history_windows WHERE checked_at IS NOT NULL"))
        self.assertEqual([(34,)], self.rows(
            "SELECT count(DISTINCT sensor) FROM direct_history_assessments WHERE mode='direct'"))
        with patch("sensor_read_model.observation_rows", side_effect=AssertionError("raw replay")), \
             patch("sensor_read_model.replay_ble_quality", side_effect=AssertionError("raw replay")):
            listing = self.admin(now=at(26))
            detail = self.admin(SENSOR, now=at(26))
        for response in (listing, detail):
            self.assertEqual(200, response.status_code)
            html = response.body.decode()
            self.assertIn("센서 34대", html)
            self.assertIn("규칙 버전 불일치", html)
            self.assertIn("현장 BLE 판정 보류", html)
            self.assertIn("유효 측정 확인", html)
            self.assertIn(display_time(at(24)), html)
            self.assertNotIn("현장 BLE 체크포인트 생성 전", html)
            self.assertNotIn("현장 BLE · 온도 · 지속 측정 오류", html)
        self.assertIn("Direct 마지막 완료창 판정", detail.body.decode())
        self.assertIn("Mobile 마지막 완료창 판정", detail.body.decode())
        self.assertIn("현장 BLE 사유가 해제되었다는 뜻이 아닙니다.", detail.body.decode())
        self.assertEqual(before, self.ledger())

    def test_repeated_regular_cycles_continue_when_version_stays_incompatible(self):
        before = self.ledger()
        sleeps = []
        def after_cycle(delay):
            sleeps.append(delay)
            if len(sleeps) == 2:
                raise KeyboardInterrupt()
            self.clock += timedelta(minutes=5)
        _, reports, logs = self.cli(mobile=True, once=False, on_sleep=after_cycle)
        self.assertEqual(2, logs.count("[VERSION_MISMATCH]"))
        self.assertTrue(all(report["complete"] for report in reports))
        self.assertEqual(2, len(sleeps))
        for mode in ("direct", "mobile"):
            latest = self.rows(f"SELECT max(end_at) FROM {mode}_sync_jobs WHERE completed=1")[0][0]
            self.assertEqual(at(25), datetime.fromisoformat(latest))
        self.assertEqual(before, self.ledger())

    def test_no_false_negative_or_recovery_and_mission_completion_is_independent(self):
        completion = {"completedAt": at(14).isoformat(timespec="microseconds"),
                      "verifiedAt": at(14).isoformat(), "storedAt": at(14).isoformat(),
                      "submission": {"outcomeClaim": "NEGATIVE_COMPLETE",
                                     "qualifiedNegativeScanMs": 75000,
                                     "activeAnchorAt": at(12).isoformat(), "conditionMetOffsetMs": 75000}}
        self.modify("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                    ("negative", SENSOR, "user2", "COMPLETED",
                     json.dumps({"completion": completion}), at(12).isoformat(), None))
        # Simulate retention of already imported raw data; replaying the empty raw
        # table would incorrectly erase the earlier persistent BLE error.
        self.modify("DELETE FROM observations")
        before = self.ledger()
        with patch("sensor_read_model.observation_rows", side_effect=AssertionError("raw fallback")), \
                patch("sensor_read_model.negative_reason", side_effect=AssertionError("unsafe negative")):
            field = self.field()
        self.assertEqual("VERSION_MISMATCH", field.ble_checkpoint_error)
        self.assertIsNone(field.last_ble_observed_at)
        self.assertIsNone(field.ble_reason)
        self.assertIsNone(field.ble_quality)
        self.assertIsNone(field.ble_measurement)
        self.assertEqual(at(14), field.last_completed_at)
        self.assertEqual(7*60*1000, field.field_gap_ms)
        self.assertEqual(("PENDING", None), summarize_confirmed_reasons(
            DirectSnapshot(SENSOR), field, missing_inputs=()))
        self.assertEqual(before, self.ledger())
        # Restore the correct version *only in this fixture*. Retained evidence is
        # still usable and the earlier persistent error remains active.
        self.modify("UPDATE field_ble_meta SET version=?", (STORE_VERSION,))
        refresh_field_ble_checkpoints(self.path, as_of=at(21))
        self.assertIn(PERSISTENT, reasons(self.field().ble_quality))
        self.assertIsNone(self.field().ble_checkpoint_error)

    def test_missing_meta_is_not_a_fresh_bootstrap(self):
        self.modify("DELETE FROM field_ble_meta")
        before = self.ledger()
        with self.assertRaises(BleCheckpointIncompatible) as exc:
            refresh_field_ble_checkpoints(self.path, as_of=at(20))
        self.assertEqual("MISSING_META", exc.exception.code)
        self.assertEqual("MISSING_META", self.field().ble_checkpoint_error)
        self.assertEqual(200, self.admin().status_code)
        self.assertEqual(before, self.ledger())

    def test_unreadable_checkpoint_payload_does_not_break_admin(self):
        self.modify("UPDATE field_ble_meta SET version=?", (STORE_VERSION,))
        self.modify("UPDATE field_ble_checkpoints SET quality_json='{' WHERE sensor=?", (SENSOR,))
        before = self.ledger()
        self.assertEqual("INVALID_DATA", self.field().ble_checkpoint_error)
        response = self.admin(SENSOR)
        self.assertEqual(200, response.status_code)
        self.assertIn("체크포인트 데이터 해석 오류", response.body.decode())
        self.assertEqual(before, self.ledger())

    def test_checkpoint_local_sql_error_worker_continues_but_shared_db_error_is_not_hidden(self):
        self.modify("UPDATE field_ble_meta SET version=?", (STORE_VERSION,))
        # Only the BLE local schema is broken. Real SQLite raises SQLITE_ERROR.
        self.modify("ALTER TABLE field_ble_meta RENAME COLUMN version TO old_version")
        before = self.ledger()
        code, reports, logs = self.cli(mobile=True)
        self.assertEqual(0, code)
        self.assertTrue(reports and all(report["complete"] for report in reports))
        self.assertIn("[STORAGE_ERROR]", logs)
        self.assertEqual("STORAGE_ERROR", self.field().ble_checkpoint_error)
        self.assertEqual(200, self.admin().status_code)
        self.assertEqual(before, self.ledger())

        error = sqlite3.DatabaseError("shared database failure")
        error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        with patch("direct_sync_worker.refresh_field_ble_checkpoints", side_effect=error), \
                patch("direct_sync_worker.run_cycle") as collect:
            with self.assertRaises(sqlite3.DatabaseError):
                self.cli()
            collect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
