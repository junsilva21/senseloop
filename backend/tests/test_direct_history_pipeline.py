import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from direct_history_pipeline import collect_direct_window
from direct_status import DirectReason
from history_client import HistoryClient


NOW = datetime(2026, 12, 4, 8, tzinfo=timezone.utc)


def reading(at, **fields):
    return {
        "sensor": "sensor 01",
        "mode": "direct",
        "timestamp": at.timestamp(),
        "temp": 20,
        "co2": 500,
        **fields,
    }


def http_page(rows, cursor=None):
    return BytesIO(json.dumps({"rows": rows, "next_cursor": cursor}).encode("utf-8"))


class DirectHistoryPipelineTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "pipeline.sqlite3"
        self.client = HistoryClient("https://research.example", "test-key")

    def collect(self, end=NOW, now=NOW, *, start=None):
        return collect_direct_window(
            self.db, self.client, sensor="sensor 01",
            start=start if start is not None else end - timedelta(hours=1),
            end=end, clock=lambda: now,
        )

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_pages_flow_through_preprocessing_to_direct_status(self, open_url, _):
        t = NOW - timedelta(minutes=8)
        open_url.side_effect = [
            http_page([reading(NOW - timedelta(minutes=30))], "page-2"),
            http_page([
                reading(t),
                reading(NOW - timedelta(minutes=1), mode="mobile"),
                reading(NOW - timedelta(minutes=1), sensor="sensor 02"),
                reading(NOW - timedelta(minutes=1), timestamp="bad"),
                reading(NOW),
            ]),
        ]
        result = self.collect()
        self.assertEqual(DirectReason.DELAYED, result.status.reason)
        self.assertEqual("MEDIUM", result.status.recheck_need)
        self.assertEqual(t, result.last_direct_at)
        self.assertTrue(result.complete)
        self.assertTrue(result.status.latest_available)

        # Reading a completed window does not contact the API or move its evaluation time.
        self.assertEqual(result, self.collect(now=NOW + timedelta(hours=1)))
        self.assertEqual(2, open_url.call_count)
        query = parse_qs(urlsplit(open_url.call_args.args[0].full_url).query)
        self.assertEqual(["page-2"], query["cursor"])

        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(2, db.execute("SELECT count(*) FROM history_sync_pages").fetchone()[0])
            self.assertEqual(6, db.execute("SELECT count(*) FROM direct_history_assessments").fetchone()[0])
            self.assertEqual(1, db.execute(
                "SELECT count(*) FROM direct_history_assessments WHERE input_errors LIKE ?",
                ("%INVALID_TIMESTAMP%",),
            ).fetchone()[0])

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_timeout_keeps_previous_reason_and_resume_recovers(self, open_url, _):
        end = NOW + timedelta(minutes=1)
        open_url.side_effect = [
            http_page([reading(NOW - timedelta(minutes=8))]),
            http_page([reading(end - timedelta(minutes=2))], "resume-here"),
            TimeoutError(),
            http_page([]),
        ]
        previous = self.collect()
        paused = self.collect(end=end, now=end)
        self.assertFalse(paused.complete)
        self.assertFalse(paused.status.latest_available)
        self.assertEqual(previous.status.reason, paused.status.reason)
        self.assertEqual(previous.checked_at, paused.checked_at)
        self.assertEqual(previous.last_direct_at, paused.last_direct_at)

        resumed = self.collect(end=end, now=end)
        self.assertTrue(resumed.complete)
        self.assertIsNone(resumed.status.reason)
        self.assertEqual("LOW", resumed.status.recheck_need)
        query = parse_qs(urlsplit(open_url.call_args.args[0].full_url).query)
        self.assertEqual(["resume-here"], query["cursor"])

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_retransmitted_future_record_stays_excluded(self, open_url, _):
        future = reading(NOW + timedelta(seconds=60))
        later = NOW + timedelta(minutes=3)
        open_url.side_effect = [http_page([future]), http_page([future])]
        self.assertIsNone(self.collect().last_direct_at)
        result = self.collect(end=later, now=later)
        self.assertTrue(result.complete)
        self.assertIsNone(result.last_direct_at)
        self.assertIsNone(result.status.recheck_need)
        with closing(sqlite3.connect(self.db)) as db:
            saved = db.execute(
                "SELECT evaluated_at, input_errors FROM direct_history_assessments",
            ).fetchall()
        self.assertEqual([(NOW.isoformat(), '["FUTURE_TIMESTAMP"]')], saved)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_completed_empty_windows_age_last_measurement_at_exact_boundaries(self, open_url, _):
        minute = timedelta(minutes=1)
        recovered_at = NOW + timedelta(hours=1, seconds=20)
        open_url.side_effect = (
            [http_page([reading(NOW)])] + [http_page([]) for _ in range(4)]
            + [http_page([reading(recovered_at)])]
        )
        seed = self.collect(NOW + minute, NOW + minute)
        self.assertEqual("LOW", seed.status.recheck_need)
        boundaries = (
            (4 * minute, None),
            (5 * minute, DirectReason.DELAYED),
            (60 * minute - timedelta(microseconds=1), DirectReason.DELAYED),
            (60 * minute, DirectReason.STALE),
        )
        start = NOW + minute
        for elapsed, expected in boundaries:
            with self.subTest(elapsed=elapsed):
                end = NOW + elapsed
                result = self.collect(end, end, start=start)
                self.assertTrue(result.status.latest_available)
                self.assertEqual(expected, result.status.reason)
                self.assertEqual(NOW, result.last_direct_at)
                self.assertEqual(elapsed, result.status.age)
                calls = open_url.call_count
                self.assertEqual(result, self.collect(end, end + minute, start=start))
                self.assertEqual(calls, open_url.call_count)
                start = end
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual((None, DirectReason.STALE.value), db.execute(
                "SELECT last_direct_at, reason FROM direct_history_windows WHERE end_at=?",
                (end.isoformat(),),
            ).fetchone())
        recovered = self.collect(end + minute, end + minute, start=end)
        self.assertEqual(recovered_at, recovered.last_direct_at)
        self.assertIsNone(recovered.status.reason)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_scheduled_reboot_gap_uses_coverage_end_even_if_collection_finishes_late(self, open_url, _):
        kst = timezone(timedelta(hours=9))
        reboot_at = datetime(2026, 12, 4, 7, tzinfo=kst)
        last_measurement = reboot_at - timedelta(seconds=10)
        first_end = reboot_at + timedelta(minutes=3)
        checked_at = reboot_at + timedelta(minutes=12)
        open_url.side_effect = [http_page([reading(last_measurement)]), http_page([])]

        result = self.collect(first_end, checked_at)
        self.assertIsNone(result.status.reason)
        self.assertEqual(timedelta(minutes=3, seconds=10), result.status.age)
        self.assertEqual(checked_at, result.checked_at)
        self.assertEqual(result, self.collect(first_end, checked_at + timedelta(minutes=1)))
        self.assertEqual(1, open_url.call_count)

        longer_gap = self.collect(reboot_at + timedelta(minutes=5), checked_at, start=first_end)
        self.assertEqual(DirectReason.DELAYED, longer_gap.status.reason)
        self.assertEqual(timedelta(minutes=5, seconds=10), longer_gap.status.age)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_incomplete_history_does_not_bridge_the_gap_to_an_earlier_measurement(self, open_url, _):
        minute = timedelta(minutes=1)
        first_end = NOW + minute
        resume_at = NOW + timedelta(hours=1)
        last = resume_at + minute
        open_url.side_effect = [
            http_page([reading(NOW)]), http_page([], "next"),
            TimeoutError(), http_page([]), http_page([]), http_page([]),
        ]
        self.collect(first_end, first_end)
        missing = self.collect(resume_at, resume_at, start=first_end)
        self.assertFalse(missing.status.latest_available)
        self.assertIsNone(missing.status.reason)
        later = self.collect(last, last, start=resume_at)
        self.assertTrue(later.complete)
        self.assertIsNone(later.status.reason)
        self.assertIsNone(later.last_direct_at)

        # After the missing pages arrive, a new window has continuous coverage.
        self.collect(resume_at, last, start=first_end)
        latest = self.collect(last + minute, last + minute, start=last)
        self.assertEqual(DirectReason.STALE, latest.status.reason)
        self.assertEqual(NOW, latest.last_direct_at)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_failed_assessment_storage_rolls_back_the_page_and_cursor(self, open_url, _):
        first_end = NOW - timedelta(minutes=1)
        open_url.side_effect = [http_page([]), http_page([reading(first_end)], "uncommitted")]
        self.collect(end=first_end)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""
                CREATE TRIGGER fail_assessment
                BEFORE INSERT ON direct_history_assessments
                BEGIN
                    SELECT RAISE(ABORT, 'test failure');
                END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual([(None,)], db.execute(
                "SELECT next_cursor FROM history_sync_pages",
            ).fetchall())
