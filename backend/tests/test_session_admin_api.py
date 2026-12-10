"""HTTP regression tests for session reports and authenticated admin operations."""

import json
import re
from base64 import b64encode
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from admin_auth import hash_password
from game_temperature import prepare_temperature_basis
from main import app, open_database, prepare_attempts
from sensor_operations import effective_state, reconcile_campaigns, record_recheck_completion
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

    def test_saved_completion_blocks_safety_cancel_and_70_second_ghost_reaches_analysis(self):
        session = self.start()
        sid = session["sessionId"]
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            row = db.execute("SELECT snapshot FROM attempts WHERE session_id=?", (sid,)).fetchone()
            snapshot = json.loads(row["snapshot"])
            snapshot["completion"] = {
                "storedAt": session["startedAt"],
                "verifiedAt": session["startedAt"],
                "completedAt": session["startedAt"],
                "submission": {"outcomeClaim": "NEGATIVE_COMPLETE", "activeAnchorAt": session["startedAt"],
                               "conditionMetOffsetMs": 70_000, "qualifiedNegativeScanMs": 70_000},
            }
            completed = self.clock + timedelta(seconds=70)
            snapshot["completion"]["completedAt"] = completed.isoformat(timespec="microseconds")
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
            "totalValidScanMs": 75_000, "qualifiedNegativeScanMs": 0, "miningActiveMs": 75_000, "finalHp": 0,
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
        wrong_manifest = {**payload, "observationManifest": {**payload["observationManifest"], "targetEventCount": 2}}
        self.assertEqual(422, self.client.post(uri + "/submissions", headers=self.player,
                                               json=wrong_manifest).status_code)
        response = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(200, response.status_code, response.text)
        completed = response.json()
        self.assertEqual("FIRE", completed["reward"]["monster"]["element"])
        self.assertIn("COLLECTION_SUCCESS", [grant["type"] for grant in completed["reward"]["grants"]])
        self.assertEqual("SUCCEEDED", completed["researchUploads"][0]["status"])
        replayed = self.client.post(uri + "/submissions", headers=self.player, json=payload)
        self.assertEqual(completed["reward"], replayed.json()["reward"])
        with closing(open_database()) as db:
            self.assertEqual(1, db.execute("SELECT COUNT(*) FROM research_upload_conflicts").fetchone()[0])
        self.login()
        detail = self.client.get("/admin/attempts/" + session["sessionId"], params={"includeEvidence": True}).json()
        self.assertEqual("basis-first", detail["temperatureBasisVersion"])
        self.assertEqual(["upload-1"], detail["observedEventRefs"][0]["clientUploadIds"])
        self.assertEqual(completed["reward"], detail["reward"])
