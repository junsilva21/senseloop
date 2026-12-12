"""Exercise the deployment CLI and shared DB without external requests."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from admin_sensor_view import create_admin_router, display_time
from direct_sync_worker import main
from history_database import (
    ExistingHistoryDatabase, HistoryDatabaseUnavailable, connect_history_database,
)


class OciWorkerDeploymentTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "senseloop.sqlite3"
        env = patch.dict("os.environ", {
            "RESEARCH_BASE_URL": "https://research.example",
            "RESEARCH_API_KEY": "test-key",
            "SENSELOOP_DB": str(self.path),
        })
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *, once=True, include_mobile=False):
        return patch("sys.argv", [
            "direct_sync_worker", "--db", str(self.path),
            "--require-existing-db",
            *(["--once"] if once else []),
            *(["--include-mobile"] if include_mobile else []),
        ])

    def test_external_analysis_does_not_run_a_second_checkpoint_writer(self):
        self.path.touch()
        with (patch("sys.argv", ["direct_sync_worker", "--db", str(self.path), "--once",
                                 "--require-existing-db", "--external-analysis"]),
              patch("direct_sync_worker.run_cycle", return_value=[]) as cycle,
              patch("direct_sync_worker.refresh_field_ble_checkpoints") as ble,
              patch("direct_sync_worker.checkpoint_sensor_states") as state,
              patch("direct_sync_worker.publish_temperature_basis") as basis,
              redirect_stderr(io.StringIO()) as captured):
            self.assertEqual(0, main())
        cycle.assert_called_once()
        basis.assert_called_once()
        ble.assert_not_called()
        state.assert_not_called()
        self.assertIn("external_analysis", captured.getvalue())

    def test_systemd_delegation_keeps_the_existing_collection_options(self):
        self.path.touch()
        with (patch.dict("os.environ", {"SENSELOOP_EXTERNAL_ANALYSIS": "1"}),
              self.cli(include_mobile=True),
              patch("direct_sync_worker.run_sync_cycle", return_value=[]) as collect,
              patch("direct_sync_worker.refresh_field_ble_checkpoints") as ble,
              patch("direct_sync_worker.checkpoint_sensor_states") as state,
              patch("direct_sync_worker.publish_temperature_basis") as temperature,
              redirect_stderr(io.StringIO())):
            self.assertEqual(0, main())
        collect.assert_called_once()
        temperature.assert_called_once()
        ble.assert_not_called()
        state.assert_not_called()

    @patch("history_client.urlopen")
    def test_missing_database_prevents_collection_and_file_creation(self, request):
        with self.cli(), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main()
        self.assertEqual(2, exc.exception.code)
        self.assertFalse(self.path.exists())
        request.assert_not_called()

    @patch("history_client.urlopen")
    def test_invalid_database_is_not_modified(self, request):
        invalid = b"not a sqlite database"
        self.path.write_bytes(invalid)
        with self.cli(), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main()
        self.assertEqual(2, exc.exception.code)
        self.assertEqual(invalid, self.path.read_bytes())
        request.assert_not_called()

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_collection_uses_existing_api_db_and_updates_admin(self, request, _):
        from main import database_path, open_database
        with closing(open_database()) as db, db:
            db.execute("CREATE TABLE deploy_test_marker (value TEXT)")
            db.execute("INSERT INTO deploy_test_marker VALUES ('keep me')")
        # Admin is initially missing actual Direct data; it does not initiate collection.
        endpoint = create_admin_router(database_path).routes[0].endpoint
        before = endpoint(sensor="sensor 01", need="ALL", _=None).body.decode()
        self.assertIn("아직 수집 확인 이력 없음", before)
        request.assert_not_called()

        observed = {}

        def fake_history(req, timeout):
            url = urlsplit(req.full_url)
            self.assertEqual("/sensor/api/history", url.path)
            self.assertEqual("test-key", req.get_header("X-api-key"))
            query = parse_qs(url.query)
            self.assertEqual(["direct"], query["mode"])
            sensor = query["sensor"][0]
            stamp = datetime.fromisoformat(query["end"][0]) - timedelta(minutes=1)
            observed[sensor] = max(stamp, observed.get(sensor, stamp))
            return io.BytesIO(json.dumps({
                "rows": [{"sensor": sensor, "mode": "direct",
                          "timestamp": stamp.timestamp(), "temp": 20, "co2": 500}],
                "next_cursor": None,
            }).encode())

        request.side_effect = fake_history
        with self.cli(), redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(0, main())

        reports = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertTrue(reports)
        self.assertTrue(all(report["complete"] for report in reports))
        self.assertTrue(all(report["failureReasons"] == {} for report in reports))
        self.assertEqual(34, len(observed))
        self.assertNotIn("test-key", stdout.getvalue())

        with closing(sqlite3.connect(database_path())) as db:
            self.assertEqual(("keep me",), db.execute("SELECT value FROM deploy_test_marker").fetchone())
            self.assertEqual(34, db.execute(
                "SELECT COUNT(DISTINCT sensor) FROM direct_history_windows WHERE checked_at IS NOT NULL"
            ).fetchone()[0])

        after = endpoint(sensor="sensor 01", need="ALL", _=None).body.decode()
        self.assertIn(display_time(observed["sensor 01"]), after)
        self.assertIn("유효 측정 확인", after)
        self.assertNotIn("아직 수집 확인 이력 없음", after)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_failure_report_contains_reason_without_key(self, request, _):
        from main import open_database
        with closing(open_database()) as db, db:
            pass

        def fake_history(req, timeout):
            query = parse_qs(urlsplit(req.full_url).query)
            if query["sensor"] == ["sensor 01"]:
                raise HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return io.BytesIO(b'{"rows":[],"next_cursor":null}')

        request.side_effect = fake_history
        with self.cli(), redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(1, main())
        for line in stdout.getvalue().splitlines():
            report = json.loads(line)
            self.assertFalse(report["complete"])
            self.assertEqual(["sensor 01"], report["failedSensors"])
            self.assertEqual({"sensor 01": "HTTP 403"}, report["failureReasons"])
        self.assertNotIn("test-key", stdout.getvalue())


    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_database_moved_after_first_cycle_never_recreated(self, request, _):
        from main import open_database
        with closing(open_database()) as db, db:
            db.execute("CREATE TABLE deploy_test_marker (value TEXT)")
            db.execute("INSERT INTO deploy_test_marker VALUES ('keep me')")

        request.side_effect = lambda *a, **kw: io.BytesIO(
            b'{"rows":[],"next_cursor":null}'
        )
        moved = self.path.with_name("moved.sqlite3")
        count_at_move = []

        def after_first_cycle(_delay):
            # All SQLite handles from the completed cycle must be closed here.
            count_at_move.append(request.call_count)
            self.path.rename(moved)

        with self.cli(once=False), patch("direct_sync_worker.sleep", side_effect=after_first_cycle), \
                redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr, \
                self.assertRaises(SystemExit) as exc:
            main()

        self.assertEqual(2, exc.exception.code)
        self.assertIn("Existing SQLite database required", stderr.getvalue())
        self.assertTrue(all(json.loads(row)["complete"] for row in stdout.getvalue().splitlines()))
        self.assertEqual([request.call_count], count_at_move)
        self.assertGreater(request.call_count, 0)
        self.assertFalse(self.path.exists())
        with closing(sqlite3.connect(moved)) as db:
            self.assertEqual(("keep me",), db.execute("SELECT value FROM deploy_test_marker").fetchone())
            self.assertEqual(34, db.execute(
                "SELECT COUNT(DISTINCT sensor) FROM direct_history_windows WHERE checked_at IS NOT NULL"
            ).fetchone()[0])

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_all_direct_and_mobile_collection_connections_use_mode_rw(self, request, _):
        # Exercise URI escaping, including a space and a reserved URI character.
        self.path = self.path.with_name("shared #history.sqlite3")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE deploy_test_marker (value TEXT)")

        modes = set()

        def fake_history(req, timeout):
            query = parse_qs(urlsplit(req.full_url).query)
            modes.add(query["mode"][0])
            if query["sensor"] == ["sensor 01"]:
                # A per-window failure exercises both pipelines. A shared 403
                # would correctly stop the batch before Mobile could start.
                raise HTTPError(req.full_url, 400, "Bad Request", {}, None)
            return io.BytesIO(b'{"rows":[],"next_cursor":null}')

        request.side_effect = fake_history
        original = sqlite3.connect
        with self.cli(include_mobile=True), patch("sqlite3.connect", wraps=original) as connect, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(1, main())

        self.assertEqual({"direct", "mobile"}, modes)
        self.assertGreater(connect.call_count, 10)
        expected_uri = self.path.absolute().as_uri() + "?mode=rw"
        for call in connect.call_args_list:
            self.assertEqual((expected_uri,), call.args)
            self.assertIs(call.kwargs.get("uri"), True)

    def test_disappearance_between_file_check_and_open_cannot_create_db(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE deploy_test_marker (value TEXT)")
        target = ExistingHistoryDatabase(self.path.absolute())
        moved = self.path.with_name("moved.sqlite3")

        def remove_after_check(_path):
            self.path.rename(moved)
            return True

        with patch.object(Path, "is_file", autospec=True, side_effect=remove_after_check), \
                self.assertRaisesRegex(HistoryDatabaseUnavailable, "Cannot open the existing SQLite database"):
            connect_history_database(target)
        self.assertFalse(self.path.exists())
        self.assertTrue(moved.exists())

    def test_default_development_database_can_still_be_created(self):
        self.assertFalse(self.path.exists())
        with closing(connect_history_database(self.path)) as db, db:
            db.execute("CREATE TABLE dev_test (value TEXT)")
        self.assertTrue(self.path.exists())

    def manual_cli(self, module):
        return patch("sys.argv", [
            module, "--db", str(self.path), "--sensor", "sensor 01",
            "--start", "2026-01-01T00:00:00+09:00", "--end", "2026-01-02T00:00:00+09:00",
        ])

    @patch("history_client.urlopen")
    def test_sleeping_worker_blocks_all_history_clis_but_not_analysis_or_map(self, request):
        from analysis_reevaluation import analysis_owner
        from direct_history_batch import main as batch
        from direct_history_pipeline import main as single
        from map_sync_worker import map_owner
        from worker_lock import history_owner

        self.path.touch()
        def during_sleep(_seconds):
            with analysis_owner(self.path), map_owner(self.path):
                for cli, entry in ((self.cli(include_mobile=True), main),
                                   (self.manual_cli("direct_history_batch"), batch),
                                   (self.manual_cli("direct_history_pipeline"), single)):
                    with cli, redirect_stderr(io.StringIO()) as output, self.assertRaises(SystemExit) as exc:
                        entry()
                    self.assertEqual(2, exc.exception.code)
                    self.assertIn("history worker", output.getvalue())
                    self.assertNotIn("test-key", output.getvalue())
            raise InterruptedError("simulated stop")

        with (self.cli(once=False), patch("direct_sync_worker.run_cycle", return_value=[]) as cycle,
              patch("direct_sync_worker.sleep", side_effect=during_sleep),
              redirect_stderr(io.StringIO()), self.assertRaisesRegex(InterruptedError, "simulated stop")):
            main()
        cycle.assert_called_once()
        request.assert_not_called()
        with history_owner(self.path):
            self.assertTrue(self.path.exists())

    @patch("history_client.urlopen", side_effect=TimeoutError())
    def test_single_sensor_timeout_blocks_manual_and_scheduled_retries(self, request):
        from direct_history_pipeline import main as single
        from direct_history_batch import main as batch

        with self.manual_cli("direct_history_pipeline"), redirect_stdout(io.StringIO()):
            self.assertEqual(1, single())
        request.assert_called_once()
        with self.manual_cli("direct_history_pipeline"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(1, single())
        deferred = json.loads(out.getvalue())
        self.assertEqual("HISTORY_DEFERRED", deferred["error"])
        self.assertGreater(deferred["retryAfterSeconds"], 3500)
        with self.manual_cli("direct_history_batch"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(1, batch())
        self.assertEqual(["sensor 01"], json.loads(out.getvalue())["deferredSensors"])
        with self.cli(include_mobile=True), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(1, main())
        request.assert_called_once()
