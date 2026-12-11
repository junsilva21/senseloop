import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from direct_history_batch import collect_direct_batch
from history_client import HistoryClient
from sensor_read_model import read_direct_snapshots


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
SENSORS = ("sensor 01", "sensor 02", "sensor 03")


def page(cursor=None):
    return BytesIO(json.dumps({"rows": [], "next_cursor": cursor}).encode("utf-8"))


def requested_sensors_and_cursors(open_url):
    requests = []
    for call in open_url.call_args_list:
        query = parse_qs(urlsplit(call.args[0].full_url).query)
        requests.append((query["sensor"][0], query.get("cursor", [None])[0]))
    return requests


class DirectHistoryBatchTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def collect(self, *, now=NOW, sensors=SENSORS, database="history.sqlite3"):
        return collect_direct_batch(
            self.directory / database,
            HistoryClient("https://research.example", "test-key"),
            start=NOW - timedelta(hours=1), end=NOW, sensors=sensors, clock=lambda: now,
        )

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_timeout_stops_other_sensors_and_retry_uses_saved_cursor(self, open_url, _):
        open_url.side_effect = [page(), page("sensor-02-page-2"), TimeoutError()]
        first = self.collect()
        self.assertEqual(SENSORS[:2], tuple(result.sensor for result in first.results))
        self.assertEqual([True, False], [result.complete for result in first.results])
        self.assertEqual("HISTORY_CONNECTION_FAILED", first.results[1].error)
        self.assertFalse(first.results[1].status.latest_available)
        self.assertFalse(first.complete)
        self.assertEqual(NOW + timedelta(hours=1), first.retry_at)
        self.assertEqual(SENSORS[2:], first.deferred_sensors)
        with closing(sqlite3.connect(self.directory / "history.sqlite3")) as db:
            snapshots = read_direct_snapshots(db, as_of=NOW, sensors=SENSORS)
        self.assertTrue(snapshots["sensor 01"].latest_available)
        self.assertEqual("HISTORY_CONNECTION_FAILED", snapshots["sensor 02"].unavailable_reason)
        self.assertEqual("HISTORY_DEFERRED", snapshots["sensor 03"].unavailable_reason)
        self.assertEqual(
            [("sensor 01", None), ("sensor 02", None), ("sensor 02", "sensor-02-page-2")],
            requested_sensors_and_cursors(open_url),
        )
        open_url.reset_mock()
        open_url.side_effect = [page(), page()]
        self.assertFalse(self.collect(now=first.retry_at - timedelta(seconds=1)).complete)
        open_url.assert_not_called()
        resumed = self.collect(now=first.retry_at)
        self.assertTrue(resumed.complete)
        self.assertEqual(first.results[0], resumed.results[0])
        self.assertTrue(resumed.results[1].status.latest_available)
        self.assertEqual([("sensor 02", "sensor-02-page-2"), ("sensor 03", None)],
                         requested_sensors_and_cursors(open_url))

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_retry_after_defers_other_sensors_and_survives_new_client(self, open_url, _):
        for code in (429, 503):
            with self.subTest(status=code):
                database = f"history-{code}.sqlite3"
                headers = Message()
                headers["Retry-After"] = "30"
                error = HTTPError("https://research.example", code, "retry later", headers, None)
                open_url.reset_mock()
                open_url.side_effect = [page(), page("resume"), error]

                limited = self.collect(database=database)
                deadline = NOW + timedelta(seconds=30)
                self.assertFalse(limited.complete)
                self.assertEqual(f"HTTP {code}", limited.results[-1].error)
                self.assertEqual(("sensor 03",), limited.deferred_sensors)
                with closing(sqlite3.connect(self.directory / database)) as db:
                    snapshots = read_direct_snapshots(db, as_of=NOW, sensors=SENSORS)
                self.assertTrue(snapshots["sensor 01"].latest_available)
                self.assertEqual("HISTORY_DEFERRED", snapshots["sensor 03"].unavailable_reason)
                self.assertEqual(deadline, limited.retry_at)
                self.assertEqual(
                    [("sensor 01", None), ("sensor 02", None), ("sensor 02", "resume")],
                    requested_sensors_and_cursors(open_url),
                )

                open_url.reset_mock()
                open_url.side_effect = [page(), page()]
                early = self.collect(now=deadline - timedelta(microseconds=1), database=database)
                self.assertFalse(early.complete)
                self.assertEqual(SENSORS, early.deferred_sensors)
                self.assertEqual(deadline, early.retry_at)
                open_url.assert_not_called()

                resumed = self.collect(now=deadline, database=database)
                self.assertTrue(resumed.complete)
                self.assertEqual(limited.results[0], resumed.results[0])
                self.assertEqual(
                    [("sensor 02", "resume"), ("sensor 03", None)],
                    requested_sensors_and_cursors(open_url),
                )

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_sensor_aliases_are_deduplicated_in_requested_order(self, open_url, _):
        open_url.side_effect = [page(), page()]
        batch = self.collect(sensors=("opensrc1", "sensor 03", " SENSOR 7 "))
        self.assertTrue(batch.complete)
        self.assertEqual(
            [("sensor 07", None), ("sensor 03", None)], requested_sensors_and_cursors(open_url),
        )
