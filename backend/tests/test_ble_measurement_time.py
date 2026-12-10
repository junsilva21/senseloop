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
from direct_status import DirectReason
from sensor_analysis.ble_timestamp import measurement_time_evidence
from sensor_read_model import DirectSnapshot, read_field_evidence, summarize_confirmed_reasons

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"


def binding(ble_name=SENSOR, packet_type="GENERAL"):
    return {"labId": SENSOR, "bleName": ble_name, "packetType": packet_type}


def packet(epoch, *, packet_type="GENERAL", temperature=2000, gas=500):
    if packet_type == "GENERAL":
        data = struct.pack("<HhI", gas, temperature, epoch)
    else:
        data = struct.pack("<hHBHHI", temperature, 4000, 1, 10, gas, epoch)
    ad = b"\x16\x1a\x18" + data
    return base64.b64encode(bytes([len(ad)]) + ad).decode()


def event(event_id, observed, measured, *, packet_type="GENERAL", name=SENSOR,
          temperature=2000, gas=500, **extra):
    raw = packet(int(measured.timestamp()), packet_type=packet_type,
                 temperature=temperature, gas=gas)
    return {
        "eventId": event_id, "sensorId": SENSOR, "phase": "ACTIVE",
        "targetObserved": True, "packetParsed": True,
        "observedAt": observed.isoformat(), "measuredAt": measured.isoformat(),
        "advertisement": {"bleName": name, "rawEncoding": "BASE64", "rawData": raw},
        **extra,
    }


class BleMeasurementTimeTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "field.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE attempts(session_id PRIMARY KEY, sensor_id, user_id, status, snapshot,
                                  started_at, reason);
            CREATE TABLE observations(session_id, event_id, payload, qualification, reason,
                                      PRIMARY KEY(session_id,event_id));
        """)
        self.session("s1", binding())

    def session(self, session_id, sensor_binding, sensor=SENSOR, state="ACTIVE", completion=None):
        snapshot = {"sensorBinding": sensor_binding}
        if completion is not None:
            snapshot["completion"] = completion
        with self.db:
            self.db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
                            (session_id, sensor, "test-user", state, json.dumps(snapshot),
                             NOW.isoformat(), None))

    def store(self, payload, session="s1", qualification="ACTIVE_QUALIFIED", reason=None):
        with self.db:
            self.db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                            (session, payload["eventId"], json.dumps(payload), qualification, reason))

    def field(self, at=NOW+timedelta(hours=10)):
        return read_field_evidence(self.db, as_of=at, sensors=(SENSOR,))[SENSOR]

    def test_exact_one_hour_boundary(self):
        measured = NOW
        for offset, reason in [(3599.999, None), (3600, "BLE_DATA_STALE"),
                               (3600.001, "BLE_DATA_STALE")]:
            with self.subTest(offset=offset):
                item = event(str(offset), measured+timedelta(seconds=offset), measured)
                proof = measurement_time_evidence(item, binding(), "s1")
                self.assertIsNotNone(proof)
                self.assertEqual(reason, proof.reason)

    def test_stale_is_caution_medium_despite_missing_inputs(self):
        self.store(event("stale", NOW, NOW-timedelta(hours=1)))
        field = self.field()
        self.assertEqual("BLE_DATA_STALE", field.ble_data_reason)
        self.assertEqual(NOW, field.last_ble_observed_at)
        self.assertIsNone(field.ble_reason)  # Advertisements were actually observed.
        self.assertTrue(field.no_completion_history)
        self.assertEqual(("CAUTION", "MEDIUM"), summarize_confirmed_reasons(
            DirectSnapshot(SENSOR), field, missing_inputs=("quality",)))
        self.assertEqual(("CAUTION", "HIGH"), summarize_confirmed_reasons(
            DirectSnapshot(SENSOR, reason=DirectReason.STALE), field, missing_inputs=("quality",)))

    def test_new_qualified_observation_without_valid_timestamp_keeps_stale(self):
        self.store(event("old", NOW, NOW-timedelta(hours=1)))
        later = NOW+timedelta(minutes=1)
        self.store(event("unparsed", later, NOW, packetParsed=False))
        self.assertEqual(later, self.field().last_ble_observed_at)
        self.assertEqual("BLE_DATA_STALE", self.field().ble_data_reason)
        # Timestamp validity is independent of the other measured fields.
        self.store(event("new", later+timedelta(seconds=1), later, temperature=-5000, gas=0))
        self.assertIsNone(self.field().ble_data_reason)
        self.assertEqual("new", self.field().ble_measurement.event_id)

    def test_late_past_observation_cannot_override_newer_recovery(self):
        self.store(event("old", NOW, NOW-timedelta(hours=2)))
        future = NOW+timedelta(minutes=3)
        self.store(event("fresh", future, NOW+timedelta(minutes=2)))
        self.assertIsNone(self.field().ble_data_reason)
        self.store(event("backfill", NOW+timedelta(minutes=1), NOW-timedelta(hours=3)))
        self.assertEqual("fresh", self.field().ble_measurement.event_id)
        self.assertIsNone(self.field().ble_data_reason)
        # Aging the admin clock alone is not a new field sample.
        self.assertIsNone(self.field(NOW+timedelta(days=3)).ble_data_reason)

    def test_only_accepted_active_target_observations_affect_staleness(self):
        old = NOW-timedelta(hours=2)
        self.store(event("good-stale", NOW, old))
        for i, (qualification, reason, changes) in enumerate([
            ("PRE_ACTIVE_GHOST_EXCLUSION", None, {"phase":"GPS_PENDING"}),
            ("SESSION_ONLY", None, {}),
            ("ACTIVE_QUALIFIED", "REJECTED", {}),
            ("ACTIVE_QUALIFIED", None, {"targetObserved":False}),
            ("ACTIVE_QUALIFIED", None, {"sensorId":"sensor 02"}),
        ]):
            self.store(event(str(i), NOW+timedelta(minutes=i+1), NOW, **changes),
                       qualification=qualification, reason=reason)
        self.assertEqual("good-stale", self.field().ble_measurement.event_id)
        self.assertEqual(NOW, self.field().last_ble_observed_at)
        self.assertEqual("BLE_DATA_STALE", self.field().ble_data_reason)

    def test_raw_timestamp_mismatch_and_malformed_advertisement_excluded(self):
        good = event("valid", NOW, NOW-timedelta(seconds=1))
        self.assertIsNotNone(measurement_time_evidence(good, binding(), "s1"))
        for item in [
            {**good, "measuredAt": NOW.isoformat()},
            {**good, "measuredAt": None},
            {**good, "packetParsed":False},
            {**good, "advertisement":{**good["advertisement"], "rawData":"!!"}},
            {**good, "advertisement":{**good["advertisement"], "rawData":base64.b64encode(b"\x0f\x16\x1a\x18").decode()}},
            {**good, "advertisement":{**good["advertisement"], "bleName":"wrong"}},
            {**good, "advertisement":{**good["advertisement"], "rawData":base64.b64encode(base64.b64decode(good["advertisement"]["rawData"])*2).decode()}},
        ]:
            self.assertIsNone(measurement_time_evidence(item, binding(), "s1"))
        self.assertIsNone(measurement_time_evidence(event("future", NOW, NOW+timedelta(seconds=1)), binding(), "s1"))
        ambiguous = {**good, "advertisement":{**good["advertisement"], "rawData":packet(0x80000000)}}
        self.assertIsNone(measurement_time_evidence(ambiguous, binding(), "s1"))

    def test_opensrc_binding_uses_its_own_timestamp_offset(self):
        self.session("s2", binding("opensrc1", "OPENSRC"))
        data = event("open", NOW, NOW-timedelta(hours=2), name="opensrc1", packet_type="OPENSRC")
        self.store(data, session="s2")
        self.assertEqual("OPENSRC", self.field().ble_measurement.packet_type)
        self.assertEqual("BLE_DATA_STALE", self.field().ble_data_reason)

    def test_equal_observation_timestamp_is_not_proof_of_later_recovery(self):
        self.store(event("fresh", NOW, NOW-timedelta(seconds=1)))
        self.store(event("stale", NOW, NOW-timedelta(hours=1)))
        self.assertEqual("stale", self.field().ble_measurement.event_id)
        self.assertEqual("BLE_DATA_STALE", self.field().ble_data_reason)

    def test_as_of_and_other_sensor_filter(self):
        self.store(event("future", NOW+timedelta(minutes=1), NOW-timedelta(hours=2)))
        self.session("s-other", binding("sensor 02"), sensor="sensor 02")
        other = event("other", NOW, NOW-timedelta(hours=2), name="sensor 02", sensorId="sensor 02")
        self.store(other, session="s-other")
        self.assertIsNone(self.field(NOW).ble_measurement)
        self.assertIsNone(self.field(NOW).last_ble_observed_at)

    def test_admin_stale_state_and_separate_timestamps(self):
        self.store(event("stale-packet", NOW, NOW-timedelta(hours=1)))
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW+timedelta(minutes=1)
            html = endpoint(sensor=SENSOR, need="MEDIUM", _=None).body.decode()
        self.assertIn("BLE 측정 노후 · 관측 당시 1시간 이상", html)
        self.assertIn("최근 적격 BLE 관측 (사건 A)", html)
        self.assertIn("최근 BLE 측정 시각(시각 검증) (KST)", html)
        self.assertIn("3600초 · 노후 · 새 측정 확보 필요", html)
        self.assertIn("stale-packet", html)
        self.assertIn('class="state caution">주의', html)
        self.assertIn("완료 이력 없음", html)
        self.assertIn("센서 1대", html)

    def test_admin_does_not_round_pre_boundary_age_up_to_one_hour(self):
        observed = NOW+timedelta(seconds=3599, microseconds=999000)
        self.store(event("boundary", observed, NOW))
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = observed+timedelta(seconds=1)
            html = endpoint(sensor=SENSOR, need="ALL", _=None).body.decode()
        self.assertIn("3599.999초 · 노후 기준 미충족", html)
        # Filter choices are not active sensor findings.
        self.assertNotIn("BLE 측정 노후 · 관측 당시 1시간 이상", html.split("</form>", 1)[1])

    def test_new_observation_of_old_packet_can_activate_staleness_again(self):
        self.store(event("fresh", NOW, NOW-timedelta(seconds=1)))
        self.assertIsNone(self.field().ble_data_reason)
        later = NOW+timedelta(hours=1)
        self.store(event("reobserved", later, NOW-timedelta(seconds=1)))
        self.assertEqual("BLE_DATA_STALE", self.field().ble_data_reason)
        self.assertEqual("reobserved", self.field().ble_measurement.event_id)
