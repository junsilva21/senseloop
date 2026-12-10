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

    def cli(self):
        return patch("sys.argv", [
            "direct_sync_worker", "--db", str(self.path),
            "--require-existing-db", "--once",
        ])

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
