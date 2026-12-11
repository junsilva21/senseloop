"""Research map contract and persistent throttling, tested without calling the lab."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from history_database import ExistingHistoryDatabase, HistoryDatabaseUnavailable
from map_sync_worker import MapOwnerUnavailable, main, map_owner
from research_map import (
    MapClient, MapFetchError, read_map_snapshot, sync_map,
)

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)


def row(sensor="sensor 01", mode="direct", **changes):
    return {"sensor": sensor, "mode": mode, "latitude": 36.62, "longitude": 127.45,
            "temperature": 21.4, "co2": 510, "time": "2026-12-10 12:59:59",
            "fresh": True, **changes}


class ResearchMapTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "map.sqlite3"
        self.now = NOW
        self.client = Mock(spec=MapClient)
        self.client.fetch.return_value = [row()]

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def sync(self, **kwargs):
        return sync_map(self.db_path, self.client, clock=lambda: self.now, **kwargs)

    def snapshot(self):
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return read_map_snapshot(db)

    def test_request_has_no_query_or_key(self):
        opener = Mock(return_value=io.BytesIO(json.dumps([row()]).encode()))
        client = MapClient("http://research.example:10021/", opener=opener)
        self.assertEqual([row()], client.fetch())
        request = opener.call_args.args[0]
        self.assertEqual("/sensor/api/map/", urlsplit(request.full_url).path)
        self.assertEqual("", urlsplit(request.full_url).query)
        self.assertEqual("GET", request.get_method())
        self.assertNotIn("x-api-key", {key.lower() for key, _ in request.header_items()})
        self.assertEqual(10, opener.call_args.kwargs["timeout"])

    def test_canonical_aliases_both_modes_and_kst(self):
        self.client.fetch.return_value = [
            row("opensrc1"), row("sensor 07", "Mobile", temperature=23),
            row("opensrc2"), row("opensrc3"), row("opensrc4"), row("opensrc5"),
            row("pws01"), row("vs01"), row("vs02"),
        ]
        result = self.sync()
        self.assertEqual(("SUCCESS", 6, 3), (result.status, result.received_rows, result.ignored_rows))
        snap = self.snapshot()
        self.assertEqual(34, len(snap["sensors"]))
        self.assertTrue(snap["latest_available"])
        for n in (7, 15, 31, 32, 33):
            self.assertIsNotNone(snap["sensors"][f"sensor {n:02d}"]["direct"])
        direct = snap["sensors"]["sensor 07"]["direct"]
        mobile = snap["sensors"]["sensor 07"]["mobile"]
        self.assertEqual("opensrc1", direct["source_sensor"])
        self.assertEqual("2026-12-10T03:59:59.000000+00:00", direct["measured_at"])
        self.assertEqual(23, mobile["raw"]["temperature"])
        self.assertTrue(direct["present_in_latest_success"])
        self.assertIsNone(snap["sensors"]["sensor 34"]["direct"])

    def test_v4_english_kst_time_and_installation_coordinates(self):
        self.client.fetch.return_value = [
            row("sensor 18", time="Tue Nov 10 07:09:55 2026", fresh=False),
            row("sensor 02", time="Tue Nov  3 07:09:55 2026"),
            row("sensor 03", latitude=0, longitude=0),
        ]
        self.sync()
        sensors = self.snapshot()["sensors"]
        direct = sensors["sensor 18"]["direct"]
        self.assertEqual("2026-11-09T22:09:55.000000+00:00", direct["measured_at"])
        self.assertFalse(direct["source_fresh"])
        self.assertEqual([], direct["warnings"])
        self.assertEqual("2026-11-02T22:09:55.000000+00:00", sensors["sensor 02"]["direct"]["measured_at"])
        self.assertIn("MAP_COORDINATES_UNCONFIRMED", sensors["sensor 03"]["direct"]["warnings"])

    def test_coordinate_check_uses_only_last_success_and_never_fetches(self):
        self.client.fetch.return_value = [row("sensor 01", "mobile"), row("sensor 02")]
        self.sync()
        self.advance(61)
        self.client.fetch.return_value = [
            row("sensor 01", latitude=36.64, fresh=False),
            row("sensor 03"), row("sensor 03", "mobile", longitude=127.47),
            row("sensor 04", latitude=None), row("sensor 05", latitude=91),
            row("sensor 06", latitude=0, longitude=0),
            row("opensrc1", "mobile", lat=1, lon=2), row("sensor 08"), row("sensor 08", "mobile"),
            row("sensor 09", "mobile", latitude=None, longitude=None, lat=36.62, lon=127.45),
            row("pws01"), row("vs01"), row("vs02"),
        ]
        self.sync()
        self.advance(61)
        self.client.fetch.side_effect = MapFetchError("MAP_CONNECTION_FAILED")
        self.sync()
        before = self.db_path.read_bytes()
        out = io.StringIO()
        with (patch("sys.argv", ["map_sync_worker", "--db", str(self.db_path), "--inspect-coordinates"]),
              patch.dict("os.environ", {}, clear=True), patch("map_sync_worker.MapClient") as client,
              redirect_stdout(out)):
            self.assertEqual(0, main())
        client.assert_not_called()
        self.assertEqual(before, self.db_path.read_bytes())
        report = json.loads(out.getvalue())
        self.assertEqual("FAILED", report["status"])
        self.assertEqual({"AVAILABLE": 3, "CONFLICT": 1, "INVALID": 4, "MISSING": 26}, report["counts"])
        entries = {item["sensorId"]: item for item in report["sensors"]}
        self.assertEqual(34, len(entries))
        self.assertEqual(36.64, entries["sensor 01"]["latitude"])
        self.assertEqual("MISSING", entries["sensor 02"]["coordinateStatus"])
        self.assertEqual("CONFLICT", entries["sensor 03"]["coordinateStatus"])
        self.assertEqual(36.62, entries["sensor 07"]["latitude"])
        for sensor in ("sensor 02", "sensor 03", "sensor 04", "sensor 05", "sensor 06", "sensor 09"):
            self.assertIsNone(entries[sensor]["latitude"])
            self.assertIsNone(entries[sensor]["longitude"])

    def test_fetch_limit_persists_across_new_clients_and_interval_boundary(self):
        self.assertEqual("SUCCESS", self.sync().status)
        self.advance(59)
        other = Mock(spec=MapClient)
        self.assertEqual("SKIPPED", sync_map(self.db_path, other, clock=lambda: self.now).status)
        other.fetch.assert_not_called()
        self.advance(1)
        self.assertEqual("SUCCESS", self.sync().status)
        self.assertEqual(2, self.client.fetch.call_count)
        with self.assertRaises(ValueError):
            self.sync(interval_seconds=59)

    def test_concurrent_reservation_does_not_block_shared_db_or_duplicate_get(self):
        competing = Mock(spec=MapClient)
        def fetch():
            # Reservation is committed and no write lock is held over HTTP.
            self.assertEqual("IN_FLIGHT", self.snapshot()["status"])
            with closing(sqlite3.connect(self.db_path, timeout=0.1)) as db, db:
                db.execute("CREATE TABLE other_worker_data (value INTEGER)")
                db.execute("INSERT INTO other_worker_data VALUES (1)")
            result = sync_map(self.db_path, competing, clock=lambda: self.now)
            self.assertEqual("SKIPPED", result.status)
            self.advance(10)
            return [row()]
        self.client.fetch.side_effect = fetch
        result = self.sync()
        competing.fetch.assert_not_called()
        self.assertEqual(NOW + timedelta(seconds=70), result.next_request_at)

    def test_failures_and_omitted_rows_preserve_previous_cache(self):
        self.client.fetch.return_value = [row("sensor 01"), row("sensor 02", "mobile")]
        self.sync()
        success = self.snapshot()
        self.advance(60)
        self.client.fetch.side_effect = MapFetchError("MAP_CONNECTION_FAILED")
        self.assertEqual("FAILED", self.sync().status)
        failed = self.snapshot()
        self.assertFalse(failed["latest_available"])
        self.assertEqual(success["last_success_at"], failed["last_success_at"])
        self.assertEqual(success["sensors"], failed["sensors"])
        self.advance(60)
        self.client.fetch.side_effect = None
        self.client.fetch.return_value = [row("sensor 01", temperature=22)]
        self.sync()
        recovered = self.snapshot()
        self.assertTrue(recovered["latest_available"])
        missing = recovered["sensors"]["sensor 02"]["mobile"]
        self.assertFalse(missing["present_in_latest_success"])
        self.assertEqual(510, missing["raw"]["co2"])
        self.assertTrue(recovered["sensors"]["sensor 01"]["direct"]["present_in_latest_success"])

    def test_empty_valid_response_does_not_delete_sensors_or_cached_rows(self):
        self.sync()
        self.advance(60)
        self.client.fetch.return_value = []
        self.assertEqual("SUCCESS", self.sync().status)
        snap = self.snapshot()
        self.assertEqual(34, len(snap["sensors"]))
        self.assertTrue(snap["latest_available"])
        self.assertFalse(snap["sensors"]["sensor 01"]["direct"]["present_in_latest_success"])

    def test_malformed_envelope_duplicate_conflict_and_nonfinite_values_are_atomic(self):
        self.sync()
        old = self.snapshot()
        for payload, expected in (
            ({"rows": []}, "MAP_INVALID_RESPONSE"),
            ([row(), {"sensor": "sensor 02", "mode": "unknown"}], "MAP_INVALID_RESPONSE"),
            ([row(), row(temperature=40)], "MAP_DUPLICATE_SENSOR_MODE"),
            ([row(temperature=float("inf"))], "MAP_INVALID_RESPONSE"),
        ):
            with self.subTest(expected=expected):
                self.advance(60)
                self.client.fetch.return_value = payload
                result = self.sync()
                self.assertEqual(expected, result.error)
                self.assertEqual(old["sensors"], self.snapshot()["sensors"])

    def test_unconfirmed_time_coordinates_and_fresh_remain_distinct_from_analysis(self):
        self.client.fetch.return_value = [
            row(latitude=None, longitude=127.4, time="invalid", fresh="maybe", temperature=-5000),
            row("sensor 02", time="2026-12-10 13:01:00", fresh=False),
        ]
        self.sync()
        snap = self.snapshot()
        first = snap["sensors"]["sensor 01"]["direct"]
        self.assertIsNone(first["measured_at"])
        self.assertIsNone(first["longitude"])
        self.assertIsNone(first["source_fresh"])
        self.assertEqual(-5000, first["raw"]["temperature"])
        self.assertEqual(3, len(first["warnings"]))
        self.assertIsNone(snap["sensors"]["sensor 02"]["direct"]["measured_at"])
        self.assertFalse(snap["sensors"]["sensor 02"]["direct"]["source_fresh"])

    def test_retry_after_seconds_and_http_date_survive_restart(self):
        for header, delay in (("180", 180), ("Thu, 10 Dec 2026 04:10:00 GMT", 420)):
            with self.subTest(header=header):
                headers = Message()
                headers["Retry-After"] = header
                opener = Mock(side_effect=HTTPError("http://research.example", 429, "wait", headers, None))
                self.client = MapClient("http://research.example", opener=opener)
                result = self.sync()
                self.assertEqual("HTTP_429", result.error)
                self.assertEqual(self.now + timedelta(seconds=delay), result.next_request_at)
                self.advance(delay - 1)
                fresh_client = Mock(spec=MapClient)
                self.assertEqual("SKIPPED", sync_map(self.db_path, fresh_client, clock=lambda: self.now).status)
                fresh_client.fetch.assert_not_called()
                self.advance(1)
        self.client = Mock(spec=MapClient)
        self.client.fetch.return_value = [row()]
        self.assertEqual("SUCCESS", self.sync().status)

    def test_interrupted_reservation_recovers_with_an_additional_full_cooldown(self):
        self.client.fetch.side_effect = RuntimeError("simulated process death")
        with self.assertRaises(RuntimeError):
            self.sync()
        self.client.fetch.side_effect = None
        self.advance(119)
        self.assertEqual("SKIPPED", self.sync().status)
        self.advance(1)
        self.assertEqual("DEFERRED", self.sync().status)
        self.assertEqual("MAP_ATTEMPT_INTERRUPTED", self.snapshot()["error"])
        self.advance(59)
        self.assertEqual("SKIPPED", self.sync().status)
        self.advance(1)
        self.assertEqual("SUCCESS", self.sync().status)
        self.assertEqual(2, self.client.fetch.call_count)

    def test_read_snapshot_is_readonly_before_and_after_first_collection(self):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("CREATE TABLE existing (value TEXT)")
        before = self.db_path.read_bytes()
        self.assertEqual("NOT_CHECKED", self.snapshot()["status"])
        self.assertEqual(before, self.db_path.read_bytes())
        self.sync()
        before = self.db_path.read_bytes()
        with patch("research_map.MapClient.fetch", side_effect=AssertionError("no HTTP")):
            self.assertEqual(34, len(self.snapshot()["sensors"]))
            self.assertEqual(before, self.db_path.read_bytes())

    def test_production_missing_db_refuses_http_and_does_not_create_file(self):
        with self.assertRaises(HistoryDatabaseUnavailable):
            sync_map(ExistingHistoryDatabase(self.db_path.absolute()), self.client)
        self.assertFalse(self.db_path.exists())
        self.client.fetch.assert_not_called()

    def test_disappearing_production_db_is_not_recreated_after_fetch(self):
        with closing(sqlite3.connect(self.db_path)):
            pass
        def fetch():
            self.db_path.rename(self.db_path.with_suffix(".saved"))
            return [row()]
        self.client.fetch.side_effect = fetch
        with self.assertRaises(HistoryDatabaseUnavailable):
            sync_map(ExistingHistoryDatabase(self.db_path.absolute()), self.client)
        self.assertFalse(self.db_path.exists())

    def test_single_owner_lock_blocks_second_worker_and_releases_on_exit(self):
        with map_owner(self.db_path):
            with self.assertRaises(MapOwnerUnavailable):
                with map_owner(self.db_path):
                    self.fail("Second worker acquired the owner lock.")
        with map_owner(self.db_path):
            pass
        self.assertFalse(self.db_path.exists())

    def test_cli_once_requires_existing_db_and_refuses_second_owner(self):
        args = ["map_sync_worker", "--db", str(self.db_path), "--require-existing-db", "--once"]
        with patch("sys.argv", args), patch.dict("os.environ", {"RESEARCH_BASE_URL": "http://research.example"}), \
                patch("map_sync_worker.MapClient.fetch") as fetch, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as missing:
                main()
            self.assertEqual(2, missing.exception.code)
            self.assertFalse(self.db_path.exists())
            with closing(sqlite3.connect(self.db_path)):
                pass
            with map_owner(self.db_path):
                with self.assertRaises(SystemExit) as duplicate:
                    main()
            self.assertEqual(2, duplicate.exception.code)
            fetch.assert_not_called()

    def test_inspect_cli_does_not_need_research_configuration_or_write(self):
        self.sync()
        before = self.db_path.read_bytes()
        out = io.StringIO()
        with patch("sys.argv", ["map_sync_worker", "--db", str(self.db_path), "--inspect"]), \
                patch.dict("os.environ", {}, clear=True), redirect_stdout(out):
            self.assertEqual(0, main())
        self.assertEqual(34, len(json.loads(out.getvalue())["sensors"]))
        self.assertEqual(before, self.db_path.read_bytes())

    def test_http_invalid_json_and_503_report_sanitized_codes(self):
        opener = Mock(return_value=io.BytesIO(b'{"temp": NaN}'))
        with self.assertRaises(MapFetchError) as error:
            MapClient("http://research.example", opener=opener).fetch()
        self.assertEqual("MAP_INVALID_RESPONSE", error.exception.code)
        headers = Message()
        headers["Retry-After"] = "90"
        opener = Mock(side_effect=HTTPError("http://research.example", 503, "unavailable", headers, None))
        self.client = MapClient("http://research.example", opener=opener)
        result = self.sync()
        self.assertEqual("HTTP_503", result.error)
        self.assertEqual(NOW + timedelta(seconds=90), result.next_request_at)


if __name__ == "__main__":
    unittest.main()
