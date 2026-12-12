"""Stored field evidence, independent measurements, and admin integration."""
import base64
import json
import sqlite3
import struct
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from admin_sensor_view import create_admin_router
from sensor_analysis.ble_quality import assess_ble_quality, replay_ble_quality
from sensor_analysis.history import assess_history
from sensor_analysis.quality import QualityScope, evaluate_measurement_quality
from sensor_read_model import read_field_evidence

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"
TEMP = QualityScope(SENSOR, "ble", "TEMP")
CO2 = QualityScope(SENSOR, "ble", "CO2")
TIME = QualityScope(SENSOR, "ble", "TIMESTAMP")
SINGLE = "MEASUREMENT_ERROR"
PERSISTENT = "PERSISTENT_MEASUREMENT_ERROR"


def at(minute):
    return NOW + timedelta(minutes=minute)


def binding(sensor=SENSOR, name=None, kind="GENERAL"):
    return {"labId": sensor, "bleName": name or sensor, "packetType": kind}


def event(event_id, minute, *, observed=None, temp=2000, gas=500, humidity=4000, bound=None, **extra):
    bound = bound or binding()
    stamp = at(minute)
    epoch = int(stamp.timestamp())
    if bound["packetType"] == "GENERAL":
        raw = struct.pack("<Hhi", gas, temp, epoch)
    else:
        raw = struct.pack("<hHBHHI", temp, humidity, 1, 10, gas, epoch)
    field = b"\x16\x1a\x18" + raw
    return {
        "eventId": event_id, "sensorId": bound["labId"], "phase": "ACTIVE",
        "targetObserved": True, "packetParsed": True,
        "observedAt": at(observed if observed is not None else minute).isoformat(),
        "measuredAt": stamp.isoformat(),
        "advertisement": {"bleName": bound["bleName"], "rawEncoding": "BASE64",
                          "rawData": base64.b64encode(bytes([len(field)]) + field).decode()},
        **extra,
    }


def assessment(minute, **kwargs):
    bound = kwargs.get("bound") or binding()
    payload = event(str(minute), minute, **kwargs)
    return assess_ble_quality(payload, bound, "session")


def reasons(replay, scope=TEMP):
    if replay is None:
        return {}
    snapshot = replay.report.snapshots.get(scope)
    return {reason.code: reason for reason in snapshot.reasons} if snapshot else {}


