"""HTTP regression tests for session reports and authenticated admin operations."""

import json
import re
import sqlite3
import subprocess
import sys
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import main

from admin_auth import hash_password
from analysis_recheck_worker import publish_analysis
from analysis_reevaluation import run_analysis_cycle
from admin_read_model import verification_detail
from field_ble_quality_store import decode_field_ble_assessment, refresh_field_ble_checkpoints
from game_temperature import prepare_temperature_basis
from main import accept_completion, app, database_path, open_database, prepare_attempts, record_completion_receipt
from raw_retention_cleanup import run_cleanup
from research_map import MapFetchError, sync_map
from sensor_operations import effective_state, reconcile_campaigns, record_recheck_completion
from analysis_reason_history import read_reason_history
from sensor_analysis.negative_evidence import read_verified_negatives
from sensor_read_model import read_field_evidence


SENSOR = "sensor 07"
SENSOR_URL = "/admin/sensors/sensor%2007"
KEY = "test-only-senseloop-api-session-secret"
SALT = bytes(range(16))
PASSWORD = "test-only-admin-passphrase"
ADMIN_HASH = SALT.hex() + "$" + hash_password(PASSWORD, SALT)


class SessionAndAdminApiTest(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "SENSELOOP_DB": str(Path(folder) / "session.sqlite"),
            "SENSELOOP_TOKEN_KEY": KEY, "ADMIN_ID": "fixture-admin",
            "SENSELOOP_ADMIN_PASSWORD_HASH": ADMIN_HASH,
        }))
        self.clock = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)
        self.enterContext(patch("main.now", side_effect=lambda: self.clock.isoformat(timespec="microseconds")))
        self.client = self.enterContext(TestClient(app, base_url="https://testserver", follow_redirects=False))
        self.player = self.register()

    def register(self):
        response = self.client.post("/api/v1/users", json={"registrationRequestId": str(uuid4())})
        self.assertEqual(201, response.status_code)
        return {"Authorization": "Bearer " + response.json()["accessToken"]}

    def start(self, auth=None, sensor=SENSOR):
        response = self.client.post("/api/v1/attempts", headers=auth or self.player, json={
            "requestId": str(uuid4()), "sensorId": sensor, "coreRuleVersion": "ghost-core-v2",
        })
        self.assertEqual(201, response.status_code, response.text)
        return response.json()

    def login(self):
        form = self.client.get("/admin/login")
        self.assertEqual(200, form.status_code)
        cookie = form.headers["set-cookie"]
        for attribute in ("sl_admin_preauth=", "Path=/admin", "Secure", "HttpOnly", "SameSite=lax"):
            self.assertIn(attribute, cookie)
        csrf = re.search(r'name="csrfToken" value="([^"]+)"', form.text)[1]
        response = self.client.post("/admin/login", data={
            "username": "fixture-admin", "password": PASSWORD, "csrfToken": csrf,
        })
        self.assertEqual(303, response.status_code, response.text)
        self.assertEqual("/admin/sensors", response.headers["location"])
        self.assertIn("sl_admin_session=", response.headers["set-cookie"])
        result = self.client.get("/admin/sensors")
        self.assertEqual(200, result.status_code)
        return result.headers["X-CSRF-Token"], result.json()

    def test_termination_is_phase_bound_evidence_validated_and_replayable(self):
        session = self.start()
        uri = f"/api/v1/attempts/{session['sessionId']}"
        self.clock += timedelta(seconds=2)
        stamp = self.clock.isoformat()
        payload = {
            "requestId": str(uuid4()), "reasonCode": "BLUETOOTH_OFF", "occurredAt": stamp,
            "phase": "GPS_PENDING", "phaseAnchorAt": session["startedAt"], "offsetMs": 2000,
            "deviceEvent": {"offsetMs": 2000, "observedAt": stamp, "foreground": True,
                            "missionScreenActive": True, "bluetoothEnabled": False, "permissionsGranted": True,
                            "locationServiceEnabled": True, "scanRunning": False},
            "gpsFix": None,
        }
        wrong_phase = {**payload, "phase": "ACTIVE", "requestId": str(uuid4())}
        rejected = self.client.post(uri + "/terminations", headers=self.player, json=wrong_phase)
        self.assertEqual(422, rejected.status_code, rejected.text)
        good = self.client.post(uri + "/terminations", headers=self.player, json=payload)
        self.assertEqual(200, good.status_code, good.text)
        self.assertEqual(("FAILED", "BLUETOOTH_OFF"), (good.json()["status"], good.json()["reasonCode"]))
        self.clock += timedelta(hours=2)
        again = self.client.post(uri + "/terminations", headers=self.player, json=payload)
        self.assertEqual(good.json(), again.json())
        conflict = self.client.post(uri + "/terminations", headers=self.player,
                                    json={**payload, "reasonCode": "SCAN_INTERRUPTED"})
        self.assertEqual("IDEMPOTENCY_CONFLICT", conflict.json()["error"]["code"])
        game = self.client.get("/api/v1/me/game", headers=self.player).json()
        self.assertEqual((0, None), (game["reservedCount"], game["activeSessionId"]))

    def activate_general_sensor(self):
        session = self.start(sensor="sensor 02")
        uri = f"/api/v1/attempts/{session['sessionId']}"
        gps = self.client.post(uri + "/gps", headers=self.player, json=self.gps_payload())
        self.assertEqual(200, gps.status_code, gps.text)
        return uri, gps.json()["activeAt"]

    def gps_payload(self):
        return {
            "requestId": str(uuid4()), "latitude": 36.62, "longitude": 127.45,
            "accuracyMeters": 5, "measuredAt": self.clock.isoformat(), "fixAgeMs": 0,
        }

    @staticmethod
    def device(stamp, ms):
        return {"offsetMs": ms, "observedAt": stamp, "foreground": True,
                "missionScreenActive": True, "bluetoothEnabled": True, "permissionsGranted": True,
                "locationServiceEnabled": True, "scanRunning": True}

    def bluetooth_stop(self, anchor, offset_ms):
        stamp = main.add_ms(anchor, offset_ms)
        return {
            "requestId": str(uuid4()), "reasonCode": "BLUETOOTH_OFF", "phase": "ACTIVE",
            "phaseAnchorAt": anchor, "offsetMs": offset_ms, "occurredAt": stamp,
            "deviceEvent": {**self.device(stamp, offset_ms), "bluetoothEnabled": False}, "gpsFix": None,
        }

    def test_sensor07_exit_and_read_only_diagnostic(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from deploy.check_terminations import report

        session = self.start()
        sid = session["sessionId"]
        uri = f"/api/v1/attempts/{sid}"
        gps = self.client.post(uri + "/gps", headers=self.player, json={
            "requestId": str(uuid4()), "latitude": 36.628895, "longitude": 127.457839,
            "accuracyMeters": 5, "measuredAt": self.clock.isoformat(), "fixAgeMs": 0,
        })
        anchor = gps.json()["activeAt"]
        self.clock += timedelta(seconds=15)
        stamp = self.clock.isoformat()
        payload = {"reasonCode": "OUT_OF_RANGE", "occurredAt": stamp, "phase": "ACTIVE",
                   "phaseAnchorAt": anchor, "offsetMs": 15000, "deviceEvent": self.device(stamp, 15000)}
        logs = []
        for delta, status in ((501, 422), (500, 200)):
            fix = {"fixId": "f1", "sampledOffsetMs": 15000, "fixAgeMs": 200, "distanceMeters": 55,
                   "accuracyMeters": 5, "sampledAt": (self.clock + timedelta(milliseconds=delta)).isoformat()}
            result = self.client.post(uri + "/terminations", headers=self.player,
                                      json={**payload, "gpsFix": fix, "requestId": str(uuid4())})
            self.assertEqual(status, result.status_code, result.text)
            logs.append(json.dumps({"MESSAGE": f'INFO: 127.0.0.1 - "POST {uri}/terminations HTTP/1.1" {status}',
                                    "__REALTIME_TIMESTAMP": str(int(self.clock.timestamp()*1e6))}))
        self.assertEqual(("FAILED", "OUT_OF_RANGE"), (result.json()["status"], result.json()["reasonCode"]))
        output = StringIO()
        with closing(sqlite3.connect(database_path().resolve().as_uri() + "?mode=ro", uri=True)) as db, redirect_stdout(output):
            report(db, logs, SENSOR, self.clock, self.clock + timedelta(minutes=1))
        self.assertIn("sensor 07 422", output.getvalue())
        self.assertIn("sampleMinusEventMs 501", output.getvalue())
        self.assertIn("OUT_OF_RANGE 200 OK otherFailedFields [] sampleMinusEventMs 500", output.getvalue())
        self.assertNotIn(sid, output.getvalue())
        self.assertNotIn("127.0.0.1", output.getvalue())

    def test_sensor07_exit_uses_monotonic_age_despite_server_clock_anchor_lag(self):
        session = self.start()
        uri = f"/api/v1/attempts/{session['sessionId']}"
        gps = self.client.post(uri + "/gps", headers=self.player, json={
            "requestId": str(uuid4()), "latitude": 36.628895, "longitude": 127.457839,
            "accuracyMeters": 5, "measuredAt": self.clock.isoformat(), "fixAgeMs": 0,
        })
        anchor = gps.json()["activeAt"]
        # Field report: the phone wall clock led the server-based event by 259 ms.
        # Simulate receipt before sampledAt; access-log time is not the exact receipt time.
        occurred = self.clock + timedelta(seconds=15)
        self.clock = occurred + timedelta(milliseconds=150)
        fix = {"fixId": "f1", "sampledOffsetMs": 15000, "fixAgeMs": 10, "distanceMeters": 55,
               "accuracyMeters": 5, "sampledAt": (occurred + timedelta(milliseconds=259)).isoformat()}
        body = {"requestId": str(uuid4()), "reasonCode": "OUT_OF_RANGE", "phase": "ACTIVE",
                "phaseAnchorAt": anchor, "offsetMs": 15000, "occurredAt": occurred.isoformat(),
                "deviceEvent": self.device(occurred.isoformat(), 15000), "gpsFix": fix}

        def submit(data):
            return self.client.post(uri + "/terminations", headers=self.player, json=data)

        future = {**body, "requestId": str(uuid4()), "gpsFix": {**fix,
                  "sampledAt": (occurred + timedelta(milliseconds=501)).isoformat()}}
        self.assertEqual(422, submit(future).status_code)
        self.clock += timedelta(milliseconds=2)
        self.assertEqual(422, submit(future).status_code)  # Replay cannot change the original decision.
        result = submit(body)
        self.assertEqual(200, result.status_code, result.text)
        view = result.json()
        self.assertEqual(("FAILED", "OUT_OF_RANGE", None), (view["status"], view["reasonCode"], view["reward"]))
        self.assertEqual(view, submit(body).json())
        game = self.client.get("/api/v1/me/game", headers=self.player).json()
        self.assertEqual((0, None), (game["reservedCount"], game["activeSessionId"]))

    def test_core_exit_uses_application_offset_and_original_fix_time_separately(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=2)
        stamp = self.clock.isoformat()
        fix = {"fixId": "f0", "sampledOffsetMs": 2000, "fixAgeMs": 200, "distanceMeters": 65,
               "accuracyMeters": 5, "sampledAt": (self.clock - timedelta(milliseconds=200)).isoformat()}
        payload = {"reasonCode": "OUT_OF_RANGE", "occurredAt": stamp, "phase": "ACTIVE",
                   "phaseAnchorAt": anchor, "offsetMs": 2000, "deviceEvent": self.device(stamp, 2000),
                   "gpsFix": fix, "requestId": str(uuid4())}

        def send(**changes):
            return self.client.post(uri + "/terminations", headers=self.player, json={**payload, **changes})

        for changes in ({"sampledAt": (self.clock + timedelta(milliseconds=501)).isoformat()},
                        {"sampledOffsetMs": 2001}, {"fixAgeMs": 30001},
                        {"sampledOffsetMs": 1500, "fixAgeMs": 29501},
                        {"accuracyMeters": 30.01}, {"distanceMeters": 50}):
            with self.subTest(changes=changes):
                denied = send(gpsFix={**fix, **changes}, requestId=str(uuid4()))
                self.assertEqual(422, denied.status_code)
                self.assertEqual("TERMINATION_EVIDENCE_INVALID", denied.json()["error"]["code"])
        self.assertEqual(422, send(gpsFix=None, requestId=str(uuid4())).status_code)
        self.assertEqual(422, send(offsetMs=3000, requestId=str(uuid4())).status_code)
        # Wall-clock tolerance never permits a future termination event.
        future = (self.clock + timedelta(milliseconds=1)).isoformat()
        self.assertEqual(422, send(offsetMs=2001, occurredAt=future, deviceEvent=self.device(future, 2001),
                                   requestId=str(uuid4())).status_code)
        result = send()
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(("FAILED", "OUT_OF_RANGE"), (result.json()["status"], result.json()["reasonCode"]))
        self.assertEqual(result.json(), send().json())
        self.assertIsNone(self.client.get("/api/v1/me/game", headers=self.player).json()["activeSessionId"])

    def test_exit_with_monotonic_evidence_at_age_limit_and_no_optional_wall_time(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=31)
        stamp = self.clock.isoformat()
        payload = {"requestId": str(uuid4()), "reasonCode": "OUT_OF_RANGE", "occurredAt": stamp,
                   "phase": "ACTIVE", "phaseAnchorAt": anchor, "offsetMs": 31000,
                   "deviceEvent": self.device(stamp, 31000),
                   "gpsFix": {"fixId": "f0", "sampledOffsetMs": 31000, "fixAgeMs": 30000,
                              "distanceMeters": 50.1, "accuracyMeters": 30}}
        result = self.client.post(uri + "/terminations", headers=self.player, json=payload)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual("OUT_OF_RANGE", result.json()["reasonCode"])

    def test_observation_without_wall_time_uses_age_and_rejects_future_or_stale_fixes(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=2)
        stamp = self.clock.isoformat()

        def event(name, age, **extra):
            return {"eventId": name, "sensorId": "sensor 02", "ruleVersion": "rule-1",
                    "observedAt": stamp, "measuredAt": None, "phase": "ACTIVE", "offsetMs": 2000,
                    "phaseAnchorAt": anchor, "targetObserved": True, "packetParsed": False,
                    "distanceMeters": 5, "accuracyMeters": 5, "fixAgeMs": age + 500,
                    "advertisement": {"bleName": "sensor 02"}, "deviceEvent": self.device(stamp, 2000),
                    "gpsFix": {"fixId": "f", "sampledOffsetMs": 1500, "distanceMeters": 5,
                               "accuracyMeters": 5, "fixAgeMs": age, **extra}}
        batch = [event("at-limit", 29500), event("stale", 29501),
                 event("future", 0, sampledAt=(self.clock + timedelta(milliseconds=1)).isoformat())]
        reply = self.client.post(uri + "/observations", headers=self.player, json={"events": batch})
        self.assertEqual(200, reply.status_code, reply.text)
        self.assertEqual(["ACTIVE_QUALIFIED", "SESSION_ONLY", "SESSION_ONLY"],
                         [row["qualification"] for row in reply.json()["results"]])
        with closing(open_database()) as db:
            self.assertEqual(1, db.execute("SELECT COUNT(*) FROM analysis_recheck_requests").fetchone()[0])

    def test_qualified_observation_only_queues_once_and_rolls_back_with_storage(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=2)
        stamp = self.clock.isoformat()
        event = {"eventId": "obs", "sensorId": "sensor 02", "ruleVersion": "rule-1",
                 "observedAt": stamp, "measuredAt": None, "phase": "ACTIVE", "offsetMs": 2000,
                 "phaseAnchorAt": anchor, "targetObserved": True, "packetParsed": False,
                 "distanceMeters": 5, "accuracyMeters": 5, "fixAgeMs": 0,
                 "advertisement": {"bleName": "sensor 02"}, "deviceEvent": self.device(stamp, 2000),
                 "gpsFix": {"fixId": "f", "sampledOffsetMs": 2000, "sampledAt": stamp,
                            "distanceMeters": 5, "accuracyMeters": 5, "fixAgeMs": 0}}

        def post(*events):
            return self.client.post(uri + "/observations", headers=self.player, json={"events": events})

        with patch("main.enqueue_analysis_recheck", side_effect=sqlite3.OperationalError("write error")):
            with self.assertRaises(sqlite3.OperationalError):
                post(event)
        with closing(open_database()) as db:
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
        received = post(event, {**event, "eventId": "other", "gpsFix": None},
                        {**event, "eventId": "invalid", "sensorId": "sensor 01"})
        self.assertEqual(["ACTIVE_QUALIFIED", "SESSION_ONLY", None],
                         [row["qualification"] for row in received.json()["results"]])
        self.assertEqual("REPLAYED", post(event).json()["results"][0]["status"])
        self.assertEqual("CONFLICT", post({**event, "distanceMeters": 6}).json()["results"][0]["status"])
        self.assertEqual(["OBSERVATION"], self.request_kinds())
        analysis = self.analyze()
        self.assertEqual(1, analysis.processed)
        self.assertIsNone(analysis.snapshot["sensors"]["sensor 02"]["field"]["last_completed_at"])

    def request_kinds(self):
        with closing(open_database()) as db:
            return [row[0] for row in db.execute("SELECT kind FROM analysis_recheck_requests ORDER BY kind")]

    def analyze(self):
        return run_analysis_cycle(database_path(), clock=lambda: self.clock, publish=publish_analysis)

    def ghost_payload(self, anchor):
        offsets = (0, 25000, 50000)
        return {
            "settingsVersion": "cfg-1", "ruleVersion": "rule-1", "coreRuleVersion": "ghost-core-v2",
            "outcomeClaim": "NEGATIVE_COMPLETE", "conditionMetOffsetMs": 75000,
            "evidencePersistedOffsetMs": 75000, "activeAnchorAt": anchor,
            "totalValidScanMs": 75000, "qualifiedNegativeScanMs": 75000, "miningActiveMs": 75000,
            "finalHp": 0, "targetObserved": False, "observedEventIds": [],
            "gpsIntervals": [{"startOffsetMs": ms, "endOffsetMs": ms+25000, "fixId": str(ms)}
                             for ms in offsets],
            "gpsFixes": [{"fixId": str(ms), "sampledOffsetMs": ms, "distanceMeters": 1,
                          "accuracyMeters": 5, "fixAgeMs": 0} for ms in offsets],
            "deviceEvents": [self.device(anchor, 0)], "observationManifest": {
                "complete": True, "targetEventCount": 0, "eventIds": [], "sealedAtOffsetMs": 75000},
            "preActiveTargetObserved": False, "activeQualifiedTargetObserved": False,
        }

    def target(self, anchor, ms, event_id="late"):
        stamp = (datetime.fromisoformat(anchor) + timedelta(milliseconds=ms)).isoformat()
        return {"eventId": event_id, "sensorId": "sensor 02", "ruleVersion": "rule-1",
                "observedAt": stamp, "measuredAt": None, "phase": "ACTIVE",
                "phaseAnchorAt": anchor, "offsetMs": ms, "targetObserved": True, "packetParsed": False,
                "distanceMeters": 5, "accuracyMeters": 5, "fixAgeMs": 0,
                "advertisement": {"bleName": "sensor 02"},
                "gpsFix": {"fixId": "f", "sampledOffsetMs": ms, "distanceMeters": 5,
                           "accuracyMeters": 5, "fixAgeMs": 0, "sampledAt": stamp},
                "deviceEvent": self.device(stamp, ms)}

    def post_events(self, uri, *events):
        response = self.client.post(uri + "/observations", headers=self.player, json={"events": events})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["results"]

    def test_ghost_requires_empty_count_and_exact_seal(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        payload = self.ghost_payload(anchor)
        manifest = payload["observationManifest"]
        for invalid in ({k: v for k, v in manifest.items() if k != "targetEventCount"},
                        {**manifest, "targetEventCount": 1},
                        {**manifest, "sealedAtOffsetMs": 75001}):
            response = self.client.post(uri + "/submissions", headers=self.player, json={
                **payload, "observationManifest": invalid, "evidencePersistedOffsetMs": 76000})
            self.assertEqual(422, response.status_code, response.text)
        self.assertEqual("ACTIVE", self.client.get(uri, headers=self.player).json()["status"])

    def test_late_sighting_at_seal_blocks_pending_ghost_and_releases_slot(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        payload = self.ghost_payload(anchor)
        fail = sqlite3.OperationalError("interrupted")
        fail.sqlite_errorcode = sqlite3.SQLITE_FULL
        with patch("main.field_gap_amount_units", side_effect=fail):
            pending = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual("REWARD_PENDING", pending.json()["status"])
        event = {**self.target(anchor, 75000), "gpsFix": None}
        self.assertEqual("SESSION_ONLY", self.post_events(uri, event)[0]["qualification"])
        self.assertEqual("REPLAYED", self.post_events(uri, event)[0]["status"])
        failed = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        self.assertEqual(("FAILED", "COMPLETION_EVIDENCE_INVALID", None),
                         (failed["status"], failed["reasonCode"], failed["reward"]))
        game = self.client.get("/api/v1/me/game", headers=self.player).json()
        self.assertEqual((0, None), (game["reservedCount"], game["activeSessionId"]))
        with closing(open_database()) as db:
            self.assertEqual("BEFORE_REWARD", db.execute("SELECT ghost_conflict FROM observation_audit").fetchone()[0])
            for name in ("mission_monsters", "mission_field_gap_grants", "mission_collection_grants"):
                self.assertEqual(0, db.execute(f"SELECT count(*) FROM {name}").fetchone()[0])

    def test_reward_recovery_checks_preexisting_unmarked_observations(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        with patch("main.recover_reward", side_effect=lambda _, view: view):
            pending = self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor))
        self.assertEqual("REWARD_PENDING", pending.json()["status"])
        sid = uri.split("/")[-1]
        with closing(open_database()) as db, db:
            db.execute("INSERT INTO observations VALUES (?,?,?,?,NULL)",
                       (sid, "late", json.dumps(self.target(anchor, 5000)), "ACTIVE_QUALIFIED"))
        result = self.client.get(uri, headers=self.player).json()
        self.assertEqual(("FAILED", None), (result["status"], result["reward"]))

    def test_same_sensor_reopens_at_30_minutes_without_promoting_a_second_negative(self):
        def mission():
            items = self.client.get("/api/v1/missions?view=all", headers=self.player).json()["items"]
            return next(item for item in items if item["sensorId"] == "sensor 02")

        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        paid = self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor)).json()
        deadline = datetime.fromisoformat(paid["reward"]["cooldownUntil"])
        self.assertEqual(1_800_000, mission()["cooldownRemainingMs"])
        self.clock += timedelta(minutes=30, milliseconds=-1)
        self.assertEqual(1, mission()["cooldownRemainingMs"])
        blocked = self.client.post("/api/v1/attempts", headers=self.player, json={
            "requestId": str(uuid4()), "sensorId": "sensor 02", "coreRuleVersion": "ghost-core-v2",
        })
        self.assertEqual(409, blocked.status_code)
        self.assertEqual("MISSION_COOLDOWN", blocked.json()["error"]["code"])
        self.clock += timedelta(milliseconds=1)
        self.assertEqual(deadline, self.clock)
        item = mission()
        self.assertEqual((True, 0), (item["eligible"], item["cooldownRemainingMs"]))
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        paid = self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor)).json()
        self.assertEqual("COMPLETED", paid["status"])
        row = self.analyze().snapshot["sensors"]["sensor 02"]
        reasons = {reason["code"] for reason in row["active_reasons"]}
        self.assertIn("BLE_NO_OBSERVATION_SINGLE", reasons)
        self.assertNotIn("BLE_NO_OBSERVATION_REPEATED", reasons)

    def test_independent_negative_survives_other_sessions_conflict(self):
        first_player = self.player
        first, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        paid = self.client.post(first + "/submissions", headers=self.player, json=self.ghost_payload(anchor))
        self.assertEqual("COMPLETED", paid.json()["status"])
        self.player = self.register()
        other, second_anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        paid = self.client.post(other + "/submissions", headers=self.player, json=self.ghost_payload(second_anchor))
        self.assertEqual("COMPLETED", paid.json()["status"])
        before = self.analyze().snapshot["sensors"]["sensor 02"]
        self.assertIn("BLE_NO_OBSERVATION_REPEATED", [r["code"] for r in before["active_reasons"]])
        self.clock += timedelta(seconds=1)
        self.player = first_player
        self.post_events(first, {**self.target(anchor, 75000), "gpsFix": None})
        cycle = self.analyze()
        self.assertEqual(1, cycle.processed)
        with closing(open_database()) as db:
            records = read_verified_negatives(db, sensors=["sensor 02"], as_of=self.clock)
            self.assertEqual([other.split("/")[-1]], [r.session_id for r in records])
            active = db.execute("SELECT code FROM analysis_reason_episodes WHERE cleared_at IS NULL")
            self.assertEqual(["BLE_NO_OBSERVATION_SINGLE"], [item[0] for item in active])

    def test_withdraw_session_only_after_payment(self):
        self.check_session_only_retraction(paid=True)

    def test_withdraw_session_only_before_payment(self):
        self.check_session_only_retraction(paid=False)

    def check_session_only_retraction(self, *, paid):
        sensor = "sensor 02"
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        payload = self.ghost_payload(anchor)
        if paid:
            reply = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        else:
            with patch("main.recover_reward", side_effect=lambda _, view: view):
                reply = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        self.assertEqual("COMPLETED" if paid else "REWARD_PENDING", reply["status"])
        first = self.analyze().snapshot["sensors"][sensor]
        self.assertIn("BLE_NO_OBSERVATION_SINGLE", [r["code"] for r in first["active_reasons"]])
        before = self.clock
        self.clock += timedelta(seconds=1)
        event = {**self.target(anchor, 75000), "gpsFix": None}
        self.assertEqual("SESSION_ONLY", self.post_events(uri, event)[0]["qualification"])
        self.assertEqual("REPLAYED", self.post_events(uri, event)[0]["status"])
        self.assertEqual(1, self.request_kinds().count("NEGATIVE_RETRACTED"))
        self.assertNotIn("OBSERVATION", self.request_kinds())
        with closing(open_database()) as db:
            if paid:
                self.assertEqual(1, len(read_verified_negatives(db, sensors=[sensor], as_of=before)))
            self.assertEqual((), read_verified_negatives(db, sensors=[sensor], as_of=self.clock))
            self.assertEqual(0, read_field_evidence(db, as_of=self.clock, sensors=[sensor])[sensor].negative_count)
        cycle = self.analyze()
        self.assertEqual((False, 1, 1), (cycle.full, cycle.processed, cycle.sensors))
        self.assertEqual("IDLE", self.analyze().status)
        with closing(open_database()) as db:
            field = read_field_evidence(db, as_of=self.clock, sensors=[sensor])[sensor]
            self.assertIsNone(field.last_ble_observed_at)
            self.assertIsNone(field.ble_measurement)
            self.assertIsNone(field.ble_reason)
            history = read_reason_history(db, sensor, as_of=self.clock)
            self.assertFalse(history["open_episodes"])
            closed, = history["closed_episodes"]
            self.assertEqual("NEGATIVE_RETRACTED", closed["recovery"]["cause"])
            evidence = closed["recovery"]["evidence"]
            self.assertEqual("AFTER_REWARD" if paid else "BEFORE_REWARD", evidence["ghost_conflict"])
            self.assertEqual(uri.split("/")[-1], evidence["session_id"])
        result = self.client.get(uri, headers=self.player).json()
        if paid:
            self.assertEqual(("COMPLETED", reply["reward"], reply["completedAt"]),
                             (result["status"], result["reward"], result["completedAt"]))
        else:
            self.assertEqual(("FAILED", None), (result["status"], result["reward"]))

    def test_paid_ghost_late_sighting_audited_once_without_changing_reward(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        payload = self.ghost_payload(anchor)
        paid = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        self.assertEqual("GHOST", paid["reward"]["monster"]["element"])
        self.clock += timedelta(minutes=1)
        received = self.clock
        event = self.target(anchor, 75000, "<late>")
        after = self.target(anchor, 75001, "after")
        results = self.post_events(uri, event, after)
        self.assertEqual(["STORED", "REJECTED"], [item["status"] for item in results])
        self.clock += timedelta(minutes=1)
        self.assertEqual("REPLAYED", self.post_events(uri, event)[0]["status"])
        again = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        self.assertEqual((paid["reward"], paid["completedAt"]), (again["reward"], again["completedAt"]))
        self.assertEqual(["FINAL_COMPLETION", "NEGATIVE_RETRACTED", "OBSERVATION", "VERIFIED_NEGATIVE"], self.request_kinds())
        self.login()
        path = "/admin/attempts/" + paid["sessionId"]
        detail = self.client.get(path, params={"includeEvidence": True}).json()
        self.assertEqual(1, detail["ghostConflictCount"])
        ref = detail["observedEventRefs"][0]
        self.assertEqual("AFTER_REWARD", ref["ghostConflict"])
        for field in ("receivedAt", "verifiedAt", "storedAt"):
            self.assertEqual(received, datetime.fromisoformat(ref[field]))
        page = self.client.get(path, headers={"Accept": "text/html"}).text
        self.assertIn("이미 지급한 보상은 유지됩니다", page)
        self.assertNotIn("<late>", page)
        sensor = self.client.get("/admin/", params={"sensor": "sensor 02"}).text
        self.assertIn("GHOST 판정과 상충하는 관측 1건 · 기존 보상 유지", sensor)
        self.assertIn("서버 수신(KST)", sensor)
        self.assertIn("&lt;late&gt;", sensor)

    def test_normal_completion_storage_deadline_and_missing_observations(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=301)
        payload = self.ghost_payload(anchor)
        payload.update(outcomeClaim="OBSERVED_COMPLETE", activeQualifiedTargetObserved=True,
                       targetObserved=True, observedEventIds=["late"], qualifiedNegativeScanMs=31000)
        payload["observationManifest"].update(targetEventCount=1, eventIds=["late"])
        late = self.client.post(uri + "/submissions", headers=self.player,
                                json={**payload, "evidencePersistedOffsetMs": 300001})
        self.assertEqual(422, late.status_code)
        payload["evidencePersistedOffsetMs"] = 300000
        waiting = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual("COMPLETION_PENDING", waiting.json()["status"])
        self.post_events(uri, self.target(anchor, 31000))
        paid = self.client.get(uri, headers=self.player).json()
        self.assertEqual("COMPLETED", paid["status"])
        self.assertNotEqual("GHOST", paid["reward"]["monster"]["element"])
        self.assertNotIn("COLLECTION_SUCCESS", [g["type"] for g in paid["reward"]["grants"]])

    def test_raw_retention_keeps_reward_audit_and_observation_replay(self):
        uri, anchor = self.activate_general_sensor()
        session_id = uri.rsplit("/", 1)[-1]
        self.clock += timedelta(seconds=31)
        event = self.target(anchor, 31000)
        epoch = int(self.clock.timestamp())
        packet = b"\x0b\x16\x1a\x18" + (540).to_bytes(2, "little") + (2100).to_bytes(2, "little")
        packet += epoch.to_bytes(4, "little")
        event.update(packetParsed=True, measuredAt=event["observedAt"],
                     advertisement={"bleName": "sensor 02", "rawEncoding": "BASE64",
                                    "rawData": b64encode(packet).decode()})
        rejected = {**event, "eventId": "wrong-sensor", "sensorId": "sensor 01"}
        received = self.post_events(uri, event, rejected)
        self.assertEqual(["STORED", "REJECTED"], [item["status"] for item in received])

        self.clock += timedelta(seconds=45)
        payload = self.ghost_payload(anchor)
        payload.update(outcomeClaim="OBSERVED_COMPLETE", activeQualifiedTargetObserved=True,
                       targetObserved=True, observedEventIds=["late"], qualifiedNegativeScanMs=31000)
        payload["observationManifest"].update(targetEventCount=1, eventIds=["late"])
        paid = self.client.post(uri + "/submissions", headers=self.player, json=payload).json()
        self.assertEqual("COMPLETED", paid["status"])
        refresh_field_ble_checkpoints(database_path(), as_of=self.clock)
        with closing(open_database()) as db:
            def detail():
                row = db.execute("SELECT * FROM attempts WHERE session_id=?", (session_id,)).fetchone()
                return verification_detail(db, row, "fixture-key", True)

            def assessment():
                encoded = db.execute("SELECT assessment_json FROM field_ble_inputs").fetchone()[0]
                return decode_field_ble_assessment(encoded)

            before = detail()
            original = assessment()
            self.assertTrue(before["rawAvailable"])
            self.clock += timedelta(days=7)
            self.assertEqual(0, run_cleanup(db, as_of=self.clock, apply=True)["ble"]["observations"])
            self.clock += timedelta(microseconds=1)
            self.assertEqual(2, run_cleanup(db, as_of=self.clock, apply=True)["ble"]["observations"])
            self.assertEqual(0, run_cleanup(db, as_of=self.clock, apply=True)["ble"]["observations"])
            compacted = assessment()
            self.assertEqual(original.fingerprint, compacted.fingerprint)
            self.assertNotIn("serviceData", compacted.raw)
            self.assertEqual(original.temperature, compacted.temperature)
            after = detail()
            self.assertFalse(after["rawAvailable"])
            self.assertEqual(before["reward"], after["reward"])
            self.assertEqual(before["completionEvidence"], after["completionEvidence"])
            self.assertEqual([{**item, "rawAvailable": False} for item in before["observedEventRefs"]],
                             after["observedEventRefs"])
            for (body,) in db.execute("SELECT payload FROM observations"):
                self.assertNotIn("advertisement", json.loads(body))
        self.assertEqual(["REPLAYED", "REJECTED", "CONFLICT"], [row["status"] for row in self.post_events(
            uri, event, rejected, {**event, "packetParsed": False},
        )])
        self.assertEqual(paid["reward"], self.client.get(uri, headers=self.player).json()["reward"])

    def pause_first_call(self, function, send, while_paused):
        entered = Event()
        resume = Event()

        def pause(*args):
            if not entered.is_set():
                entered.set()
                self.assertTrue(resume.wait(5))
            return function(*args)

        with patch("main." + function.__name__, side_effect=pause), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(send)
            try:
                self.assertTrue(entered.wait(5))
                while_paused()
            finally:
                resume.set()
            return pending.result(timeout=5)

    def gps_at_deadline(self, offset_ms):
        session = self.start(sensor="sensor 02")
        deadline = datetime.fromisoformat(session["gpsDeadlineAt"])
        self.clock = deadline + timedelta(milliseconds=offset_ms)
        return f"/api/v1/attempts/{session['sessionId']}", deadline, self.gps_payload()

    def test_rejected_start_reuses_original_result_after_slot_is_released(self):
        active = self.start(sensor="sensor 02")["sessionId"]
        request = {"requestId": str(uuid4()), "sensorId": "sensor 03", "coreRuleVersion": "ghost-core-v2"}
        denied = self.client.post("/api/v1/attempts", headers=self.player, json=request)
        self.assertEqual(409, denied.status_code, denied.text)
        self.assertEqual("SESSION_ALREADY_OCCUPIED", denied.json()["error"]["code"])
        cancelled = self.client.post(f"/api/v1/attempts/{active}/cancel", headers=self.player, json={
            "requestId": str(uuid4()), "reasonCode": "USER_CANCELLED",
        })
        self.assertEqual(200, cancelled.status_code, cancelled.text)
        with TestClient(app) as restarted:
            same = restarted.post("/api/v1/attempts", headers=self.player, json=request)
            changed = restarted.post("/api/v1/attempts", headers=self.player, json={**request, "sensorId": "sensor 04"})
            new = restarted.post("/api/v1/attempts", headers=self.player, json={**request, "requestId": str(uuid4())})
        self.assertEqual((409, denied.json()), (same.status_code, same.json()))
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (changed.status_code, changed.json()["error"]["code"]))
        self.assertEqual(201, new.status_code, new.text)

    def test_rejected_gps_replays_and_requires_a_new_id_for_a_new_fix(self):
        session = self.start(sensor="sensor 02")["sessionId"]
        url = f"/api/v1/attempts/{session}/gps"
        invalid = {**self.gps_payload(), "accuracyMeters": 100}
        denied = self.client.post(url, headers=self.player, json=invalid)
        self.assertEqual(422, denied.status_code, denied.text)
        self.assertEqual("GPS_FIX_INVALID", denied.json()["error"]["code"])
        valid = self.gps_payload()
        accepted = self.client.post(url, headers=self.player, json=valid)
        self.assertEqual((200, "ACTIVE"), (accepted.status_code, accepted.json()["status"]))
        self.clock += timedelta(seconds=1)
        with TestClient(app) as restarted:
            same = restarted.post(url, headers=self.player, json=invalid)
            changed = restarted.post(url, headers=self.player, json={**invalid, "accuracyMeters": 5})
            replay = restarted.post(url, headers=self.player, json=valid)
        self.assertEqual((422, denied.json()), (same.status_code, same.json()))
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (changed.status_code, changed.json()["error"]["code"]))
        self.assertEqual(200, replay.status_code, replay.text)
        for field in ("sessionId", "activeAt", "activeDeadlineAt", "submissionDeadlineAt"):
            self.assertEqual(accepted.json()[field], replay.json()[field])
        self.assertGreater(replay.json()["serverNow"], accepted.json()["serverNow"])

    def test_legacy_approved_request_ids_replay_and_gps_id_is_bound_to_its_session(self):
        request = {"requestId": str(uuid4()), "sensorId": "sensor 02", "coreRuleVersion": "ghost-core-v2"}
        started = self.client.post("/api/v1/attempts", headers=self.player, json=request).json()
        uri = f"/api/v1/attempts/{started['sessionId']}"
        gps = self.gps_payload()
        first = self.client.post(uri + "/gps", headers=self.player, json=gps)
        self.assertEqual((200, "ACTIVE"), (first.status_code, first.json()["status"]))
        with closing(open_database()) as db, db:
            db.execute("DELETE FROM attempt_request_outcomes")  # An existing DB has only the attempt row.
        wrong = self.client.post("/api/v1/attempts", headers=self.player, json={**request, "sensorId": "sensor 03"})
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (wrong.status_code, wrong.json()["error"]["code"]))
        replay = self.client.post("/api/v1/attempts", headers=self.player, json=request)
        self.assertEqual((201, started["sessionId"], "ACTIVE"),
                         (replay.status_code, replay.json()["sessionId"], replay.json()["status"]))
        cancelled = self.client.post(uri + "/cancel", headers=self.player, json={
            "requestId": str(uuid4()), "reasonCode": "USER_CANCELLED",
        })
        self.assertEqual(200, cancelled.status_code, cancelled.text)
        next_session = self.start(sensor="sensor 03")["sessionId"]
        new_uri = f"/api/v1/attempts/{next_session}/gps"
        wrong = self.client.post(new_uri, headers=self.player, json=gps)
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (wrong.status_code, wrong.json()["error"]["code"]))
        replay = self.client.post(uri + "/gps", headers=self.player, json=gps)
        self.assertEqual((200, "CANCELLED"), (replay.status_code, replay.json()["status"]))
        changed = self.client.post(new_uri, headers=self.player, json=gps)
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (changed.status_code, changed.json()["error"]["code"]))

    def test_gps_received_before_deadline_survives_expiry_and_new_start(self):
        self.check_gps_expiry_race(offset_ms=-1)

    def test_gps_received_at_deadline_survives_expiry_and_new_start(self):
        self.check_gps_expiry_race(offset_ms=0, processing_delay_ms=180_000)

    def check_gps_expiry_race(self, *, offset_ms, processing_delay_ms=1):
        uri, deadline, payload = self.gps_at_deadline(offset_ms)
        received = self.clock.isoformat(timespec="microseconds")

        def check_reserved():
            self.clock = deadline + timedelta(milliseconds=processing_delay_ms)
            view = self.client.get(uri, headers=self.player).json()
            self.assertEqual("GPS_PENDING", view["status"])
            start = self.client.post("/api/v1/attempts", headers=self.player, json={
                "requestId": str(uuid4()), "sensorId": "sensor 03", "coreRuleVersion": "ghost-core-v2",
            })
            self.assertEqual(409, start.status_code, start.text)
            self.assertEqual("SESSION_ALREADY_OCCUPIED", start.json()["error"]["code"])

        def submit():
            return self.client.post(uri + "/gps", headers=self.player, json=payload)

        accepted = self.pause_first_call(main.get_account, submit, check_reserved)
        self.assertEqual(200, accepted.status_code, accepted.text)
        self.assertEqual(("ACTIVE", received), (accepted.json()["status"], accepted.json()["activeAt"]))
        self.assertEqual(accepted.json(), submit().json())

    def test_gps_first_received_after_deadline_expires(self):
        uri, deadline, payload = self.gps_at_deadline(offset_ms=1)
        payload["measuredAt"] = deadline.isoformat()
        result = self.client.post(uri + "/gps", headers=self.player, json=payload)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(("FAILED", "GPS_EXPIRED"), (result.json()["status"], result.json()["reasonCode"]))

    def test_invalid_gps_only_protects_the_session_while_processing(self):
        uri, deadline, payload = self.gps_at_deadline(offset_ms=0)
        payload["accuracyMeters"] = 100

        def pass_deadline():
            self.clock = deadline + timedelta(milliseconds=1)
            self.assertEqual("GPS_PENDING", self.client.get(uri, headers=self.player).json()["status"])

        rejected = self.pause_first_call(
            main.get_account,
            lambda: self.client.post(uri + "/gps", headers=self.player, json=payload),
            pass_deadline,
        )
        self.assertEqual(422, rejected.status_code, rejected.text)
        self.assertEqual("GPS_FIX_INVALID", rejected.json()["error"]["code"])
        view = self.client.get(uri, headers=self.player).json()
        self.assertEqual(("FAILED", "GPS_EXPIRED"), (view["status"], view["reasonCode"]))
        self.start(sensor="sensor 03")

    def test_other_users_gps_does_not_stop_expiry(self):
        other = self.register()
        uri, deadline, payload = self.gps_at_deadline(offset_ms=0)

        def expire():
            self.clock = deadline + timedelta(milliseconds=1)
            view = self.client.get(uri, headers=self.player).json()
            self.assertEqual(("FAILED", "GPS_EXPIRED"), (view["status"], view["reasonCode"]))

        rejected = self.pause_first_call(
            main.get_account,
            lambda: self.client.post(uri + "/gps", headers=other, json=payload),
            expire,
        )
        self.assertEqual(404, rejected.status_code, rejected.text)

    def test_timely_receipt_survives_expiry_and_new_start_before_receipt_commit(self):
        self.check_submission_race(record_completion_receipt, offset_ms=-1, durable=False)

    def test_exact_deadline_receipt_survives_expiry_and_new_start_before_proof_storage(self):
        self.check_submission_race(accept_completion, offset_ms=0, durable=True)

    def test_termination_cannot_overwrite_a_completion_receipt(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        received = self.clock.isoformat(timespec="microseconds")
        payload = self.ghost_payload(anchor)
        stop = self.bluetooth_stop(anchor, 76000)

        def submit():
            return self.client.post(uri + "/submissions", headers=self.player, json=payload)

        def terminate():
            return self.client.post(uri + "/terminations", headers=self.player, json=stop)

        def check_receiving():
            stopped = terminate()
            self.assertEqual(409, stopped.status_code, stopped.text)
            self.assertEqual("SESSION_CLOSED", stopped.json()["error"]["code"])
            view = self.client.get(uri, headers=self.player).json()
            self.assertEqual(("ACTIVE", "RECEIVING", received, None),
                             (view["status"], view["processingPhase"], view["receivedAt"], view["storedAt"]))

        completed = self.pause_first_call(accept_completion, submit, check_receiving)
        self.assertEqual(200, completed.status_code, completed.text)
        self.assertEqual(("COMPLETED", received), (completed.json()["status"], completed.json()["receivedAt"]))
        replay = terminate()
        self.assertEqual(409, replay.status_code, replay.text)
        self.assertEqual("SESSION_CLOSED", replay.json()["error"]["code"])
        self.assertEqual(completed.json()["reward"], submit().json()["reward"])
        self.assertEqual(1, self.client.get("/api/v1/me/game", headers=self.player).json()["ownedCount"])

    def test_termination_waits_for_an_earlier_uncommitted_completion_receipt(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        received = self.clock.isoformat(timespec="microseconds")
        payload = self.ghost_payload(anchor)
        stop = self.bluetooth_stop(anchor, 76000)
        writing_receipt = Event()
        resume_receipt = Event()
        termination_waits_or_finishes = Event()
        wait_for = main._attempt_arrivals_changed.wait_for

        def pause_receipt(*args):
            writing_receipt.set()
            self.assertTrue(resume_receipt.wait(5))
            return record_completion_receipt(*args)

        def observe_wait(predicate):
            if not predicate():
                termination_waits_or_finishes.set()
            return wait_for(predicate)

        with (patch("main.record_completion_receipt", side_effect=pause_receipt),
              patch.object(main._attempt_arrivals_changed, "wait_for", side_effect=observe_wait),
              ThreadPoolExecutor(max_workers=2) as pool):
            submission = pool.submit(self.client.post, uri + "/submissions", headers=self.player, json=payload)
            try:
                self.assertTrue(writing_receipt.wait(5))
                self.clock += timedelta(milliseconds=1)
                termination = pool.submit(self.client.post, uri + "/terminations", headers=self.player, json=stop)
                termination.add_done_callback(lambda _: termination_waits_or_finishes.set())
                self.assertTrue(termination_waits_or_finishes.wait(5))
                self.assertFalse(termination.done(), "The termination finished before the earlier receipt was recorded.")
            finally:
                resume_receipt.set()
            rejected = termination.result(timeout=5)
            completed = submission.result(timeout=5)

        self.assertEqual(409, rejected.status_code, rejected.text)
        self.assertEqual("SESSION_CLOSED", rejected.json()["error"]["code"])
        self.assertEqual(200, completed.status_code, completed.text)
        self.assertEqual(("COMPLETED", received), (completed.json()["status"], completed.json()["receivedAt"]))

    def test_completion_does_not_reopen_an_attempt_after_termination(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=76)
        stopped = self.client.post(uri + "/terminations", headers=self.player, json=self.bluetooth_stop(anchor, 76000))
        self.assertEqual(200, stopped.status_code, stopped.text)
        rejected = self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor))
        self.assertEqual(409, rejected.status_code, rejected.text)
        self.assertEqual("SESSION_CLOSED", rejected.json()["error"]["code"])
        view = self.client.get(uri, headers=self.player).json()
        self.assertEqual(("FAILED", "BLUETOOTH_OFF", None, None),
                         (view["status"], view["reasonCode"], view["receivedAt"], view["reward"]))

    def test_termination_in_flight_does_not_extend_the_submission_deadline(self):
        uri, anchor = self.activate_general_sensor()
        deadline = datetime.fromisoformat(self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"])
        self.clock = deadline
        stop = self.bluetooth_stop(anchor, 76000)

        def expire():
            self.clock = deadline + timedelta(milliseconds=1)
            view = self.client.get(uri, headers=self.player).json()
            self.assertEqual(("EXPIRED", "SUBMISSION_EXPIRED"), (view["status"], view["reasonCode"]))

        rejected = self.pause_first_call(
            main.get_account,
            lambda: self.client.post(uri + "/terminations", headers=self.player, json=stop),
            expire,
        )
        self.assertEqual(409, rejected.status_code, rejected.text)
        self.assertEqual("SESSION_CLOSED", rejected.json()["error"]["code"])

    def check_submission_race(self, function, *, offset_ms, durable):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline) + timedelta(milliseconds=offset_ms)
        arrival = self.clock.isoformat(timespec="microseconds")
        payload = self.ghost_payload(anchor)

        def submit():
            return self.client.post(uri + "/submissions", headers=self.player, json=payload)

        def check_reserved():
            self.clock = datetime.fromisoformat(deadline) + timedelta(milliseconds=1)
            response = self.client.get(uri, headers=self.player).json()
            self.assertEqual("SUBMISSION_GRACE", response["status"])
            self.assertEqual("RECEIVING" if durable else None, response["processingPhase"])
            self.assertEqual(arrival if durable else None, response["receivedAt"])
            self.assertIsNone(response["storedAt"])
            self.assertIsNone(response["reward"])
            game = self.client.get("/api/v1/me/game", headers=self.player).json()
            self.assertEqual((response["sessionId"], 1), (game["activeSessionId"], game["reservedCount"]))
            start = self.client.post("/api/v1/attempts", headers=self.player, json={
                "requestId": str(uuid4()), "sensorId": "sensor 03", "coreRuleVersion": "ghost-core-v2",
            })
            self.assertEqual(409, start.status_code, start.text)
            self.assertEqual("SESSION_ALREADY_OCCUPIED", start.json()["error"]["code"])

        completed = self.pause_first_call(function, submit, check_reserved)
        self.assertEqual(200, completed.status_code, completed.text)
        self.assertEqual("COMPLETED", completed.json()["status"])
        self.assertEqual(arrival, completed.json()["receivedAt"])
        self.assertGreater(completed.json()["storedAt"], deadline)
        self.assertEqual(completed.json()["reward"], submit().json()["reward"])
        self.assertEqual(1, self.client.get("/api/v1/me/game", headers=self.player).json()["ownedCount"])

    def test_first_submission_after_deadline_cannot_reopen_an_expired_attempt(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline) + timedelta(milliseconds=1)
        late = self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor))
        self.assertEqual(409, late.status_code, late.text)
        self.assertEqual("SUBMISSION_EXPIRED", late.json()["error"]["code"])
        view = self.client.get(uri, headers=self.player).json()
        self.assertEqual("EXPIRED", view["status"])
        self.assertIsNone(view["receivedAt"])
        self.start(sensor="sensor 03")

    def test_other_users_submission_does_not_stop_expiry(self):
        other = self.register()
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)

        def expire():
            self.clock += timedelta(milliseconds=1)
            view = self.client.get(uri, headers=self.player).json()
            self.assertEqual("EXPIRED", view["status"])
            self.assertIsNone(view["receivedAt"])
            self.start(sensor="sensor 03")

        rejected = self.pause_first_call(
            record_completion_receipt,
            lambda: self.client.post(uri + "/submissions", headers=other, json=self.ghost_payload(anchor)),
            expire,
        )
        self.assertEqual(404, rejected.status_code, rejected.text)

    def test_invalid_evidence_resolves_after_deadline_and_releases_slot(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)
        payload = {**self.ghost_payload(anchor), "evidencePersistedOffsetMs": 300001}

        def pass_deadline():
            self.clock += timedelta(milliseconds=1)

        rejected = self.pause_first_call(
            accept_completion,
            lambda: self.client.post(uri + "/submissions", headers=self.player, json=payload),
            pass_deadline,
        )
        self.assertEqual(422, rejected.status_code, rejected.text)
        view = self.client.get(uri, headers=self.player).json()
        self.assertEqual("FAILED", view["status"])
        self.assertEqual(deadline, view["receivedAt"])
        self.assertIsNone(view["storedAt"])
        self.assertIsNone(view["reward"])
        self.start(sensor="sensor 03")

    def test_receipt_survives_failed_proof_storage_and_only_accepts_original_payload(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)
        payload = self.ghost_payload(anchor)
        failure = sqlite3.OperationalError("fixture: proof storage interrupted")
        failure.sqlite_errorcode = sqlite3.SQLITE_FULL
        with patch("main.reporting.merge_frozen_uploads", side_effect=failure):
            failed = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(503, failed.status_code, failed.text)
        self.assertEqual("SUBMISSION_UNCONFIRMED", failed.json()["error"]["code"])
        self.clock += timedelta(seconds=1)
        with TestClient(app, base_url="https://testserver") as client:
            state = client.get(uri, headers=self.player).json()
            self.assertEqual("RECEIVING", state["processingPhase"])
            self.assertEqual(deadline, state["receivedAt"])
            self.assertIsNone(state["storedAt"])
            altered = client.post(uri + "/submissions", headers=self.player, json={**payload, "bonusHits": []})
            self.assertEqual(409, altered.status_code, altered.text)
            self.assertEqual("IDEMPOTENCY_CONFLICT", altered.json()["error"]["code"])
            restored = client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(200, restored.status_code, restored.text)
        self.assertEqual("COMPLETED", restored.json()["status"])
        self.assertEqual(deadline, restored.json()["receivedAt"])

    def test_first_receipt_busy_at_deadline_is_recovered_before_expiry(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)
        payload = self.ghost_payload(anchor)
        connect = main.open_database

        def short_wait():
            db = connect()
            db.execute("PRAGMA busy_timeout=0")
            return db

        with closing(sqlite3.connect(database_path())) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch("main.open_database", side_effect=short_wait):
                refused = self.client.post(uri + "/submissions", headers=self.player, json=payload)
            self.assertEqual(503, refused.status_code, refused.text)
            writer.rollback()
        self.clock += timedelta(seconds=1)
        # A primary DB rollback must leave the journal entry available to the fresh process.
        with closing(open_database()) as db:
            prepare_attempts(db)
            main.advance_attempts(db, main.now())
            db.rollback()

        stopped, state, altered, restored, replay = self.requests_in_fresh_process([
            ["POST", uri + "/terminations", self.bluetooth_stop(anchor, 76000)],
            ["GET", uri, None],
            ["POST", uri + "/submissions", {**payload, "bonusHits": []}],
            ["POST", uri + "/submissions", payload],
            ["POST", uri + "/submissions", payload],
        ])
        self.assertEqual((409, "SESSION_CLOSED"), (stopped[0], stopped[1]["error"]["code"]))
        self.assertEqual(200, state[0])
        state = state[1]
        self.assertEqual((deadline, "RECEIVING", None),
                         (state["receivedAt"], state["processingPhase"], state["storedAt"]))
        self.assertEqual((409, "IDEMPOTENCY_CONFLICT"), (altered[0], altered[1]["error"]["code"]))
        self.assertEqual((200, deadline, "COMPLETED"), (restored[0], restored[1]["receivedAt"], restored[1]["status"]))
        self.assertEqual(restored, replay)
        self.assertEqual([], main.completion_receipt_journal.pending(database_path()))
        self.assertEqual(1, self.client.get("/api/v1/me/game", headers=self.player).json()["ownedCount"])

    def requests_in_fresh_process(self, requests):
        script = """
import json
import sys
from fastapi.testclient import TestClient
import main

stamp, auth, requests = json.load(sys.stdin)
main.now = lambda: stamp
with TestClient(main.app) as client:
    responses = [client.request(method, path, headers=auth, json=body) for method, path, body in requests]
print(json.dumps([[response.status_code, response.json()] for response in responses]))
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], cwd=Path(main.__file__).parent,
            input=json.dumps([self.clock.isoformat(timespec="microseconds"), self.player, requests]),
            capture_output=True, text=True, timeout=15, check=True,
        )
        return json.loads(result.stdout)

    def test_receipt_survives_exclusive_lock_during_fallback_read(self):
        uri, anchor = self.activate_general_sensor()
        deadline = datetime.fromisoformat(self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"])
        self.clock = deadline - timedelta(milliseconds=1)
        arrival = self.clock.isoformat(timespec="microseconds")
        payload = self.ghost_payload(anchor)
        connect = main.open_database
        defer_receipt = main.defer_completion_receipt
        write_failed = Event()
        read_locked = Event()

        def short_wait():
            db = connect()
            db.execute("PRAGMA busy_timeout=0")
            return db

        def defer(*args):
            write_failed.set()
            self.assertTrue(read_locked.wait(5))
            defer_receipt(*args)

        def submit():
            return self.client.post(uri + "/submissions", headers=self.player, json=payload)

        with closing(sqlite3.connect(database_path())) as writer, ThreadPoolExecutor(max_workers=1) as pool:
            writer.execute("BEGIN IMMEDIATE")
            with patch("main.open_database", side_effect=short_wait), patch("main.defer_completion_receipt", side_effect=defer):
                pending = pool.submit(submit)
                try:
                    self.assertTrue(write_failed.wait(5))
                    writer.rollback()
                    writer.execute("BEGIN EXCLUSIVE")
                    read_locked.set()
                    refused = pending.result(timeout=5)
                finally:
                    writer.rollback()
                    read_locked.set()
        self.assertEqual(503, refused.status_code, refused.text)
        self.clock = deadline + timedelta(seconds=1)
        restored = submit()
        self.assertEqual(200, restored.status_code, restored.text)
        self.assertEqual((arrival, "COMPLETED"), (restored.json()["receivedAt"], restored.json()["status"]))

    def test_deferred_receipt_survives_when_even_account_lookup_is_locked(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)
        payload = self.ghost_payload(anchor)

        def fail_fast():
            db = sqlite3.connect(database_path(), timeout=0)
            db.row_factory = sqlite3.Row
            return db

        with closing(sqlite3.connect(database_path())) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            with patch("main.open_database", side_effect=fail_fast):
                refused = self.client.post(uri + "/submissions", headers=self.player, json=payload)
            self.assertEqual(503, refused.status_code, refused.text)
            writer.rollback()
        self.clock += timedelta(seconds=1)
        (restored,) = self.requests_in_fresh_process([["POST", uri + "/submissions", payload]])
        self.assertEqual((200, deadline, "COMPLETED"), (restored[0], restored[1]["receivedAt"], restored[1]["status"]))

    def test_deferred_receipt_rechecks_owner_version_and_deadline(self):
        other = self.register()
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)
        payload = self.ghost_payload(anchor)

        def fail_fast():
            db = sqlite3.connect(database_path(), timeout=0)
            db.row_factory = sqlite3.Row
            return db

        with closing(sqlite3.connect(database_path())) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            with patch("main.open_database", side_effect=fail_fast):
                wrong_owner = self.client.post(uri + "/submissions", headers=other, json=payload)
                wrong_version = self.client.post(uri + "/submissions", headers=self.player,
                                                 json={**payload, "ruleVersion": "old-rule"})
                self.clock += timedelta(milliseconds=1)
                too_late = self.client.post(uri + "/submissions", headers=self.player, json=payload)
            self.assertEqual([503, 503, 503], [r.status_code for r in (wrong_owner, wrong_version, too_late)])
            writer.rollback()
        view = self.client.get(uri, headers=self.player).json()
        self.assertEqual(("EXPIRED", "SUBMISSION_EXPIRED", None, None),
                         (view["status"], view["reasonCode"], view["receivedAt"], view["reward"]))
        self.client.get(uri, headers=self.player)
        self.assertEqual([], main.completion_receipt_journal.pending(database_path()))

    def test_user_can_cancel_after_receipt_but_before_proof_storage(self):
        uri, anchor = self.activate_general_sensor()
        deadline = self.client.get(uri, headers=self.player).json()["submissionDeadlineAt"]
        self.clock = datetime.fromisoformat(deadline)

        def cancel():
            self.clock += timedelta(milliseconds=1)
            response = self.client.post(uri + "/cancel", headers=self.player, json={
                "requestId": str(uuid4()), "reasonCode": "USER_CANCELLED",
            })
            self.assertEqual(200, response.status_code, response.text)
            state = response.json()
            self.assertEqual("CANCELLED", state["status"])
            self.assertEqual(deadline, state["receivedAt"])
            self.assertIsNone(state["storedAt"])
            self.start(sensor="sensor 03")

        response = self.pause_first_call(
            accept_completion,
            lambda: self.client.post(uri + "/submissions", headers=self.player, json=self.ghost_payload(anchor)),
            cancel,
        )
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual("SESSION_CLOSED", response.json()["error"]["code"])

    def test_cancel_cutoff_uses_observation_time_not_delivery_time(self):
        uri, anchor = self.activate_general_sensor()
        self.clock += timedelta(seconds=1)
        cancel = {"reasonCode": "USER_CANCELLED", "requestId": str(uuid4())}
        self.assertEqual(200, self.client.post(uri + "/cancel", headers=self.player, json=cancel).status_code)
        self.clock += timedelta(seconds=2)
        self.client.post(uri + "/cancel", headers=self.player, json=cancel)
        results = self.post_events(uri, self.target(anchor, 1000, "before"), self.target(anchor, 1001))
        self.assertEqual("ACTIVE_QUALIFIED", results[0]["qualification"])
        self.assertEqual("OBSERVATION_TIME_INVALID", results[1]["reasonCode"])
        self.assertEqual(["OBSERVATION"], self.request_kinds())

    def test_verified_negative_before_reward_and_completion_recheck_exactly_once(self):
        uri, anchor = self.activate_general_sensor()
        session_id = uri.rsplit("/", 1)[1]
        self.clock += timedelta(seconds=76)
        payload = self.ghost_payload(anchor)
        db_full = sqlite3.OperationalError("fixture: reward interrupted")
        db_full.sqlite_errorcode = sqlite3.SQLITE_FULL
        with patch("main.field_gap_amount_units", side_effect=db_full):
            pending = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(202, pending.status_code, pending.text)
        self.assertEqual(["VERIFIED_NEGATIVE"], self.request_kinds())
        first = self.analyze()
        self.assertEqual(1, first.processed)
        row = first.snapshot["sensors"]["sensor 02"]
        self.assertIsNone(row["field"]["last_completed_at"])
        self.assertIn("BLE_NO_OBSERVATION_SINGLE", [r["code"] for r in row["active_reasons"]])
        with closing(open_database()) as db:
            evidence = db.execute("SELECT confirmed_json FROM analysis_reason_episodes WHERE sensor_id=?",
                                  ("sensor 02",)).fetchone()[0]
            proof = json.loads(evidence)["evidence"]["sessions"][0]
            self.assertEqual((session_id, 70000), (proof["session_id"], proof["required_scan_ms"]))
            self.assertNotIn("user_id", evidence)
        self.clock += timedelta(seconds=1)
        completed = self.client.get(uri, headers=self.player).json()
        self.assertEqual("COMPLETED", completed["status"])
        self.assertEqual(timedelta(minutes=30), datetime.fromisoformat(completed["reward"]["cooldownUntil"])
                         - datetime.fromisoformat(completed["completedAt"]))
        again = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(completed["reward"], again.json()["reward"])
        self.assertEqual(["FINAL_COMPLETION", "VERIFIED_NEGATIVE"], self.request_kinds())
        second = self.analyze()
        self.assertEqual((False, 1, 1), (second.full, second.processed, second.sensors))
        self.assertEqual(0, second.snapshot["sensors"]["sensor 02"]["field"]["field_gap_ms"])
        self.assertEqual("IDLE", self.analyze().status)
        with closing(open_database()) as db:
            saved = db.execute("SELECT payload FROM sensor_state_checkpoints WHERE sensor_id='sensor 02'").fetchone()
            self.assertEqual("NONE", json.loads(saved[0])["gapClass"])
            self.assertEqual(1, db.execute("SELECT count(*) FROM analysis_reason_episodes").fetchone()[0])

    def test_research_status_revisions_and_session_ownership(self):
        session = self.start()
        uri = f"/api/v1/attempts/{session['sessionId']}"
        stamp = self.clock.isoformat()

        def report(revision, status, *, report_id=None, **values):
            return {"reportId": report_id or str(uuid4()), "researchUpload": {
                "clientUploadId": "upload-1", "measurementId": "sensor 07@1", "measuredAt": stamp,
                "statusRevision": revision, "status": status, "reportedAt": stamp, "recordId": None, **values,
            }}

        def post(payload, user=None):
            return self.client.post(uri + "/research-upload-status", json=payload, headers=user or self.player)

        pending = report(1, "PENDING")
        self.assertEqual(404, post(pending, self.register()).status_code)
        original = post(pending)
        self.assertEqual(200, original.status_code, original.text)
        self.assertEqual(200, post(report(3, "UNKNOWN")).status_code)
        self.assertEqual(422, post(report(4, "SUCCEEDED")).status_code)
        self.assertEqual(409, post(report(4, "PENDING")).status_code)
        saved = post(report(4, "SUCCEEDED", recordId="external-42"))
        self.assertEqual(200, saved.status_code, saved.text)
        stale = post(report(2, "PENDING"))
        self.assertEqual(saved.json(), stale.json())
        self.assertEqual(original.json(), post(pending).json())
        self.assertEqual(409, post(report(4, "SUCCEEDED", recordId="different")).status_code)
        self.assertEqual(409, post(report(8, "FAILED", measurementId="another")).status_code)
        self.assertEqual(200, post(report(1, "FAILED", clientUploadId="upload-2")).status_code)
        state = self.client.get(uri, headers=self.player).json()
        self.assertEqual(["SUCCEEDED", "FAILED"], [item["status"] for item in state["researchUploads"]])
        self.assertEqual("GPS_PENDING", state["status"])

    def test_admin_cookie_csrf_operations_and_protected_history(self):
        self.assertEqual(401, self.client.get("/admin/sensors", headers=self.player).status_code)
        self.assertEqual(403, self.client.post("/admin/login", data={
            "username": "fixture-admin", "password": PASSWORD, "csrfToken": "wrong",
        }).status_code)
        active = self.start()
        admin_csrf, listed = self.login()
        self.assertEqual(34, len(listed["items"]))
        html = self.client.get("/admin/sensors", headers={"Accept": "text/html"})
        self.assertIn("센서 현황", html.text)
        self.assertEqual("Accept", html.headers["vary"])
        self.assertIn("로그아웃", self.client.get("/admin/").text)
        normal = self.client.get(SENSOR_URL).json()
        self.assertEqual(("GENERAL", "0"), (normal["operationState"], normal["operationVersion"]))
        body = {"requestId": str(uuid4()), "operationState": "UNAVAILABLE", "safetyRestrictionActive": True,
                "reason": "closed access", "expectedVersion": "0"}
        self.assertEqual(403, self.client.post(SENSOR_URL + "/operations", json=body).status_code)
        headers = {"X-CSRF-Token": admin_csrf}
        updated = self.client.post(SENSOR_URL + "/operations", json=body, headers=headers)
        self.assertEqual(200, updated.status_code, updated.text)
        self.assertEqual(updated.json(), self.client.post(
            SENSOR_URL + "/operations", json=body, headers=headers).json())
        duplicate = self.client.post(SENSOR_URL + "/operations", json={**body, "requestId": str(uuid4())},
                                     headers=headers)
        self.assertEqual(409, duplicate.status_code)
        state = self.client.get(f"/api/v1/attempts/{active['sessionId']}", headers=self.player).json()
        self.assertEqual(("CANCELLED", "SAFETY_CANCELLED"), (state["status"], state["reasonCode"]))
        history = self.client.get(SENSOR_URL + "/state-history").json()["items"]
        self.assertEqual(1, len(history))
        self.assertEqual("UNAVAILABLE", history[0]["currentOperationState"])
        verifications = self.client.get(SENSOR_URL + "/verifications").json()["items"]
        self.assertEqual(1, len(verifications))
        audit = self.client.get(verifications[0]["detailUrl"]).json()
        self.assertEqual("NORMAL_FIXED", audit["drawResult"]["drawMode"])
        self.assertEqual("closed access", audit["administratorAudit"]["reason"])
        self.assertNotIn("userId", audit)
        self.assertFalse(self.client.get(SENSOR_URL + "/measurements").json()["complete"])
        self.assertEqual(303, self.client.post("/admin/logout", data={"csrfToken": admin_csrf}).status_code)
        self.assertEqual(401, self.client.get(SENSOR_URL).status_code)

    def test_admin_known_issue_writes_are_protected_idempotent_and_sensor_scoped(self):
        url = SENSOR_URL + "/known-issues"
        registration = {"requestId": str(uuid4()), "mode": "ble", "metric": "HUMIDITY",
                        "issueCode": "KNOWN_ZERO", "evidence": "Verified humidity fault"}
        self.assertEqual(401, self.client.post(url, json=registration, headers=self.player).status_code)
        csrf, _ = self.login()
        self.assertEqual(403, self.client.post(url, json=registration).status_code)
        headers = {"X-CSRF-Token": csrf}
        created = self.client.post(url, json=registration, headers=headers)
        self.assertEqual(201, created.status_code, created.text)
        issue = created.json()
        self.assertEqual("HUMIDITY_ZERO_EXCLUSION", issue["effect"])
        self.assertEqual("OPEN", issue["status"])
        self.assertEqual(issue, self.client.get(url).json()["registered_issues"][0])
        self.clock += timedelta(minutes=1)
        self.assertEqual(issue, self.client.post(url, json=registration, headers=headers).json())
        self.assertEqual(409, self.client.post(url, json={**registration, "evidence": "changed"},
                                               headers=headers).status_code)
        resolve = f"/{issue['issue_id']}/resolve"
        resolution = {"requestId": str(uuid4()), "evidence": "Verified repair"}
        wrong_sensor = self.client.post("/admin/sensors/sensor%2002/known-issues" + resolve,
                                       json=resolution, headers=headers)
        self.assertEqual(404, wrong_sensor.status_code)
        resolution["requestId"] = str(uuid4())
        closed = self.client.post(url + resolve, json=resolution, headers=headers)
        self.assertEqual(200, closed.status_code, closed.text)
        self.assertEqual("RESOLVED", closed.json()["status"])
        self.assertEqual(issue["registered_by"], closed.json()["resolved_by"])
        self.clock += timedelta(minutes=1)
        self.assertEqual(closed.json(), self.client.post(url + resolve, json=resolution, headers=headers).json())
        self.assertEqual([], self.client.get(SENSOR_URL).json()["knownIssues"])

    def test_saved_completion_blocks_safety_cancel_and_70_second_ghost_reaches_analysis(self):
        session = self.start()
        sid = session["sessionId"]
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            row = db.execute("SELECT snapshot FROM attempts WHERE session_id=?", (sid,)).fetchone()
            snapshot = json.loads(row["snapshot"])
            completed = self.clock + timedelta(seconds=70)
            stamp = completed.isoformat(timespec="microseconds")
            snapshot["completion"] = {
                "storedAt": stamp,
                "verifiedAt": stamp,
                "completedAt": stamp,
                "submission": {"outcomeClaim": "NEGATIVE_COMPLETE", "activeAnchorAt": session["startedAt"],
                               "conditionMetOffsetMs": 70_000, "qualifiedNegativeScanMs": 70_000},
            }
            db.execute("UPDATE attempts SET status='COMPLETED', snapshot=? WHERE session_id=?",
                       (json.dumps(snapshot), sid))
        csrf, _ = self.login()
        denied = self.client.post(f"/admin/attempts/{sid}/safety-cancel", headers={"X-CSRF-Token": csrf},
                                  json={"requestId": str(uuid4()), "reason": "closed access"})
        self.assertEqual("COMPLETION_ALREADY_STORED", denied.json()["error"]["code"])
        with closing(open_database()) as db:
            result = read_field_evidence(db, as_of=completed, sensors=[SENSOR])
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE", result[SENSOR].ble_reason)


    def test_recheck_requires_two_distinct_completions_from_same_campaign(self):
        stamp = self.clock.isoformat(timespec="microseconds")
        repeated = "BLE_NO_OBSERVATION_REPEATED"
        high = {repeated, "DIRECT_STALE"}
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            campaigns = reconcile_campaigns(db, SENSOR, {repeated}, "test-v1", stamp)
            for _ in range(2):
                record_recheck_completion(db, campaigns, {repeated}, "session-a")
            self.assertEqual("RECHECK", effective_state(db, SENSOR, "GENERAL", high, {repeated}))
            record_recheck_completion(db, campaigns, {repeated}, "session-b")
            self.assertEqual("INSPECTION_PENDING", effective_state(db, SENSOR, "GENERAL", high, {repeated}))
            reconcile_campaigns(db, SENSOR, {repeated}, "test-v1", stamp, reset=True)
            self.assertEqual("RECHECK", effective_state(db, SENSOR, "GENERAL", high, {repeated}))
            self.assertEqual("INSPECTION_PENDING",
                             effective_state(db, SENSOR, "GENERAL", {"DIRECT_STALE"}, {repeated}))

    def test_completion_uses_frozen_basis_and_preserves_newer_research_status(self):
        stamp = self.clock.isoformat(timespec="microseconds")
        with closing(open_database()) as db, db:
            prepare_temperature_basis(db)
            db.execute("INSERT INTO game_temperature_basis VALUES (?,?,?,?,?,?)",
                       ("2026-12-08", "basis-first", stamp, "test", "15", "25"))
        session = self.start(sensor="sensor 02")
        uri = "/api/v1/attempts/" + session["sessionId"]
        self.assertNotIn("temperatureBasis", session)
        gps = self.client.post(uri + "/gps", headers=self.player, json={
            "requestId": str(uuid4()), "latitude": 36.62, "longitude": 127.45, "accuracyMeters": 5,
            "measuredAt": stamp, "fixAgeMs": 0,
        })
        self.assertEqual(200, gps.status_code, gps.text)
        anchor = gps.json()["activeAt"]
        with closing(open_database()) as db, db:
            db.execute("INSERT INTO game_temperature_basis VALUES (?,?,?,?,?,?)",
                       ("2026-12-09", "basis-second", stamp, "test", "35", "45"))

        def at(ms):
            return (datetime.fromisoformat(anchor) + timedelta(milliseconds=ms)).isoformat()

        def device(ms):
            return {"offsetMs": ms, "observedAt": at(ms), "foreground": True, "missionScreenActive": True,
                    "bluetoothEnabled": True, "permissionsGranted": True, "locationServiceEnabled": True,
                    "scanRunning": True}

        def fix(ms):
            return {"fixId": f"fix-{ms}", "sampledOffsetMs": ms, "distanceMeters": 0,
                    "accuracyMeters": 5, "fixAgeMs": 0}

        observed_ms = 31_000
        measured = at(observed_ms - 1_000)
        epoch = int(datetime.fromisoformat(measured).timestamp())
        packet = (bytes.fromhex("0b161a18") + (550).to_bytes(2, "little")
                  + (3000).to_bytes(2, "little", signed=True) + epoch.to_bytes(4, "little"))
        self.clock += timedelta(seconds=76)
        event = {"eventId": "observation-1", "sensorId": "sensor 02", "ruleVersion": "rule-1",
                 "observedAt": at(observed_ms), "measuredAt": measured, "phase": "ACTIVE",
                 "phaseAnchorAt": anchor, "offsetMs": observed_ms, "targetObserved": True, "packetParsed": True,
                 "distanceMeters": 0, "accuracyMeters": 5, "fixAgeMs": 6000,
                 "advertisement": {"bleName": "sensor 02", "rawEncoding": "BASE64",
                                   "rawData": b64encode(packet).decode()},
                 "gpsFix": {**fix(25_000), "sampledAt": at(25_000)}, "deviceEvent": device(observed_ms)}
        observed = self.client.post(uri + "/observations", headers=self.player, json={"events": [event]})
        self.assertEqual("ACTIVE_QUALIFIED", observed.json()["results"][0]["qualification"])
        upload = {"clientUploadId": "upload-1", "measurementId": f"sensor 02@{epoch}", "measuredAt": measured,
                  "statusRevision": 3, "status": "SUCCEEDED", "reportedAt": at(32_000), "recordId": "record-1"}
        posted = self.client.post(uri + "/research-upload-status", headers=self.player, json={
            "reportId": str(uuid4()), "researchUpload": upload,
        })
        self.assertEqual(200, posted.status_code, posted.text)
        payload = {
            "settingsVersion": "cfg-1", "ruleVersion": "rule-1", "coreRuleVersion": "ghost-core-v2",
            "outcomeClaim": "OBSERVED_COMPLETE", "conditionMetOffsetMs": 75_000, "evidencePersistedOffsetMs": 75_000,
            "totalValidScanMs": 75_000, "qualifiedNegativeScanMs": observed_ms, "miningActiveMs": 75_000, "finalHp": 0,
            "targetObserved": True, "observedEventIds": ["observation-1"], "activeAnchorAt": anchor,
            "gpsIntervals": [{"startOffsetMs": ms, "endOffsetMs": ms + 25_000, "fixId": f"fix-{ms}"}
                             for ms in (0, 25_000, 50_000)],
            "gpsFixes": [fix(ms) for ms in (0, 25_000, 50_000)], "deviceEvents": [device(0)],
            "observationManifest": {"complete": True, "targetEventCount": 1, "eventIds": ["observation-1"],
                                    "sealedAtOffsetMs": 75_000},
            "preActiveTargetObserved": False, "activeQualifiedTargetObserved": True,
            "researchUploads": [{**upload, "status": "PENDING", "statusRevision": 1, "recordId": None,
                                 "measurementId": "conflicting-frozen-identifier"}],
        }
        for negative in (observed_ms + 1, 75_001):
            invalid = {**payload, "qualifiedNegativeScanMs": negative}
            self.assertEqual(422, self.client.post(uri + "/submissions", headers=self.player, json=invalid).status_code)
        wrong_manifest = {**payload, "observationManifest": {**payload["observationManifest"], "targetEventCount": 2}}
        self.assertEqual(422, self.client.post(uri + "/submissions", headers=self.player,
                                               json=wrong_manifest).status_code)
        db_full = sqlite3.OperationalError("fixture: reward write interrupted")
        db_full.sqlite_errorcode = sqlite3.SQLITE_FULL
        with patch("main.field_gap_amount_units", side_effect=db_full):
            pending = self.client.post(uri + "/submissions", headers=self.player, json=payload)
            self.assertEqual(202, pending.status_code, pending.text)
            self.assertEqual("REWARD_PENDING", pending.json()["status"])
            self.assertIsNone(pending.json()["reward"])
            with closing(open_database()) as db:
                self.assertEqual(0, db.execute("SELECT COUNT(*) FROM mission_collection_grants").fetchone()[0])
                self.assertEqual(0, db.execute("SELECT COUNT(*) FROM mission_monsters").fetchone()[0])
            view = self.client.get("/api/v1/me/game", headers=self.player).json()
            self.assertEqual(1, view["reservedCount"])
            self.login()
            csrf = self.client.get("/admin/sensors").headers["X-CSRF-Token"]
            denied = self.client.post("/admin/attempts/" + session["sessionId"] + "/safety-cancel",
                                      headers={"X-CSRF-Token": csrf},
                                      json={"requestId": str(uuid4()), "reason": "close while pending"})
            self.assertEqual("COMPLETION_ALREADY_STORED", denied.json()["error"]["code"])

        response = self.client.get(uri, headers=self.player)
        self.assertEqual(200, response.status_code, response.text)
        completed = response.json()
        self.assertEqual(pending.json()["storedAt"], completed["storedAt"])
        self.assertEqual(pending.json()["verifiedAt"], completed["verifiedAt"])
        self.assertEqual(timedelta(minutes=30), datetime.fromisoformat(completed["reward"]["cooldownUntil"])
                         - datetime.fromisoformat(completed["completedAt"]))
        self.assertEqual("FIRE", completed["reward"]["monster"]["element"])
        self.assertIn("COLLECTION_SUCCESS", [grant["type"] for grant in completed["reward"]["grants"]])
        self.assertEqual("SUCCEEDED", completed["researchUploads"][0]["status"])
        replayed = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(completed["reward"], replayed.json()["reward"])
        with closing(open_database()) as db:
            self.assertEqual(1, db.execute("SELECT COUNT(*) FROM research_upload_conflicts").fetchone()[0])
        detail = self.client.get("/admin/attempts/" + session["sessionId"], params={"includeEvidence": True}).json()
        self.assertEqual("basis-first", detail["temperatureBasisVersion"])
        self.assertEqual("basis-first", detail["temperatureDecision"]["basisVersion"])
        self.assertEqual(completed["reward"]["monster"]["element"], detail["temperatureDecision"]["element"])
        self.assertEqual(["upload-1"], detail["observedEventRefs"][0]["clientUploadIds"])
        self.assertEqual(completed["reward"], detail["reward"])
        self.assertEqual(completed["reward"]["cooldownUntil"], detail["cooldownUntil"])


    def test_mission_audit_keeps_issued_rank_and_records_approved_and_rejected_starts(self):
        url = "/api/v1/missions?view=recommended"
        first = self.client.get(url, headers=self.player).json()
        second = self.client.get(url, headers=self.player).json()
        self.assertNotEqual(first["listId"], second["listId"])
        selected = first["items"][0]
        body = {"requestId": str(uuid4()), "sensorId": selected["sensorId"],
                "coreRuleVersion": "ghost-core-v2", "listId": first["listId"]}
        first_start = self.client.post("/api/v1/attempts", headers=self.player, json=body)
        self.assertEqual(201, first_start.status_code, first_start.text)
        session = first_start.json()["sessionId"]
        replay = self.client.post("/api/v1/attempts", headers=self.player, json=body)
        self.assertEqual(session, replay.json()["sessionId"])
        refused = self.client.post("/api/v1/attempts", headers=self.player,
                                   json={**body, "requestId": str(uuid4())})
        self.assertEqual("SESSION_ALREADY_OCCUPIED", refused.json()["error"]["code"])
        legacy_request = {key: value for key, value in body.items() if key != "listId"}
        legacy_request["requestId"] = str(uuid4())
        legacy = self.client.post("/api/v1/attempts", headers=self.player, json=legacy_request)
        self.assertEqual("SESSION_ALREADY_OCCUPIED", legacy.json()["error"]["code"])
        other = self.register()
        foreign = self.client.post("/api/v1/attempts", headers=other,
                                   json={**body, "requestId": str(uuid4()), "coreRuleVersion": "wrong"})
        self.assertEqual("CONFIG_VERSION_MISMATCH", foreign.json()["error"]["code"])
        history_url = f"/admin/sensors/{selected['sensorId']}/start-history"
        listing_url = "/admin/audit/mission-lists/" + first["listId"]
        for private in (history_url, listing_url, "/admin/audit/temperature"):
            self.assertIn(self.client.get(private).status_code, (401, 403))
        self.login()
        listing = self.client.get(listing_url).json()
        self.assertEqual(1, listing["items"][0]["rank"])
        self.assertEqual(selected["recommendationScore"], listing["items"][0]["recommendationScore"])
        self.assertEqual(selected["sensorId"], listing["items"][0]["sensorId"])
        foreign, legacy, denied, approved = self.client.get(history_url).json()["items"]
        self.assertIsNone(foreign["listId"])
        self.assertEqual("UNMATCHED_LIST_ID", foreign["link"])
        self.assertEqual((second["listId"], "LATEST_ISSUED"), (legacy["listId"], legacy["link"]))
        self.assertEqual("SESSION_ALREADY_OCCUPIED", denied["result"])
        self.assertEqual("APPROVED", approved["result"])
        self.assertEqual((session, first["listId"], 1, "EXPLICIT"),
                         (approved["sessionId"], approved["listId"], approved["rank"], approved["link"]))
        self.assertEqual(listing["userPseudonym"], approved["userPseudonym"])
        detail = self.client.get("/admin/attempts/" + session).json()
        self.assertEqual(first["listId"], detail["startSnapshot"]["selection"]["listId"])
        self.assertEqual([], self.client.get("/admin/audit/temperature").json()["items"])

    def test_map_template_and_gps_use_only_approved_current_installation_coordinates(self):
        template = Path(__file__).resolve().parents[1] / "sensor_registry.map.example.json"
        entries = json.loads(template.read_text(encoding="utf-8"))
        self.assertEqual([f"sensor {i:02d}" for i in range(1, 35)], [r["sensorId"] for r in entries])
        self.assertEqual({"sensor 07", "sensor 15", "sensor 31", "sensor 32", "sensor 33"},
                         {r["sensorId"] for r in entries if r["locationName"] != r["sensorId"]})
        for item in entries:
            self.assertTrue(item["useMapCoordinates"])
            self.assertIsNone(item["latitude"])
            self.assertIsNone(item["longitude"])
            self.assertFalse(item["accessAllowed"])
        registry = database_path().with_name("registry.json")
        self.enterContext(patch.dict("os.environ", {"SENSELOOP_SENSOR_REGISTRY": str(registry)}))

        def missions():
            response = self.client.get("/api/v1/missions?view=all", headers=self.player)
            self.assertEqual(200, response.status_code, response.text)
            return {r["sensorId"]: r for r in response.json()["items"]}

        client = Mock()
        client.fetch.return_value = [
            {"sensor": r["sensorId"], "mode": "mobile", "latitude": 36.62, "longitude": 127.45,
             "lat": 37.0, "lon": 128.0, "time": "Tue Nov 10 07:09:55 2026", "fresh": False}
            for r in entries
        ]
        sync_map(database_path(), client, clock=lambda: self.clock)
        registry.write_text(json.dumps(entries))
        self.assertFalse(any(r["eligible"] for r in missions().values()))
        for item in entries:
            item["accessAllowed"] = True
        registry.write_text(json.dumps(entries))
        self.assertEqual(34, sum(r["eligible"] for r in missions().values()))
        self.clock += timedelta(minutes=1)
        client.fetch.return_value = [client.fetch.return_value[6]]
        sync_map(database_path(), client, clock=lambda: self.clock)
        current = missions()
        self.assertEqual([SENSOR], [s for s in current if current[s]["eligible"]])
        self.assertIsNone(current["sensor 01"]["latitude"])
        self.assertIn("진로창업본부", current[SENSOR]["locationName"])
        session = self.start()
        self.assertEqual("opensrc1", session["sensorBinding"]["bleName"])
        self.assertEqual(36.62, session["sensorBinding"]["latitude"])
        self.assertEqual(127.45, session["sensorBinding"]["longitude"])
        gps = self.client.post(f"/api/v1/attempts/{session['sessionId']}/gps", headers=self.player, json={
            "requestId": str(uuid4()), "latitude": 36.62, "longitude": 127.45,
            "accuracyMeters": 5, "measuredAt": self.clock.isoformat(), "fixAgeMs": 0,
        })
        self.assertEqual(200, gps.status_code, gps.text)
        self.assertEqual("ACTIVE", gps.json()["status"])
        self.assertEqual(2, client.fetch.call_count)

    def test_map_registry_and_admin_keep_cached_data_but_require_access_approval(self):
        registry = database_path().with_name("registry.json")
        registry.write_text(json.dumps([
            {"sensorId": "sensor 01", "locationName": "Approved", "latitude": None, "longitude": None,
             "useMapCoordinates": True},
            {"sensorId": "sensor 03", "locationName": "Conflicting", "latitude": None, "longitude": None,
             "useMapCoordinates": True},
            {"sensorId": "sensor 07", "locationName": "Restricted", "latitude": 36.62, "longitude": 127.45,
             "accessAllowed": False},
        ]))
        with patch.dict("os.environ", {"SENSELOOP_SENSOR_REGISTRY": str(registry)}):
            def reading(sensor, mode="direct", lat=36.62):
                return {"sensor": sensor, "mode": mode, "latitude": lat, "longitude": 127.45,
                        "temperature": 23, "co2": 500, "time": "2026-12-10 18:00:00", "fresh": True}

            client = Mock()
            client.fetch.return_value = [reading("sensor 01"), reading("sensor 02"), reading("sensor 03"),
                                         reading("sensor 03", "mobile", 36.63)]
            sync_map(database_path(), client, clock=lambda: self.clock)
            items = {row["sensorId"]: row for row in self.client.get(
                "/api/v1/missions?view=all", headers=self.player).json()["items"]}
            self.assertTrue(items["sensor 01"]["eligible"])
            for sensor in ("sensor 02", "sensor 03", "sensor 07"):
                self.assertFalse(items[sensor]["eligible"])
            started = self.start(sensor="sensor 01")
            self.assertEqual(36.62, started["sensorBinding"]["latitude"])
            version = started["sensorBinding"]["coordinateVersion"]

            self.login()
            detail_path = "/admin/sensors/sensor%2001"
            detail = self.client.get(detail_path).json()
            self.assertEqual(2, len(detail["coordinateHistory"]))
            self.assertTrue(detail["mapSync"]["latestAvailable"])
            self.assertEqual("AVAILABLE", detail["mapSync"]["coordinateStatus"])
            conflict = self.client.get("/admin/sensors/sensor%2003").json()
            self.assertEqual("CONFLICT", conflict["mapSync"]["coordinateStatus"])
            self.assertEqual("2026-12-10T09:00:00.000000+00:00", detail["lastMapSyncAt"])
            self.assertEqual(23, detail["researchMapByMode"]["direct"]["raw"]["temperature"])
            self.clock += timedelta(minutes=1)
            client.fetch.side_effect = MapFetchError("HTTP_503", "120")
            sync_map(database_path(), client, clock=lambda: self.clock)
            failed = self.client.get(detail_path).json()
            self.assertEqual(detail["lastMapSyncAt"], failed["lastMapSyncAt"])
            self.assertEqual("HTTP_503", failed["mapSync"]["error"])
            self.assertFalse(failed["mapSync"]["latestAvailable"])
            self.assertEqual("PENDING", failed["sensorState"])
            self.assertEqual(detail["coordinateHistory"], failed["coordinateHistory"])

            self.clock += timedelta(minutes=2)
            client.fetch.side_effect = None
            client.fetch.return_value = [reading("sensor 01", lat=36.64)]
            sync_map(database_path(), client, clock=lambda: self.clock)
            assert_uri = "/api/v1/attempts/" + started["sessionId"]
            self.assertEqual(started["sensorBinding"], self.client.get(assert_uri, headers=self.player).json()["sensorBinding"])
            self.client.get("/api/v1/missions?view=all", headers=self.player)
            current = self.client.get(detail_path).json()["coordinateHistory"]
            self.assertEqual(4, len(current))
            self.assertEqual(36.64, current[0]["latitude"])
            self.assertEqual("MISSION", current[0]["purpose"])
            self.assertNotEqual(version, current[0]["coordinateVersion"])
            gps = {
                "requestId": str(uuid4()), "latitude": 36.64, "longitude": 127.45,
                "accuracyMeters": 5, "measuredAt": self.clock.isoformat(), "fixAgeMs": 0,
            }
            self.assertEqual(422, self.client.post(assert_uri + "/gps", headers=self.player, json=gps).status_code)
            accepted = self.client.post(assert_uri + "/gps", headers=self.player,
                                        json={**gps, "requestId": str(uuid4()), "latitude": 36.62})
            self.assertEqual(200, accepted.status_code, accepted.text)
            proof = self.client.get("/admin/attempts/" + started["sessionId"]).json()["gpsValidation"]["coordinateProof"]
            self.assertEqual((version, "HAVERSINE", 0.0),
                             (proof["coordinateVersion"], proof["method"], proof["distanceMeters"]))
            omitted = self.client.get("/admin/sensors/sensor%2002").json()
            self.assertFalse(omitted["mapSync"]["presentInLatestSuccess"])
            self.assertEqual("MAP_SENSOR_NOT_IN_LATEST_RESPONSE", omitted["mapSync"]["error"])
            self.assertEqual(3, client.fetch.call_count)

    def test_browser_uses_shared_state_mutation_and_shows_audit(self):
        headers = {"Accept": "text/html"}
        anonymous = self.client.get(SENSOR_URL, headers=headers)
        self.assertEqual((303, "/admin/login"), (anonymous.status_code, anonymous.headers["location"]))
        self.login()
        first = self.start()
        page = self.client.get(SENSOR_URL, headers=headers)
        self.assertIn("상태 변경 이력", page.text)
        self.assertIn("연구실 map 값", page.text)
        match = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text)
        operation = {**dict(match), "operationState": "INSPECTION_PENDING", "reason": "adjust from browser"}
        write = self.client.post(SENSOR_URL + "/operations/form", data=operation, headers=headers)
        self.assertEqual(303, write.status_code, write.text)
        stale = {**operation, "requestId": str(uuid4())}
        self.assertEqual(409, self.client.post(SENSOR_URL + "/operations/form", data=stale,
                                              headers=headers).status_code)
        history = self.client.get(SENSOR_URL + "/state-history", headers=headers)
        self.assertIn("adjust from browser", history.text)
        verifications = self.client.get(SENSOR_URL + "/verifications", headers=headers)
        self.assertIn(first["sessionId"], verifications.text)
        sid = "/admin/attempts/" + first["sessionId"]
        detail = self.client.get(sid, headers=headers)
        hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', detail.text))
        bad = self.client.post(sid + "/safety-cancel/form", data={**hidden, "csrfToken": "bad", "reason": "close"})
        self.assertEqual(403, bad.status_code)
        good = self.client.post(sid + "/safety-cancel/form", data={**hidden, "reason": "close"})
        self.assertEqual(303, good.status_code)
        updated = self.client.get(sid, headers=headers)
        self.assertIn("SAFETY_CANCELLED", updated.text)
        self.assertNotIn("안전 취소 확정", updated.text)
