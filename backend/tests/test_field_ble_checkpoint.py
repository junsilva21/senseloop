"""Durable BLE quality materialization, safe refresh, and read-only admin."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException
from admin_sensor_view import create_admin_router
from field_ble_quality_store import (
    BleCheckpointIncompatible, read_field_ble_checkpoint, refresh_field_ble_checkpoints,
)
from known_sensor_issues import register_known_issue, resolve_known_issue
from sensor_read_model import read_field_evidence
from test_field_ble_quality import (
    NOW, SENSOR, TEMP, CO2, PERSISTENT, at, binding, event, reasons,
)


class FieldBleCheckpointTest(unittest.TestCase):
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
            for i, sensor in enumerate((SENSOR, "sensor 02"), 1):
                db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                           (f"s{i}", sensor, f"user{i}", "ACTIVE",
                            json.dumps({"sensorBinding": binding(sensor)}), NOW.isoformat(), None))

    def store(self, payload, *, session="s1", qualification="ACTIVE_QUALIFIED", reason=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                       (session, payload["eventId"], json.dumps(payload), qualification, reason))

    def refresh(self, minute=100):
        return refresh_field_ble_checkpoints(self.path, as_of=at(minute))

    def field(self, minute=100, sensor=SENSOR):
        with closing(sqlite3.connect(self.path)) as db:
            return read_field_evidence(db, as_of=at(minute), sensors=(sensor,))[sensor]

    def rows(self, sql, params=()):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql, params).fetchall()

    def modify(self, sql, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql, params)

    def seed_error(self):
        for minute in (0, 1, 2):
            self.store(event(f"err-{minute}", minute, temp=-5000, gas=0))

    def html(self, minute=100, sensor=None):
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = at(minute)
            return endpoint(sensor=sensor, need="ALL", _=None).body.decode()

    def test_bootstrap_matches_raw_replay_and_keeps_full_history(self):
        self.seed_error()
        for minute in range(3, 45):
            self.store(event(f"e-{minute}", minute, temp=-5000 if minute % 2 else 2000))
        raw = self.field()
        result = self.refresh()
        self.assertEqual((45, 34), (result.imported_observations, result.rebuilt_sensors))
        stored = self.field()
        self.assertEqual(raw.last_ble_observed_at, stored.last_ble_observed_at)
        self.assertEqual(raw.ble_measurement, stored.ble_measurement)
        self.assertEqual(raw.ble_quality.report.snapshots, stored.ble_quality.report.snapshots)
        self.assertEqual(raw.ble_quality.report.transitions[-20:], stored.ble_quality.report.transitions)
        self.assertGreater(len(raw.ble_quality.report.transitions), 20)
        self.assertEqual(len(raw.ble_quality.report.transitions), len(self.rows(
            "SELECT ordinal FROM field_ble_transitions WHERE sensor=?", (SENSOR,))))
        for key, value in stored.ble_quality.references.items():
            self.assertEqual(raw.ble_quality.references[key], value)

    def test_registered_zero_excludes_ble_temperature_in_replay_and_checkpoint(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            register_known_issue(db, issue_id="zero-temp", sensor_id=SENSOR, mode="ble", metric="TEMP",
                                 issue_code="KNOWN_ZERO", evidence="Fixture", actor="admin", at=at(1),
                                 rule_version="fixture-rule")
            resolve_known_issue(db, issue_id="zero-temp", evidence="Fixture repair", actor="admin",
                                at=at(2), rule_version="fixture-rule")
        for minute in (0, 1, 2):
            self.store(event(f"zero-{minute}", minute, temp=0))
        raw = self.field(1)
        temp = raw.ble_quality.report.snapshots[TEMP]
        self.assertIn("KNOWN_ZERO", temp.latest[-1].errors)
        self.assertTrue(raw.ble_quality.report.snapshots[CO2].latest[-1].valid)
        self.assertEqual(at(1), raw.last_ble_observed_at)
        self.assertIsNone(raw.ble_reason)
        self.refresh(1)
        self.assertEqual(raw.ble_quality.report.snapshots, self.field(1).ble_quality.report.snapshots)
        self.refresh(2)
        rows = self.rows("""SELECT event_id,json_extract(assessment_json,'$.temperature.error')
                           FROM field_ble_inputs ORDER BY event_id""")
        self.assertEqual([("zero-0",None),("zero-1","KNOWN_ZERO"),("zero-2",None)],rows)

    def test_clean_cycle_does_not_replay_or_duplicate_history(self):
        self.seed_error()
        self.refresh()
        expected = self.rows("SELECT * FROM field_ble_transitions")
        with patch("field_ble_quality_store._rebuild", side_effect=AssertionError("unexpected replay")), \
                patch("field_ble_quality_store.assess_ble_quality", side_effect=AssertionError("unexpected decode")):
            result = self.refresh(101)
        self.assertEqual((0, 0), (result.imported_observations, result.rebuilt_sensors))
        self.assertEqual(expected, self.rows("SELECT * FROM field_ble_transitions"))
        self.assertEqual(at(101), self.field(101).ble_checkpoint_at)
        self.assertIn(PERSISTENT, reasons(self.field(101).ble_quality))

    def test_retention_of_imported_raw_does_not_erase_state_or_history(self):
        self.seed_error()
        self.refresh(10)
        expected = self.field(10)
        self.modify("DELETE FROM observations")  # Fixture only, no production cleanup.
        self.refresh(11)
        after = self.field(11)
        self.assertEqual(expected.ble_quality, after.ble_quality)
        self.assertEqual(expected.ble_measurement, after.ble_measurement)
        for minute in (12, 13, 14):
            self.store(event(f"normal-{minute}", minute, gas=0))
        result = self.refresh(15)
        self.assertEqual((3, 1), (result.imported_observations, result.rebuilt_sensors))
        after = self.field(15)
        self.assertEqual({}, reasons(after.ble_quality))
        self.assertIn(PERSISTENT, reasons(after.ble_quality, CO2))
        self.assertTrue(any(t.code == PERSISTENT and t.action == "CLEARED"
                            for t in after.ble_quality.report.transitions))
        self.assertIn(("s1", "err-0"), after.ble_quality.references.values())
        self.assertEqual(6, self.rows("SELECT count(*) FROM field_ble_inputs")[0][0])

    def test_late_conflicting_normal_restores_unresolved_error_after_raw_retention(self):
        self.seed_error()
        for minute in (3, 4, 5):
            self.store(event(f"normal-{minute}", minute))
        self.refresh(10)
        self.assertEqual({}, reasons(self.field(10).ble_quality))
        self.modify("DELETE FROM observations")
        self.store(event("late-conflict", 5, observed=11, temp=2100))
        self.refresh(12)
        self.assertIn(PERSISTENT, reasons(self.field(12).ble_quality))
        self.assertTrue(self.field(12).ble_quality.report.snapshots[TEMP].latest[-1].ambiguous)
        for minute in (13, 14, 15):
            self.store(event(f"new-{minute}", minute))
        self.refresh(16)
        self.assertEqual({}, reasons(self.field(16).ble_quality))

    def test_older_late_observation_does_not_reverse_recovery(self):
        self.seed_error()
        for minute in (3, 4, 5):
            self.store(event(f"normal-{minute}", minute))
        self.refresh(10)
        self.store(event("late-old", 1, observed=11, temp=-5100))
        self.refresh(12)
        self.assertEqual({}, reasons(self.field(12).ble_quality))

    def test_duplicate_and_only_dirty_sensor_rebuilt(self):
        self.store(event("bad", 0, temp=-5000))
        self.refresh(1)
        self.store(event("same-reading", 0, observed=2, temp=-5000))
        with patch("field_ble_quality_store._encode_sensor", wraps=__import__(
                "field_ble_quality_store")._encode_sensor) as encode:
            result = self.refresh(3)
        self.assertEqual((1, 1), (result.imported_observations, result.rebuilt_sensors))
        self.assertEqual(SENSOR, encode.call_args.args[0])
        field = self.field(3)
        self.assertEqual(1, len(field.ble_quality.report.snapshots[TEMP].latest))
        self.assertEqual(at(2), field.last_ble_observed_at)
        self.assertEqual(at(0), field.ble_quality.report.evaluated_at)
        self.assertIsNone(self.field(3, "sensor 02").ble_quality)

    def test_eligible_gate_future_deferral_and_unparsed_presence(self):
        self.store(event("unparsed", 0, packetParsed=False))
        self.store(event("future", 5, temp=-5000))
        self.store(event("session-only", 1, temp=-5000), qualification="SESSION_ONLY")
        self.store(event("not-target", 1, targetObserved=False))
        self.store(event("rejected", 1), reason="REJECTED")
        self.store(event("wrong", 1, sensorId="sensor 02"))
        first = self.refresh(2)
        self.assertEqual(1, first.imported_observations)
        field = self.field(2)
        self.assertIsNone(field.ble_quality)
        self.assertEqual(NOW, field.last_ble_observed_at)
        second = self.refresh(6)
        self.assertEqual(1, second.imported_observations)
        self.assertEqual(at(5), self.field(6).last_ble_observed_at)

    def test_read_only_admin_never_replays_after_bootstrap(self):
        self.seed_error()
        self.refresh(10)
        before = self.path.read_bytes()
        with patch("sensor_read_model.observation_rows", side_effect=AssertionError("raw scan")), \
                patch("sensor_read_model.replay_ble_quality", side_effect=AssertionError("raw replay")):
            page = self.html(11)
            detail = self.html(11, SENSOR)
        self.assertIn("센서 34대", page)
        self.assertIn("현장 BLE 체크포인트", page)
        self.assertIn("현장 BLE · 온도 · 지속 측정 오류", page)
        self.assertIn("s1/err-2", detail)
        self.assertIn("이후 관측은 다음 갱신 때 반영", detail)
        self.assertEqual(before, self.path.read_bytes())

    def test_new_data_waits_for_next_refresh_without_changing_published_state(self):
        self.seed_error()
        self.refresh(10)
        for minute in (11, 12, 13):
            self.store(event(f"normal-{minute}", minute))
        self.assertIn(PERSISTENT, reasons(self.field(14).ble_quality))
        self.refresh(14)
        self.assertEqual({}, reasons(self.field(14).ble_quality))

    def test_publish_failure_rolls_back_inputs_snapshot_and_transitions(self):
        self.seed_error()
        self.refresh(10)
        before = self.field(10)
        full_events = self.rows("SELECT * FROM field_ble_transitions")
        for minute in (11, 12, 13):
            self.store(event(f"normal-{minute}", minute))
        self.modify("""CREATE TRIGGER fail_ble BEFORE INSERT ON field_ble_transitions
                    BEGIN SELECT RAISE(ABORT,'checkpoint rollback'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.refresh(14)
        self.assertEqual(before.ble_quality, self.field(14).ble_quality)
        self.assertEqual(at(10), self.field(14).ble_checkpoint_at)
        self.assertEqual(full_events, self.rows("SELECT * FROM field_ble_transitions"))
        self.assertEqual(3, self.rows("SELECT count(*) FROM field_ble_inputs")[0][0])
        self.modify("DROP TRIGGER fail_ble")
        result = self.refresh(15)
        self.assertEqual(3, result.imported_observations)
        self.assertEqual({}, reasons(self.field(15).ble_quality))

    def test_concurrent_refresh_cannot_publish_older_snapshot_over_newer(self):
        import field_ble_quality_store as store_module
        self.seed_error()
        original = store_module._encode_sensor
        nested = []
        running = False
        def interleave(sensor, stored):
            nonlocal running
            if not running:
                running = True
                nested.append(self.refresh(11))
            return original(sensor, stored)
        with patch("field_ble_quality_store._encode_sensor", side_effect=interleave):
            old = self.refresh(10)
        self.assertTrue(old.concurrent_refresh)
        self.assertEqual(3, nested[0].imported_observations)
        self.assertEqual(at(11), self.field(11).ble_checkpoint_at)
        self.assertEqual(3, self.rows("SELECT count(*) FROM field_ble_inputs")[0][0])

    def test_api_write_and_admin_read_during_replay_use_consistent_snapshots(self):
        import field_ble_quality_store as store_module
        self.seed_error()
        self.refresh(10)
        self.store(event("normal-11", 11))
        original = store_module._encode_sensor
        def interleave(sensor, stored):
            # The read snapshot and CPU replay occur without a write lock.
            # Another API connection can commit an observation now, and an
            # admin request still sees the previous complete materialization.
            self.store(event("normal-12", 12))
            self.assertIn(PERSISTENT, reasons(self.field(13).ble_quality))
            return original(sensor, stored)
        with patch("field_ble_quality_store._encode_sensor", side_effect=interleave):
            result = self.refresh(13)
        self.assertEqual(1, result.imported_observations)
        self.assertEqual(at(11), self.field(13).last_ble_observed_at)
        self.assertEqual(1, self.refresh(14).imported_observations)
        self.assertEqual(at(12), self.field(14).last_ble_observed_at)
        self.assertIn(PERSISTENT, reasons(self.field(14).ble_quality))

    def test_partial_checkpoint_is_not_reported_as_missing_or_normal(self):
        self.seed_error()
        self.refresh(10)
        self.modify("DELETE FROM field_ble_checkpoints WHERE sensor=?", (SENSOR,))
        with patch("sensor_read_model.observation_rows", side_effect=AssertionError("unsafe raw fallback")):
            page = self.html(11, SENSOR)
        self.assertIn("체크포인트 저장 불완전", page)
        self.assertIn("class=\"state pending\"", page)
        self.assertNotIn("현장 BLE 체크포인트 생성 전", page)
        self.assertEqual("INCOMPLETE", self.field(11).ble_checkpoint_error)
        with self.assertRaises(BleCheckpointIncompatible):
            self.refresh(11)

    def test_worker_refreshes_automatically_without_changing_report_format(self):
        from direct_sync_worker import main
        self.seed_error()
        with patch.dict("os.environ", {"RESEARCH_BASE_URL": "https://research.example",
                                      "RESEARCH_API_KEY": "test-key"}), \
                patch("sys.argv", ["direct_sync_worker", "--db", str(self.path),
                                   "--require-existing-db", "--once"]), \
                patch("direct_sync_worker.run_cycle", return_value=[]), \
                patch("direct_sync_worker.refresh_field_ble_checkpoints",
                      side_effect=lambda path: refresh_field_ble_checkpoints(path, as_of=at(10))), \
                redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(0, main())
        self.assertEqual("", stdout.getvalue())
        self.assertIn("imported=3 rebuilt=34", stderr.getvalue())
        self.assertIn(PERSISTENT, reasons(self.field(11).ble_quality))

    def test_negative_analysis_uses_same_checkpoint_cutoff_completion_remains_current(self):
        self.refresh(10)
        # Valid negative completion after current BLE snapshot.
        submission = {"outcomeClaim": "NEGATIVE_COMPLETE", "qualifiedNegativeScanMs": 75000,
                      "activeAnchorAt": at(11).isoformat(), "conditionMetOffsetMs": 75000}
        snapshot = {"completion": {"completedAt": at(13).isoformat(timespec="microseconds"),
                                   "verifiedAt": at(13).isoformat(), "storedAt": at(13).isoformat(),
                                   "submission": submission}}
        self.modify("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                    ("negative", SENSOR, "another", "COMPLETED", json.dumps(snapshot),
                     at(11).isoformat(), None))
        field = self.field(14)
        self.assertEqual(at(13), field.last_completed_at)
        self.assertIsNone(field.ble_reason)
        self.refresh(14)
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE", self.field(14).ble_reason)

    def test_incompatible_checkpoint_fails_without_erasing_existing_inputs(self):
        self.seed_error()
        self.refresh(10)
        self.modify("UPDATE field_ble_meta SET version='future-unsupported'")
        with self.assertRaises(BleCheckpointIncompatible):
            self.refresh(11)
        with patch("sensor_read_model.observation_rows", side_effect=AssertionError("unsafe raw fallback")):
            page = self.html(11)
        self.assertIn("규칙 버전 불일치", page)
        self.assertIn("현장 BLE 판정 보류", page)
        self.assertEqual("VERSION_MISMATCH", self.field(11).ble_checkpoint_error)
        self.assertEqual(3, self.rows("SELECT count(*) FROM field_ble_inputs")[0][0])

    def test_historical_query_cannot_leak_newer_snapshot(self):
        self.seed_error()
        self.refresh(10)
        with closing(sqlite3.connect(self.path)) as db:
            with self.assertRaises(BleCheckpointIncompatible):
                read_field_ble_checkpoint(db, as_of=at(1))