class FieldBleQualityRuleTest(unittest.TestCase):
    def replay(self, rows, minute=100):
        return replay_ble_quality(rows, as_of=at(minute))

    def test_inclusive_limits_and_error_kinds_from_raw(self):
        for temp, gas, temp_error, gas_error in (
            (-4000, 400, None, None), (8500, 64999, None, None),
            (-4001, 399, "OUT_OF_RANGE", "OUT_OF_RANGE"),
            (8501, 65001, "OUT_OF_RANGE", "OUT_OF_RANGE"),
            (-5000, 0, "READ_FAILURE", "READ_FAILURE"),
            (0, 65000, None, "SATURATED"),
        ):
            with self.subTest(temp=temp, gas=gas):
                row = assessment(0, temp=temp, gas=gas, temperature=99, co2=60000)
                self.assertEqual(temp_error, row.temperature.error)
                self.assertEqual(gas_error, row.gas.error)
                self.assertEqual(temp / 100, float(row.temperature.value))
                self.assertEqual(gas, row.gas.value)
                self.assertEqual("CO2", row.gas_kind)

    def test_known_zero_is_limited_to_confirmed_opensrc_binding(self):
        for sensor, name in (("sensor 31", "opensrc3"), ("sensor 32", "opensrc4")):
            row = assessment(0, temp=0, bound=binding(sensor, name, "OPENSRC"))
            self.assertEqual("KNOWN_ZERO", row.temperature.error)
            self.assertIsNone(row.gas.error)
            self.assertEqual("ECO2", row.gas_kind)
        self.assertIsNone(assessment(0, temp=0, bound=binding("sensor 33", "opensrc5", "OPENSRC")).temperature.error)
        self.assertIsNone(assessment(0, temp=0, bound=binding("sensor 31")).temperature.error)

    def test_humidity_zero_is_field_specific_and_honors_registered_scope(self):
        bound = binding("sensor 31", "opensrc3", "OPENSRC")
        zero = assessment(0, humidity=0, bound=bound)
        self.assertEqual("KNOWN_ZERO", zero.humidity.error)
        self.assertEqual(20, zero.usable_value("TEMP"))
        self.assertEqual(500, zero.usable_value("ECO2"))
        self.assertIsNotNone(zero.measured_at)
        self.assertEqual("NOT_CHECKED", assessment(0, humidity=4000, bound=bound).humidity.error)
        self.assertIsNone(assessment(0).humidity)
        other = binding("sensor 33", "opensrc5", "OPENSRC")
        payload = event("zero", 0, humidity=0, bound=other)
        self.assertEqual("NOT_CHECKED", assess_ble_quality(payload, other, "session").humidity.error)
        interval = (at(0).isoformat(timespec="microseconds"), at(1).isoformat(timespec="microseconds"))
        rules = {("sensor 33", "ble", "HUMIDITY"): [interval]}
        self.assertEqual("KNOWN_ZERO", assess_ble_quality(payload, other, "session", zero_rules=rules).humidity.error)
        repaired = event("repaired", 1, humidity=0, bound=other)
        self.assertEqual("NOT_CHECKED", assess_ble_quality(repaired, other, "session", zero_rules=rules).humidity.error)

    def test_partial_field_error_preserves_other_field(self):
        replay = self.replay([assessment(0, temp=-5000)])
        self.assertEqual(("CAUTION", "MEDIUM"),
                         (reasons(replay)[SINGLE].state, reasons(replay)[SINGLE].need_level))
        self.assertEqual({}, reasons(replay, CO2))
        self.assertTrue(replay.report.snapshots[CO2].latest[-1].valid)

    def test_exact_ten_minute_boundary_and_no_aging_recovery(self):
        rows = [assessment(n, temp=-5000) for n in (0, 5, 10)]
        replay = self.replay(rows, 1000)
        reason = reasons(replay)[PERSISTENT]
        self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"), (reason.state, reason.need_level))
        self.assertEqual(at(10), reason.activated_at)
        outside = self.replay([assessment(n, temp=-5000) for n in (0, 5, 11)])
        self.assertNotIn(PERSISTENT, reasons(outside))

    def test_duplicate_advertisements_across_sessions_do_not_promote(self):
        rows = [assess_ble_quality(event(f"event-{n}", 0, observed=n, temp=-5000),
                                   binding(), f"s{n}") for n in (0, 1, 2)]
        replay = self.replay(rows)
        self.assertNotIn(PERSISTENT, reasons(replay))
        self.assertEqual(1, len(replay.report.snapshots[TEMP].latest))
        self.assertEqual(at(0), replay.report.evaluated_at)
        self.assertEqual({("s0", "event-0")}, set(replay.references.values()))

    def test_recovery_requires_three_distinct_normals_and_preserves_gas_error(self):
        rows = [assessment(n, temp=-5000, gas=0) for n in (0, 1, 2)]
        rows += [assessment(n, gas=0) for n in (3, 4, 5)]
        for step in (3, 4):
            replay = self.replay(rows, step)
            self.assertNotIn(SINGLE, reasons(replay))
            self.assertIn(PERSISTENT, reasons(replay))
        replay = self.replay(rows, 5)
        self.assertEqual({}, reasons(replay))
        self.assertIn(PERSISTENT, reasons(replay, CO2))
        self.assertEqual([SINGLE, PERSISTENT], [t.code for t in replay.report.transitions
                         if t.scope == TEMP and t.action == "CLEARED"])

    def test_repeated_normal_packet_cannot_supply_three_recovery_samples(self):
        rows = [assessment(n, temp=-5000) for n in (0, 1, 2)]
        rows += [assess_ble_quality(event(f"normal-{n}", 3, observed=n),
                                   binding(), f"session-{n}") for n in (3, 4, 5)]
        replay = self.replay(rows)
        self.assertNotIn(SINGLE, reasons(replay))
        self.assertIn(PERSISTENT, reasons(replay))
        self.assertEqual([at(1), at(2), at(3)],
                         [item.measured_at for item in replay.report.snapshots[TEMP].latest])

    def test_intervening_error_resets_recovery(self):
        rows = [assessment(n, temp=-5000) for n in (0, 1, 2, 5)]
        rows += [assessment(n) for n in (3, 4, 6, 7, 8)]
        self.assertIn(PERSISTENT, reasons(self.replay(rows, 7)))
        self.assertEqual({}, reasons(self.replay(rows, 8)))

    def test_late_old_measurements_do_not_reverse_recovery(self):
        rows = [assessment(n, temp=-5000) for n in (0, 1, 2)]
        rows += [assessment(n) for n in (3, 4, 5)]
        rows += [assessment(1, observed=20, temp=-5100)]
        self.assertEqual({}, reasons(self.replay(rows)))
        self.assertEqual(self.replay(rows).report, self.replay(reversed(rows)).report)

    def test_conflicting_same_time_values_do_not_prove_recovery(self):
        rows = [assessment(n, temp=-5000) for n in (0, 1, 2)]
        rows += [assessment(n) for n in (3, 4, 5)]
        rows.append(assessment(5, observed=6, temp=2100))
        replay = self.replay(rows)
        self.assertIn(PERSISTENT, reasons(replay))
        self.assertTrue(replay.report.snapshots[TEMP].latest[-1].ambiguous)
        rows += [assessment(n) for n in (7, 8, 9)]
        self.assertEqual({}, reasons(self.replay(rows)))

    def test_late_conflict_cannot_erase_previously_activated_persistent_error(self):
        rows = [assessment(n, temp=-5000) for n in (0, 1, 2)]
        rows += [assessment(1, observed=20)]
        replay = self.replay(rows)
        self.assertIn(PERSISTENT, reasons(replay))
        self.assertEqual(at(2), reasons(replay)[PERSISTENT].activated_at)
        self.assertEqual({}, reasons(self.replay(rows+[assessment(n) for n in (21, 22, 23)])))

    def test_parsed_timestamp_mismatch_does_not_supply_three_field_errors(self):
        rows = [assessment(n, temp=-5000, measuredAt=None) for n in (0, 1, 2)]
        replay = self.replay(rows)
        self.assertIn("TIMESTAMP_ERROR", reasons(replay, TIME))
        self.assertNotIn(TEMP, replay.report.snapshots)
        self.assertNotIn(CO2, replay.report.snapshots)
        self.assertEqual({}, reasons(self.replay(rows+[assessment(3)]), TIME))

    def test_malformed_unparsed_and_wrong_binding_cannot_supply_values(self):
        original = event("sample", 0)
        for payload in (
            {**original, "packetParsed": False},
            {**original, "phase": "GPS_PENDING"},
            {**original, "targetObserved": False},
            {**original, "advertisement": {**original["advertisement"], "rawData": "!!"}},
            {**original, "sensorId": "sensor 02"},
            {**original, "advertisement": {**original["advertisement"], "bleName": "other"}},
        ):
            self.assertIsNone(assess_ble_quality(payload, binding(), "session"))

    def test_different_paths_and_gas_kinds_cannot_clear_or_promote_each_other(self):
        rows = [assessment(n, temp=-5000, gas=0) for n in (0, 1, 2)]
        # The same quality engine separates even overlapping history inputs.
        rows += [assess_history({"sensor": SENSOR, "mode": mode, "timestamp": at(n).timestamp(),
                                 "temp": 20, "co2": 500}, at(n), gas_kind="CO2")
                 for mode in ("direct", "mobile") for n in (3, 4, 5)]
        report = evaluate_measurement_quality(rows, as_of=at(8))
        self.assertIn(PERSISTENT, {r.code for r in report.snapshots[TEMP].reasons})
        self.assertIn(PERSISTENT, {r.code for r in report.snapshots[CO2].reasons})
        mixed = [assessment(n, gas=0) for n in (0, 1, 2)]
        mixed += [assessment(n, bound=binding(kind="OPENSRC")) for n in (3, 4, 5)]
        replay = self.replay(mixed)
        self.assertIn(PERSISTENT, reasons(replay, CO2))
        self.assertEqual({}, reasons(replay, QualityScope(SENSOR, "ble", "ECO2")))


class FieldBleQualityDatabaseTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "field.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY, sensor_id, user_id, status, snapshot,
                                      started_at, reason);
                CREATE TABLE observations(session_id, event_id, payload, qualification, reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                       ("s1", SENSOR, "test-user", "ACTIVE", json.dumps({"sensorBinding": binding()}),
                        NOW.isoformat(), None))

    def store(self, payload, qualification="ACTIVE_QUALIFIED", reason=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                       ("s1", payload["eventId"], json.dumps(payload), qualification, reason))

    def read(self, minute=100):
        with closing(sqlite3.connect(self.path)) as db:
            return read_field_evidence(db, as_of=at(minute), sensors=(SENSOR,))[SENSOR]

    def html(self, minute=100, need="ALL"):
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = at(minute)
            return endpoint(sensor=SENSOR, need=need, _=None).body.decode()

    def test_only_persisted_qualified_active_target_samples_and_as_of(self):
        self.store(event("one", 0, temp=-5000))
        for n, (qualification, reason, extra) in enumerate((
            ("SESSION_ONLY", None, {}),
            ("PRE_ACTIVE_GHOST_EXCLUSION", None, {"phase": "GPS_PENDING"}),
            ("ACTIVE_QUALIFIED", "REJECTED", {}),
            ("ACTIVE_QUALIFIED", None, {"targetObserved": False}),
            ("ACTIVE_QUALIFIED", None, {"sensorId": "sensor 02"}),
        ), 1):
            self.store(event(str(n), n, temp=-5000, **extra), qualification, reason)
        self.store(event("future", 120, temp=-5000))
        field = self.read()
        self.assertEqual(1, len(field.ble_quality.report.snapshots[TEMP].latest))
        self.assertEqual(NOW, field.last_ble_observed_at)
        self.assertNotIn(PERSISTENT, reasons(field.ble_quality))
        self.assertTrue(field.no_completion_history)

    def test_admin_provenance_separate_paths_and_high_filter(self):
        for n in (0, 1, 2):
            self.store(event(f"raw-{n}", n, temp=-5000))
        field = self.read()
        self.assertIn(PERSISTENT, reasons(field.ble_quality))
        before = self.path.read_bytes()
        html = self.html(need="HIGH")
        self.assertIn("현장 BLE · 온도 · 지속 측정 오류", html)
        self.assertIn("현장 BLE 최근 독립 측정", html)
        self.assertIn("센서 1대", html)
        self.assertIn("s1/raw-2", html)
        self.assertIn("센서 읽기 실패", html)
        self.assertIn("Direct 품질 근거 부족", html)
        self.assertIn("Mobile 품질 근거 부족", html)
        self.assertIn("완료 이력 없음", html)
        self.assertNotIn("현장 BLE 품질 근거 부족", html)
        self.assertEqual(before, self.path.read_bytes())
        for n in (3, 4, 5):
            self.store(event(f"recovered-{n}", n))
        recovered = self.html()
        self.assertIn("확인된 활성 품질 사유 없음", recovered)
        self.assertIn("해제", recovered)
        self.assertIn("s1/recovered-5", recovered)
        self.assertIn("현장 BLE 최근 독립 측정", recovered)
        self.assertNotIn('class="state inspection_candidate"', recovered)

    def test_unparsed_advertising_retains_presence_but_no_quality(self):
        self.store(event("advertisement-only", 0, packetParsed=False))
        field = self.read()
        self.assertIsNone(field.ble_quality)
        self.assertEqual(NOW, field.last_ble_observed_at)
        self.assertIn("현장 BLE 품질 근거 부족", self.html())

    def test_stale_time_and_field_warning_are_separate(self):
        self.store(event("stale", -60, observed=0, temp=-5000))
        field = self.read()
        self.assertEqual("BLE_DATA_STALE", field.ble_data_reason)
        self.assertIn(SINGLE, reasons(field.ble_quality))
        self.assertIsNone(field.ble_reason)
        self.store(event("fresh-bad-temp", 1, temp=-5000))
        field = self.read()
        self.assertIsNone(field.ble_data_reason)
        self.assertIn(SINGLE, reasons(field.ble_quality))
