from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from main import app, open_database, prepare_attempts


class GameEconomyTest(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "SENSELOOP_DB": str(Path(folder) / "economy.sqlite3"),
            "SENSELOOP_TOKEN_KEY": "fixture-only-economy-test-key-000000000",
        }))
        self.clock = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)
        self.enterContext(patch("main.now", side_effect=lambda: self.stamp()))
        self.client = self.enterContext(TestClient(app))
        self.user_id, self.auth = self.register()

    def stamp(self):
        return self.clock.isoformat(timespec="microseconds")

    def register(self):
        response = self.client.post("/api/v1/users", json={"registrationRequestId": str(uuid4())})
        self.assertEqual(201, response.status_code)
        data = response.json()
        return data["userId"], {"Authorization": f"Bearer {data['accessToken']}"}

    def get(self, resource):
        response = self.client.get(f"/api/v1/me/{resource}", headers=self.auth)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def post(self, resource, request_id=None, *, auth=None, **fields):
        return self.client.post(f"/api/v1/me/{resource}", headers=self.auth if auth is None else auth,
                                json={"requestId": request_id or str(uuid4()), **fields})

    def seed_monster(self, instance_id, grade="NORMAL", element="EARTH"):
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            db.execute("INSERT INTO mission_monsters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                f"session-{instance_id}", instance_id, self.user_id, "sensor 07",
                f"{grade.lower()}-{element.lower()}", grade, element, self.stamp(), self.stamp(),
            ))

    def grant(self, amount):
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            db.execute("INSERT INTO mission_collection_grants VALUES (?, ?, ?)",
                       (str(uuid4()), self.user_id, amount))

    def test_catalog_reveals_only_discovered_slots_and_release_keeps_discovery(self):
        slots = self.get("collection")["slots"]
        self.assertEqual(["SILHOUETTE"] * 9 + ["HIDDEN"] * 3, [s["visibility"] for s in slots])
        self.assertTrue(all(s["speciesId"] is None and s["displayName"] is None for s in slots))

        self.seed_monster("ghost", "EPIC", "GHOST")
        self.clock += timedelta(seconds=10)
        monster = self.get("monsters")["items"][0]
        self.assertEqual(("ghost", 3, 1), (monster["instanceId"], monster["productionRateUnitsPerMs"],
                                           monster["ownedCountForSpecies"]))
        request_id = str(uuid4())
        _, other_auth = self.register()
        self.assertEqual(404, self.post("monsters/ghost/release", request_id, auth=other_auth).status_code)
        response = self.post("monsters/ghost/release", request_id)
        self.assertEqual(200, response.status_code)
        self.assertEqual(30_000, response.json()["balanceUnits"])
        self.assertEqual(self.stamp(), response.json()["lastSettledAt"])
        self.assertEqual(response.json(), self.post("monsters/ghost/release", request_id).json())
        self.assertEqual("IDEMPOTENCY_CONFLICT",
                         self.post("monsters/different/release", request_id).json()["error"]["code"])
        self.assertEqual("MONSTER_ALREADY_RELEASED",
                         self.post("monsters/ghost/release").json()["error"]["code"])
        self.assertEqual(0, self.get("monsters")["ownedCount"])
        self.assertEqual(0, self.get("wallet")["estimatedPendingUnits"])
        ghost, other_ghosts = self.get("collection")["slots"][10], (9, 11)
        self.assertEqual(("REVEALED", True, 0), (ghost["visibility"], ghost["discovered"], ghost["ownedCount"]))
        self.assertTrue(all(self.get("collection")["slots"][i]["speciesId"] is None for i in other_ghosts))

    def test_cap_concurrent_settlement_and_clock_reversal(self):
        self.seed_monster("legacy")
        self.clock += timedelta(hours=9)
        self.assertEqual(28_800_000, self.get("wallet")["estimatedPendingUnits"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.post("wallet/settlements"), range(2)))
        self.assertEqual([200, 200], [result.status_code for result in results])
        self.assertEqual([0, 28_800_000], sorted(result.json()["creditedUnits"] for result in results))
        settled_at = self.stamp()
        self.clock -= timedelta(seconds=10)
        self.assertEqual(0, self.post("wallet/settlements").json()["creditedUnits"])
        self.assertEqual(settled_at, self.get("wallet")["lastSettledAt"])
        self.clock += timedelta(seconds=11)
        self.assertEqual(1000, self.get("wallet")["estimatedPendingUnits"])

    def test_legacy_monster_only_produces_after_acquisition(self):
        self.clock += timedelta(hours=10)
        self.seed_monster("newer", "LEGEND", "FIRE")
        self.clock += timedelta(seconds=1)
        self.assertEqual(7_000, self.post("wallet/settlements").json()["creditedUnits"])

    def test_upgrade_records_rejection_and_applies_only_to_new_sessions(self):
        def start():
            r = self.client.post("/api/v1/attempts", headers=self.auth,
                                 json={"requestId": str(uuid4()), "sensorId": "sensor 07",
                                       "coreRuleVersion": "ghost-core-v2"})
            self.assertIn(r.status_code, (200, 201), r.text)
            return r.json()

        first = start()
        self.assertEqual(1, first["settings"]["pickaxeLevel"])
        self.assertEqual(1, self.get("monsters")["reservedCount"])
        request_id = str(uuid4())
        denied = self.post("pickaxe/upgrades", request_id, expectedLevel=2)
        self.assertEqual("INSUFFICIENT_BALANCE", denied.json()["error"]["code"])
        self.grant(1_500_000_000)
        self.assertEqual(denied.json(), self.post("pickaxe/upgrades", request_id, expectedLevel=2).json())
        self.assertEqual("LEVEL_CONFLICT", self.post("pickaxe/upgrades", expectedLevel=3).json()["error"]["code"])
        key = str(uuid4())
        bought = self.post("pickaxe/upgrades", key, expectedLevel=2)
        self.assertEqual(200, bought.status_code)
        self.assertEqual(12, bought.json()["miningDamageUnitsPerMs"])
        self.assertEqual(1_200_000_000, bought.json()["balanceUnits"])
        self.assertEqual(bought.json(), self.post("pickaxe/upgrades", key, expectedLevel=2).json())
        self.assertEqual("IDEMPOTENCY_CONFLICT",
                         self.post("pickaxe/upgrades", key, expectedLevel=3).json()["error"]["code"])
        session = self.client.get(f"/api/v1/attempts/{first['sessionId']}", headers=self.auth).json()
        self.assertEqual(10, session["settings"]["miningDamageUnitsPerMs"])
        self.assertEqual(2, self.get("game")["pickaxeLevel"])
        cancelled = self.client.post(f"/api/v1/attempts/{first['sessionId']}/cancel", headers=self.auth,
                                     json={"requestId": str(uuid4()), "reasonCode": "USER_CANCELLED"})
        self.assertEqual(200, cancelled.status_code)
        self.assertEqual(12, start()["settings"]["miningDamageUnitsPerMs"])
        self.assertEqual(0, self.post("pickaxe/upgrades", expectedLevel=3).json()["balanceUnits"])
        self.assertIsNone(self.get("pickaxe")["nextUpgradeCostUnits"])
        self.assertEqual("MAX_LEVEL", self.post("pickaxe/upgrades", expectedLevel=4).json()["error"]["code"])
