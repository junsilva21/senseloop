import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from direct_history_pipeline import collect_direct_window
from direct_status import DirectReason
from sensor_read_model import read_direct_snapshots, read_field_evidence, summarize_confirmed_reasons


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
SENSOR = "sensor 01"


class HistorySource:
    def __init__(self, response):
        self.response = response

    def fetch_page(self, **_):
        if isinstance(self.response, Exception):
            raise self.response
        return {"rows": self.response, "next_cursor": None}


class SensorReadModelTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def collect(self, end, source, *, now=None, start=None):
        return collect_direct_window(
            self.path, HistorySource(source), sensor=SENSOR,
            start=start if start is not None else end - timedelta(hours=1),
            end=end, clock=lambda: now or end,
        )

    def snapshot(self, now):
        return read_direct_snapshots(self.db, as_of=now, sensors=(SENSOR,))[SENSOR]

    def test_distinguishes_empty_success_outage_and_recovery(self):
        self.assertEqual("HISTORY_NOT_CHECKED", self.snapshot(NOW).unavailable_reason)
        measured = NOW - timedelta(minutes=6)
        self.collect(NOW, [{"sensor": SENSOR, "mode": "direct", "timestamp": measured.timestamp(),
                            "temp": 17, "co2": 500}])
        later = NOW + timedelta(minutes=5)
        self.collect(later, TimeoutError())
        failed = self.snapshot(later)
        self.assertFalse(failed.latest_available)
        self.assertEqual(DirectReason.DELAYED, failed.reason)
        self.assertEqual("HISTORY_CONNECTION_FAILED", failed.unavailable_reason)
        self.assertEqual(NOW, failed.checked_at)
        self.assertEqual(later, failed.failed_at)

        self.collect(later, [], now=later + timedelta(seconds=2))
        empty = self.snapshot(later + timedelta(seconds=2))
        self.assertTrue(empty.latest_available)
        self.assertFalse(empty.window_has_measurement)
        self.assertEqual(measured, empty.last_direct_at)
        self.assertEqual(DirectReason.DELAYED, empty.reason)
        self.assertIsNone(empty.failed_at)

    def test_delayed_backfill_does_not_replace_current_snapshot(self):
        self.collect(NOW, [])
        self.collect(NOW - timedelta(days=1), TimeoutError(), now=NOW + timedelta(seconds=1))
        self.assertTrue(self.snapshot(NOW + timedelta(seconds=1)).latest_available)

    def test_older_database_shows_restored_stale_reason_without_a_new_measurement(self):
        measured = NOW - timedelta(seconds=1)
        self.collect(NOW, [{"sensor": SENSOR, "mode": "direct", "timestamp": measured.timestamp(),
                            "temp": 17, "co2": 500}])
        later = NOW + timedelta(hours=1)
        self.collect(later, [], start=NOW)
        # An earlier version persisted a NULL reason for this empty completed window.
        with self.db:
            self.db.execute(
                "UPDATE direct_history_windows SET reason=NULL WHERE end_at=?",
                (later.isoformat(),),
            )
        snapshot = self.snapshot(later)
        self.assertTrue(snapshot.latest_available)
        self.assertFalse(snapshot.window_has_measurement)
        self.assertEqual(measured, snapshot.last_direct_at)
        self.assertEqual(DirectReason.STALE, snapshot.reason)
        self.assertEqual("HIGH", snapshot.need_level)

    def test_sync_delay_does_not_turn_empty_history_into_a_fault(self):
        self.collect(NOW, [])
        snapshot = read_direct_snapshots(
            self.db, as_of=NOW + timedelta(minutes=11),
            sensors=(SENSOR,), max_sync_lag=timedelta(minutes=10),
        )[SENSOR]
        self.assertFalse(snapshot.latest_available)
        self.assertEqual("HISTORY_SYNC_DELAYED", snapshot.unavailable_reason)
        self.assertIsNone(snapshot.reason)
        self.assertIsNone(snapshot.need_level)

    def test_positive_observation_and_finalized_field_gap_are_independent(self):
        self.db.executescript("""
            CREATE TABLE attempts(session_id, sensor_id, user_id, status, snapshot);
            CREATE TABLE observations(session_id, payload, qualification, reason);
        """)
        actual = NOW - timedelta(minutes=2)
        pending = (actual + timedelta(seconds=1)).isoformat(timespec="microseconds")
        self.db.executemany(
            "INSERT INTO attempts VALUES (?, ?, ?, ?, ?)",
            [
                ("a", SENSOR, "a", "ACTIVE", "{}"),
                ("b", SENSOR, "b", "COMPLETION_PENDING", json.dumps({"completion": {"completedAt": pending}})),
            ],
        )
        event = {"sensorId": SENSOR, "observedAt": actual.isoformat(), "phase": "ACTIVE", "targetObserved": True}
        self.db.executemany(
            "INSERT INTO observations VALUES (?, ?, ?, ?)",
            [("a", json.dumps(event), "ACTIVE_QUALIFIED", None),
             ("b", json.dumps({**event, "observedAt": pending}), "PRE_ACTIVE_GHOST_EXCLUSION", None)],
        )
        state = read_field_evidence(self.db, as_of=NOW, sensors=(SENSOR,))[SENSOR]
        self.assertEqual(actual, state.last_ble_observed_at)
        self.assertTrue(state.no_completion_history)
        self.assertIsNone(state.field_gap_ms)

        self.db.execute("UPDATE attempts SET status='COMPLETED' WHERE session_id='b'")
        state = read_field_evidence(self.db, as_of=NOW, sensors=(SENSOR,))[SENSOR]
        self.assertEqual(actual, state.last_ble_observed_at)
        self.assertEqual(119_000, state.field_gap_ms)
        self.assertFalse(state.no_completion_history)

    def test_ble_promotion_persists_and_only_new_qualified_observation_recovers(self):
        self.db.executescript("""
            CREATE TABLE attempts(session_id, sensor_id, user_id, status, snapshot);
            CREATE TABLE observations(session_id, payload, qualification, reason);
        """)
        offsets = [timedelta(hours=33), timedelta(hours=27), timedelta(hours=26)]
        rows = []
        for index, delta in enumerate(offsets):
            point = NOW - delta
            stamp = point.isoformat(timespec="microseconds")
            submission = {"activeAnchorAt": (point - timedelta(seconds=100)).isoformat(),
                          "conditionMetOffsetMs": 100_000, "outcomeClaim": "NEGATIVE_COMPLETE",
                          "qualifiedNegativeScanMs": 75_000 if index < 2 else 70_000}
            completion = {"completedAt": stamp, "storedAt": stamp, "verifiedAt": stamp, "submission": submission}
            rows.append((str(index), SENSOR, "same-user", "COMPLETED", json.dumps({"completion": completion})))
        self.db.executemany("INSERT INTO attempts VALUES (?, ?, ?, ?, ?)", rows)
        event = {"sensorId": SENSOR, "observedAt": (NOW - timedelta(hours=26, minutes=30)).isoformat(),
                 "phase": "ACTIVE", "targetObserved": True}
        self.db.execute("INSERT INTO observations VALUES ('1', ?, 'PRE_ACTIVE_GHOST_EXCLUSION', NULL)", (json.dumps(event),))
        state = read_field_evidence(self.db, as_of=NOW, sensors=(SENSOR,))[SENSOR]
        self.assertEqual("BLE_NO_OBSERVATION_REPEATED", state.ble_reason)
        self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"),
                         summarize_confirmed_reasons(self.snapshot(NOW), state, missing_inputs=("quality",)))
        self.db.execute("UPDATE observations SET qualification='ACTIVE_QUALIFIED'")
        state = read_field_evidence(self.db, as_of=NOW, sensors=(SENSOR,))[SENSOR]
        self.assertIsNone(state.ble_reason)
        self.assertEqual(("PENDING", None),
                         summarize_confirmed_reasons(self.snapshot(NOW), state, missing_inputs=("quality",)))
