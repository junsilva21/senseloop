"""Game Backend and Admin consume one read-only analysis classification."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from admin_read_model import analysis_views
from admin_sensor_view import LEVEL_NAMES, STATE_NAMES, create_admin_router
from analysis_snapshot import read_analysis_snapshot
from direct_history_pipeline import collect_direct_window
from field_ble_quality_store import refresh_field_ble_checkpoints
from research_map import MapClient, read_map_snapshot, sync_map
import test_admin_sensor_filters as filter_tests
from test_ble_measurement_time import binding, event
from test_research_map import row as map_row
from test_sensor_read_model import HistorySource

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def sid(n):
    return f"sensor {n:02d}"


class AnalysisSnapshotTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sensors.sqlite3"
        self.env = patch.dict("os.environ", {"SENSELOOP_DIRECT_MAX_LAG_SECONDS": "600"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.collect(1, [90])
        self.collect(2, [11], end=NOW - timedelta(minutes=5))
        self.collect(2, TimeoutError())
        self.collect(3, [3, 2, 1], temp=-5000)
        self.collect(4, [])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY, sensor_id, user_id, status, snapshot,
                                      started_at, reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
            for number, elapsed, status in ((5, timedelta(0), "COMPLETED"),
                                             (6, timedelta(hours=48), "COMPLETED"),
                                             (7, timedelta(hours=1), "COMPLETION_PENDING")):
                stamp = (NOW - elapsed).isoformat(timespec="microseconds")
                completion = {"completedAt": stamp, "reward": {"monster": {"grade": "Legend"}}}
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                           (f"private-session-{number}", sid(number), "private-user", status,
                            json.dumps({"completion": completion}), stamp, None))
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("private-ble-session", sid(1), "private-user", "ACTIVE",
                        json.dumps({"sensorBinding": binding()}), NOW.isoformat(), None))
            payload = event("private-event", NOW, NOW - timedelta(hours=1))
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("private-ble-session", "private-event", json.dumps(payload), "ACTIVE_QUALIFIED", None))
        refresh_field_ble_checkpoints(self.path, as_of=NOW)

    def collect(self, number, ages, *, end=NOW, temp=21):
        rows = ages if isinstance(ages, Exception) else [
            {"sensor": sid(number), "mode": "direct",
             "timestamp": (NOW - timedelta(minutes=age)).timestamp(),
             "temp": temp, "co2": 500} for age in ages
        ]
        collect_direct_window(self.path, HistorySource(rows), sensor=sid(number),
                              start=end-timedelta(hours=2), end=end, clock=lambda: end)

    def snapshot(self, **kwargs):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            result = read_analysis_snapshot(db, clock=lambda: NOW, **kwargs)
            self.assertFalse(db.in_transaction)
        self.assertEqual(before, self.path.read_bytes())
        return result

    def test_empty_database_never_fabricates_low_or_eligibility(self):
        with closing(sqlite3.connect(":memory:")) as db:
            result = read_analysis_snapshot(db, clock=lambda: NOW)
            self.assertEqual(34, len(result["sensors"]))
            self.assertEqual([], db.execute("SELECT name FROM sqlite_master").fetchall())
        for row in result["sensors"].values():
            self.assertEqual("PENDING", row["state"])
            self.assertIsNone(row["recheck_need"])
            self.assertEqual("INSUFFICIENT_DATA", row["need_unavailable_reason"])
            self.assertIsNone(row["field"]["field_gap_ms"])
            self.assertTrue(row["field"]["no_completion_history"])
            self.assertEqual("NOT_INTEGRATED", row["operation"]["status"])
            self.assertIsNone(row["operation"]["gate"])
            self.assertIsNone(row["operation"]["accessible"])
            self.assertIsNone(row["operation"]["safety_restriction"])

    def test_read_only_snapshot_matches_admin_for_all_34_sensors(self):
        data = self.snapshot()
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            html = endpoint(_=None).body.decode()
        rows = filter_tests.AdminSensorFiltersTest.rows(html)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            game_views = analysis_views(db, NOW, tuple(data["sensors"]))
        self.assertEqual(list(data["sensors"]), list(rows))
        for sensor, record in data["sensors"].items():
            self.assertEqual((record["state"], record["recheck_need"]),
                             (game_views[sensor].state, game_views[sensor].need))
            self.assertIn(f'<span class="state {record["state"].lower()}">{STATE_NAMES[record["state"]]}', rows[sensor])
            self.assertIn(f'<td>{LEVEL_NAMES[record["recheck_need"]]}</td>', rows[sensor])
        self.assertEqual("2026-12-10T12:00:00.000000+00:00", data["evaluated_at"])
        self.assertEqual(600, data["direct_max_sync_lag_seconds"])

    def test_preserve_confirmed_reasons_when_latest_check_fails(self):
        records = self.snapshot()["sensors"]
        fail = records[sid(2)]
        self.assertEqual(("CAUTION", "MEDIUM"), (fail["state"], fail["recheck_need"]))
        self.assertFalse(fail["direct"]["latest_available"])
        self.assertEqual("HISTORY_CONNECTION_FAILED", fail["direct"]["unavailable_reason"])
        self.assertEqual("direct:DIRECT_DELAYED", fail["active_reasons"][0]["reason_key"])
        self.assertTrue(fail["insufficient_data"])
        self.assertIsNone(fail["need_unavailable_reason"])
        self.assertIsNotNone(fail["direct"]["last_measured_at"])
        self.assertEqual("CAUTION", records[sid(1)]["state"])
        self.assertEqual("HIGH", records[sid(1)]["recheck_need"])
        self.assertEqual({"DIRECT_STALE", "BLE_DATA_STALE"},
                         {reason["code"] for reason in records[sid(1)]["active_reasons"]})
        empty = records[sid(4)]
        self.assertTrue(empty["direct"]["latest_available"])
        self.assertFalse(empty["direct"]["window_has_measurement"])
        self.assertIsNone(empty["recheck_need"])

    def test_scoped_quality_evidence_and_rule_version_are_exported(self):
        row = self.snapshot()["sensors"][sid(3)]
        self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"), (row["state"], row["recheck_need"]))
        matches = [reason for reason in row["active_reasons"] if reason["code"]=="PERSISTENT_MEASUREMENT_ERROR"]
        self.assertEqual(1, len(matches))
        reason = matches[0]
        self.assertEqual("direct:TEMP:PERSISTENT_MEASUREMENT_ERROR", reason["reason_key"])
        self.assertIsNotNone(reason["activated_at"])
        self.assertIsNotNone(reason["confirmed_at"])
        self.assertEqual(row["quality_sources"]["direct"]["rule_version"], reason["rule_version"])
        self.assertTrue(reason["evidence"])

    def test_completion_gap_zero_and_missing_remain_independent_of_state(self):
        records = self.snapshot()["sensors"]
        self.assertEqual(0, records[sid(5)]["field"]["field_gap_ms"])
        self.assertFalse(records[sid(5)]["field"]["no_completion_history"])
        self.assertEqual(48*3600*1000, records[sid(6)]["field"]["field_gap_ms"])
        self.assertIsNone(records[sid(7)]["field"]["field_gap_ms"])
        self.assertTrue(records[sid(7)]["field"]["no_completion_history"])
        for n in (5, 6, 7):
            self.assertIsNone(records[sid(n)]["recheck_need"])
            self.assertEqual("PENDING", records[sid(n)]["state"])
        self.assertIsNone(records[sid(1)]["field"]["last_completed_at"])
        self.assertIsNotNone(records[sid(1)]["field"]["last_qualified_ble_observed_at"])

    def test_ble_checkpoint_error_does_not_discard_direct_or_completed_mission(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE field_ble_meta SET version='unsupported'")
        records = self.snapshot()["sensors"]
        row = records[sid(1)]
        self.assertEqual("VERSION_MISMATCH", row["field"]["ble_checkpoint_error"])
        self.assertEqual("HIGH", row["recheck_need"])
        self.assertEqual(["DIRECT_STALE"], [reason["code"] for reason in row["active_reasons"]])
        self.assertIsNone(row["quality_sources"]["ble"])
        self.assertEqual(0, records[sid(5)]["field"]["field_gap_ms"])

    def test_snapshot_excludes_private_session_data_and_game_decisions(self):
        exported = json.dumps(self.snapshot())
        for forbidden in ("private-session", "private-ble-session", "private-event", "private-user",
                          "Legend", "recommendationScore", "probability", "token", "reward", "bonus"):
            self.assertNotIn(forbidden, exported)

    def test_subset_aliases_and_no_transaction_side_effects(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row  # The game backend uses Row rather than tuples.
            db.execute("BEGIN")
            db.execute("CREATE TABLE pending_local_write(value TEXT)")
            result = read_analysis_snapshot(db, sensors=("opensrc1", "sensor 07", sid(2)), clock=lambda: NOW)
            self.assertTrue(db.in_transaction)
            self.assertEqual([sid(7), sid(2)], list(result["sensors"]))
            db.rollback()
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='pending_local_write'").fetchone())
        with self.assertRaises(ValueError):
            self.snapshot(sensors=("sensor 99",))

    def test_map_candidates_do_not_change_analysis_or_grant_access(self):
        before = self.snapshot()
        client = Mock(spec=MapClient)
        client.fetch.return_value = [map_row(sid(8), fresh=True)]
        sync_map(self.path, client, clock=lambda: NOW)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            snapshot = read_analysis_snapshot(db, clock=lambda: NOW)
            mapping = read_map_snapshot(db)
            self.assertTrue(db.in_transaction)
            self.assertEqual(before, snapshot)
            self.assertIsNotNone(mapping["sensors"][sid(8)]["direct"]["latitude"])
            self.assertIsNone(snapshot["sensors"][sid(8)]["operation"]["accessible"])

    def test_configuration_applies_same_lag_and_rejects_invalid_setting(self):
        with patch.dict("os.environ", {"SENSELOOP_DIRECT_MAX_LAG_SECONDS":"invalid"}):
            with self.assertRaises(ValueError):
                self.snapshot()
        snapshot = self.snapshot(max_sync_lag=timedelta(seconds=1))
        self.assertEqual("HISTORY_CONNECTION_FAILED", snapshot["sensors"][sid(2)]["direct"]["unavailable_reason"])
        with self.assertRaises(ValueError):
            self.snapshot(max_sync_lag=timedelta(0))


if __name__ == "__main__":
    unittest.main()
