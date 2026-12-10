import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, sentinel

from direct_history_batch import DirectBatchResult
from direct_sync_worker import run_cycle, run_sync_cycle


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
INTERVAL = timedelta(minutes=5)
COMPLETE = DirectBatchResult((), ())
WAITING = ("sensor 01",)


class DirectSyncWorkerTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"

    def run_worker(self, now=NOW):
        return run_cycle(self.path, sentinel.client, INTERVAL, clock=lambda: now)

    @patch("direct_sync_worker.collect_direct_batch", return_value=COMPLETE)
    def test_bootstrap_covers_rolling_day_and_yesterday_prefix_then_continues(self, collect):
        reports = self.run_worker()
        windows = [(call.kwargs["start"], call.kwargs["end"]) for call in collect.call_args_list]
        prefix_start = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
        self.assertEqual([(NOW - timedelta(days=1), NOW),
                          (prefix_start, NOW - timedelta(days=1))], windows)
        self.assertTrue(all(report["complete"] for report in reports))
        self.assertEqual([], self.run_worker())
        collect.reset_mock()
        self.run_worker(NOW + INTERVAL)
        self.assertEqual(NOW, collect.call_args.kwargs["start"])
        self.assertEqual(NOW + INTERVAL, collect.call_args.kwargs["end"])

    @patch("direct_sync_worker.collect_direct_batch")
    def test_rate_limit_stops_cycle_and_retry_preserves_window(self, collect):
        retry_at = NOW + timedelta(minutes=1)
        collect.side_effect = [DirectBatchResult((), WAITING, retry_at), COMPLETE, COMPLETE]
        reports = self.run_worker()
        self.assertEqual(1, len(reports))
        self.assertFalse(reports[0]["complete"])
        self.assertEqual(retry_at.isoformat(), reports[0]["retryAt"])
        first = collect.call_args.kwargs
        resumed = self.run_worker(retry_at)
        self.assertTrue(all(report["complete"] for report in resumed))
        self.assertEqual(first["start"], collect.call_args_list[1].kwargs["start"])
        self.assertEqual(first["end"], collect.call_args_list[1].kwargs["end"])

    @patch("direct_sync_worker.collect_mobile_batch", return_value=COMPLETE)
    @patch("direct_sync_worker.collect_direct_batch", return_value=COMPLETE)
    def test_mobile_bootstrap_uses_own_jobs_after_direct_is_already_complete(self, direct, mobile):
        self.run_worker()
        direct.reset_mock()
        reports = run_sync_cycle(self.path, sentinel.client, INTERVAL, clock=lambda: NOW)
        direct.assert_not_called()
        self.assertEqual(["mobile"], [item["mode"] for item in reports])
        mobile.assert_called_once()
        self.assertIs(sentinel.client, mobile.call_args.args[1])
        self.assertEqual(NOW - timedelta(days=1), mobile.call_args.kwargs["start"])
        self.assertEqual(NOW, mobile.call_args.kwargs["end"])
        next_reports = run_sync_cycle(
            self.path, sentinel.client, INTERVAL, clock=lambda: NOW + INTERVAL,
        )
        self.assertEqual(["direct","mobile"], [item["mode"] for item in next_reports])
        self.assertIs(direct.call_args.args[1], mobile.call_args.args[1])
        self.assertEqual(NOW, mobile.call_args.kwargs["start"])

    @patch("direct_sync_worker.collect_mobile_batch", return_value=COMPLETE)
    @patch("direct_sync_worker.collect_direct_batch")
    def test_direct_rate_limit_defers_mobile_for_entire_cycle(self, direct, mobile):
        direct.return_value = DirectBatchResult((), WAITING, NOW+timedelta(seconds=30))
        reports = run_sync_cycle(self.path, sentinel.client, INTERVAL, clock=lambda: NOW)
        self.assertEqual(["direct"], [item["mode"] for item in reports])
        mobile.assert_not_called()
