import io
import json
import sqlite3
from contextlib import closing
import unittest
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, sentinel

from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from history_client import HistoryClient
from sensor_read_model import read_direct_snapshots
from direct_history_batch import DirectBatchResult
from direct_sync_worker import run_cycle, run_sync_cycle


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
INTERVAL = timedelta(hours=1)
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
    def test_bootstrap_single_week_then_hourly_increments(self, collect):
        reports = self.run_worker()
        windows = [(call.kwargs["start"], call.kwargs["end"]) for call in collect.call_args_list]
        self.assertEqual([(NOW - timedelta(days=7), NOW)], windows)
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
        self.assertEqual(NOW - timedelta(days=7), mobile.call_args.kwargs["start"])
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

    @patch("history_client.urlopen", side_effect=TimeoutError())
    def test_unreachable_host_stops_after_one_call_and_defers_mobile_on_restart(self, request):
        from history_client import HistoryClient
        from worker_performance import CyclePerformance
        client = HistoryClient("https://research.example", "test-key")
        metrics = CyclePerformance("test", 1, 3600, True, started_tick=0, run_start_tick=0, previous_tick=None)
        first = run_sync_cycle(self.path, client, INTERVAL, clock=lambda: NOW, telemetry=metrics)
        self.assertEqual("connection_failed", metrics.data["direct"]["status"])
        self.assertEqual("deferred_by_direct", metrics.data["mobile"]["status"])
        self.assertEqual(33, len(first[0]["deferredSensors"]))
        again = run_sync_cycle(self.path, HistoryClient("https://research.example", "test-key"),
                               INTERVAL, clock=lambda: NOW + timedelta(minutes=59))
        self.assertEqual(first[0]["retryAt"], again[0]["retryAt"])
        request.assert_called_once()

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_shared_failures_stop_both_modes_and_survive_restart(self, request, _):
        from worker_performance import CyclePerformance

        for code in (500, 502, 504, None):
            with self.subTest(code=code):
                path = self.path.with_name(f"outage-{code}.sqlite3")
                request.reset_mock()
                headers = {"Retry-After": "7200"} if code == 502 else {}
                request.side_effect = (HTTPError("https://research.example", code, "error", headers, None)
                                       if code else IncompleteRead(b'{"rows":['))
                client = HistoryClient("https://research.example", "test-key")
                metrics = CyclePerformance("test", 1, 3600, True, started_tick=0, run_start_tick=0, previous_tick=None)
                report, = run_sync_cycle(path, client, INTERVAL, clock=lambda: NOW, telemetry=metrics)
                self.assertEqual(["sensor 01"], report["failedSensors"])
                self.assertEqual(33, len(report["deferredSensors"]))
                until = NOW + (2 * INTERVAL if code == 502 else INTERVAL)
                self.assertEqual(until.isoformat(), report["retryAt"])
                expected = "service_unavailable" if code else "connection_failed"
                self.assertEqual(expected, metrics.data["direct"]["status"])
                self.assertEqual("deferred_by_direct", metrics.data["mobile"]["status"])
                run_sync_cycle(path, HistoryClient("https://research.example", "test-key"),
                               INTERVAL, clock=lambda: until - timedelta(seconds=1))
                request.assert_called_once()

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_denied_key_stops_both_modes_and_survives_restart(self, request, _):
        for code, retry_header, delay in ((401, "10", 3600), (403, "7200", 7200)):
            with self.subTest(code=code):
                path = self.path.with_name(f"{code}.db")
                request.reset_mock()
                request.side_effect = HTTPError("https://research.example", code, "Denied",
                                                {"Retry-After": retry_header}, None)
                def run(stamp):
                    return run_sync_cycle(path, HistoryClient("https://research.example", "test-key"),
                                          INTERVAL, clock=lambda: stamp)
                first, = run(NOW)
                self.assertEqual({"sensor 01": f"HTTP {code}"}, first["failureReasons"])
                self.assertEqual(33, len(first["deferredSensors"]))
                until = NOW + timedelta(seconds=delay)
                self.assertEqual(until.isoformat(), first["retryAt"])
                run(until - timedelta(seconds=1))
                request.assert_called_once()
                run(until)
                self.assertEqual(2, request.call_count)

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_outage_defers_only_unchecked_direct_coverage_until_resumed(self, request, _):
        def success(req, timeout):
            q = parse_qs(urlsplit(req.full_url).query)
            sensor = q["sensor"][0]
            age = 600 if sensor == "sensor 03" else 10
            end = datetime.fromisoformat(q["end"][0])
            return io.BytesIO(json.dumps({"rows": [{"sensor": sensor, "mode": "direct",
                "timestamp": end.timestamp() - age, "temp": 22, "co2": 501}]}).encode())
        def run(stamp):
            return run_cycle(self.path, HistoryClient("https://research.example", "key"),
                             INTERVAL, clock=lambda: stamp)
        def read(stamp):
            with closing(sqlite3.connect(self.path)) as db:
                return read_direct_snapshots(db, as_of=stamp)
        request.side_effect = success
        self.assertTrue(run(NOW)[0]["complete"])
        old = read(NOW)
        self.assertEqual("LOW", old["sensor 02"].need_level)
        self.assertIsNotNone(old["sensor 03"].reason)
        request.reset_mock()
        request.side_effect = TimeoutError()
        report, = run(NOW + INTERVAL)
        request.assert_called_once()
        self.assertEqual(33, len(report["deferredSensors"]))
        outage = read(NOW + INTERVAL)
        self.assertEqual("HISTORY_CONNECTION_FAILED", outage["sensor 01"].unavailable_reason)
        self.assertEqual(old, read(NOW))
        for sensor in report["deferredSensors"]:
            self.assertFalse(outage[sensor].latest_available)
            self.assertEqual("HISTORY_DEFERRED", outage[sensor].unavailable_reason)
            self.assertIsNone(outage[sensor].failed_at)
            self.assertEqual(old[sensor].checked_at, outage[sensor].checked_at)
            self.assertEqual(old[sensor].reason, outage[sensor].reason)
        self.assertIsNone(outage["sensor 02"].need_level)
        request.side_effect = success
        self.assertTrue(all(r["complete"] for r in run(NOW + 2*INTERVAL)))
        self.assertTrue(all(s.latest_available for s in read(NOW + 2*INTERVAL).values()))

    @patch("history_client.sleep")
    @patch("history_client.urlopen")
    def test_mobile_rejection_does_not_invalidate_completed_direct(self, request, _):
        def reject_mobile(req, timeout):
            if parse_qs(urlsplit(req.full_url).query)["mode"] == ["mobile"]:
                raise HTTPError(req.full_url, 403, "Denied", {}, None)
            return io.BytesIO(b'{"rows":[]}')
        request.side_effect = reject_mobile
        direct, mobile = run_sync_cycle(self.path, HistoryClient("https://research.example", "key"),
                                        INTERVAL, clock=lambda: NOW)
        self.assertTrue(direct["complete"])
        self.assertEqual({"sensor 01": "HTTP 403"}, mobile["failureReasons"])
        self.assertEqual(35, request.call_count)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertTrue(all(s.latest_available for s in read_direct_snapshots(db, as_of=NOW).values()))

    @patch("direct_sync_worker.collect_direct_batch", return_value=COMPLETE)
    def test_existing_outage_coalesces_only_adjacent_jobs_without_saved_pages(self, collect):
        self.run_worker()
        collect.reset_mock()
        step = timedelta(minutes=5)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE direct_history_windows (window_key PRIMARY KEY, end_at, checked_at)")
            db.execute("CREATE TABLE history_sync_pages (window_key, next_cursor)")
            for i in range(1, 8):
                left, right = NOW + (i-1)*step, NOW + i*step
                key = json.dumps(["direct-analysis-v1", "sensor 01", left.isoformat(), right.isoformat()])
                db.execute("INSERT INTO direct_sync_jobs (start_at,end_at) VALUES (?,?)",
                           (left.isoformat(timespec="microseconds"), right.isoformat(timespec="microseconds")))
                db.execute("INSERT INTO direct_history_windows VALUES (?,?,NULL)", (key, right.isoformat()))
                if i == 3:
                    db.execute("INSERT INTO history_sync_pages VALUES (?,?)", (key, "resume"))
        self.run_worker(NOW + INTERVAL)
        self.run_worker(NOW + INTERVAL)
        windows = sorted((c.kwargs["start"], c.kwargs["end"]) for c in collect.call_args_list)
        self.assertEqual([(NOW, NOW+2*step), (NOW+2*step, NOW+3*step),
                          (NOW+3*step, NOW+INTERVAL)], windows)

    @patch("direct_sync_worker.collect_direct_batch", return_value=COMPLETE)
    def test_long_outage_splits_at_seven_days_without_overlapping_completed_data(self, collect):
        self.run_worker()
        collect.reset_mock()
        for _ in range(3):
            self.run_worker(NOW + timedelta(days=9))
        self.assertEqual([(NOW, NOW+timedelta(days=7)),
                          (NOW+timedelta(days=7), NOW+timedelta(days=9))],
                         [(c.kwargs["start"], c.kwargs["end"]) for c in collect.call_args_list])
