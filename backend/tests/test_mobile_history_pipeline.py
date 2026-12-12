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
from mobile_history_pipeline import collect_mobile_batch
from sensor_read_model import read_direct_snapshots


NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
START = NOW - timedelta(hours=1)
SENSOR = "sensor 31"


def page(rows=(), cursor=None):
    return BytesIO(json.dumps({"rows": list(rows), "next_cursor": cursor}).encode("utf-8"))


def reading(at, **extra):
    return {"sensor": SENSOR, "mode": "mobile", "timestamp": at.timestamp(),
            "temp": 0, "co2": 550, **extra}


def queries(open_url):
    return [parse_qs(urlsplit(call.args[0].full_url).query) for call in open_url.call_args_list]


class MobileHistoryPipelineTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.sqlite3"

    def collect(self, mobile=True, *, now=NOW, client=None):
        collector = collect_mobile_batch if mobile else collect_direct_batch
        return collector(
            self.path, client or HistoryClient("https://research.example", "fixture-only"),
            start=START, end=NOW, sensors=(SENSOR,), clock=lambda: now,
        )

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_separate_modes_resume_and_preserve_preprocessing(self, open_url, _):
        sample = reading(NOW - timedelta(minutes=5))
        open_url.side_effect = [
            page([reading(NOW - timedelta(minutes=20), mode="direct", temp=22)]),
            page([sample], "mobile-cursor"), TimeoutError(),
            page([sample, reading(NOW, temp=22), reading(NOW - timedelta(minutes=1), timestamp="bad")]),
        ]
        self.assertTrue(self.collect(mobile=False).complete)
        first = self.collect()
        self.assertFalse(first.complete)
        self.assertEqual("HISTORY_CONNECTION_FAILED", first.results[0].error)
        self.assertIsNone(first.results[0].checked_at)
        self.assertFalse(self.collect(mobile=False, now=NOW + timedelta(minutes=59)).complete)
        resumed = self.collect(now=NOW + timedelta(hours=1))
        self.assertTrue(resumed.complete)
        self.assertEqual(NOW - timedelta(minutes=5), resumed.results[0].last_mobile_at)
        self.assertEqual(
            [("direct", None), ("mobile", None), ("mobile", "mobile-cursor"), ("mobile", "mobile-cursor")],
            [(q["mode"][0], q.get("cursor", [None])[0]) for q in queries(open_url)],
        )
        self.assertTrue(self.collect(mobile=False, now=NOW + timedelta(hours=1)).complete)
        self.assertEqual(resumed, self.collect(now=NOW + timedelta(minutes=61)))
        self.assertEqual(4, open_url.call_count)
        with closing(sqlite3.connect(self.path)) as db:
            snapshot = read_direct_snapshots(db, as_of=NOW, sensors=(SENSOR,))[SENSOR]
            self.assertEqual(NOW - timedelta(minutes=20), snapshot.last_direct_at)
            row = db.execute(
                """SELECT gas_kind, json_extract(temperature, '$.error'), json_extract(gas, '$.error')
                   FROM direct_history_assessments WHERE mode='mobile' AND measured_at=?""",
                ((NOW - timedelta(minutes=5)).isoformat(),),
            ).fetchone()
            self.assertEqual(("ECO2", "KNOWN_ZERO", None), row)
            self.assertEqual(1, db.execute("SELECT COUNT(*) FROM mobile_history_windows").fetchone()[0])

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_retry_after_in_one_mode_blocks_the_other_after_restart(self, open_url, _):
        for index, (mobile, code) in enumerate(((True, 429), (False, 503))):
            with self.subTest(mode=mobile, code=code):
                self.path=self.path.with_name(f"cooldown-{index}.sqlite3")
                header = Message()
                header["Retry-After"] = "30"
                open_url.reset_mock()
                open_url.side_effect = [page(cursor="continue"), HTTPError("https://research.example",code,"later",header,None)]
                paused = self.collect(mobile)
                deadline = NOW + timedelta(seconds=30)
                self.assertEqual(deadline, paused.retry_at)
                open_url.reset_mock()
                open_url.side_effect = [page(),page()]
                blocked = self.collect(not mobile, now=deadline-timedelta(microseconds=1))
                self.assertFalse(blocked.complete)
                self.assertEqual(deadline,blocked.retry_at)
                open_url.assert_not_called()
                self.assertTrue(self.collect(not mobile, now=deadline).complete)
                self.assertTrue(self.collect(mobile, now=deadline).complete)
                sent = queries(open_url)
                self.assertNotIn("cursor", sent[0])
                self.assertEqual(["continue"], sent[1]["cursor"])

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_mobile_failure_cannot_overwrite_direct_or_final_mission_state(self, open_url, _):
        open_url.side_effect=[TimeoutError()]
        result=self.collect()
        self.assertFalse(result.complete)
        with closing(sqlite3.connect(self.path)) as db:
            state=read_direct_snapshots(db,as_of=NOW,sensors=(SENSOR,))[SENSOR]
            self.assertFalse(state.latest_available)
            self.assertIsNone(state.reason)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='attempts'").fetchone())
