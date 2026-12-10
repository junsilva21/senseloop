"""Verify telemetry independently of production services and credentials."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from benchmarks import operational_performance as perf
from direct_history_batch import DirectBatchResult
from direct_sync_worker import run_sync_cycle
from field_ble_quality_store import STORE_VERSION, refresh_field_ble_checkpoints
from worker_performance import CyclePerformance, PREFIX
import test_field_ble_isolation as fixture
from test_field_ble_quality import at, event


def telemetry(log):
    return [json.loads(line[len(PREFIX):]) for line in log.splitlines() if line.startswith(PREFIX)]


class WorkerPerformanceTest(unittest.TestCase):
    def setUp(self):
        self.f = fixture.FieldBleIsolationTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_refresh_reports_commit_time_and_dirty_sensor_archive_size(self):
        self.f.modify("UPDATE field_ble_meta SET version=?", (STORE_VERSION,))
        new = event("extra", 11)
        self.f.modify("INSERT INTO observations VALUES (?,?,?,?,?)",
                      ("s1", "extra", json.dumps(new), "ACTIVE_QUALIFIED", None))
        result = refresh_field_ble_checkpoints(self.f.path, as_of=at(20))
        self.assertTrue(result.published)
        self.assertFalse(result.bootstrap)
        self.assertEqual((1, 1, 4, 4), (result.imported_observations, result.rebuilt_sensors,
                         result.replayed_inputs, result.max_replayed_inputs_per_sensor))
        self.assertEqual((("sensor 01", 4),), result.replayed_by_sensor)
        self.assertEqual(at(11), result.oldest_imported_observed_at)
        self.assertEqual(at(11), result.newest_imported_observed_at)
        self.assertEqual(at(20), result.refreshed_at)
        self.assertIsNotNone(result.published_at)
        self.assertTrue(result.published_at.utcoffset() == timedelta(0))
        clean = refresh_field_ble_checkpoints(self.f.path, as_of=at(21))
        self.assertTrue(clean.published)
        self.assertEqual(0, clean.replayed_inputs)
        self.assertIsNone(clean.oldest_imported_observed_at)
        skipped = refresh_field_ble_checkpoints(self.f.path, as_of=at(19))
        self.assertFalse(skipped.published)
        self.assertIsNone(skipped.published_at)

    def test_two_real_worker_cycles_keep_existing_reports_and_log_both_modes(self):
        self.f.modify("UPDATE field_ble_meta SET version=?", (STORE_VERSION,))
        sleeps = []
        def add_observation(number):
            new = event(f"cycle-{number}", 11+number)
            self.f.modify("INSERT INTO observations VALUES (?,?,?,?,?)",
                          ("s1", new["eventId"], json.dumps(new), "ACTIVE_QUALIFIED", None))
        def after_cycle(delay):
            sleeps.append(delay)
            if len(sleeps) == 2:
                raise KeyboardInterrupt()
            self.f.clock += timedelta(minutes=5)
            add_observation(2)
        add_observation(1)
        with patch("direct_sync_worker.refresh_field_ble_checkpoints",
                   side_effect=lambda path: refresh_field_ble_checkpoints(path, as_of=self.f.clock)):
            _, reports, logs = self.f.cli(mobile=True, once=False, on_sleep=after_cycle)
        records = telemetry(logs)
        self.assertEqual(2, len(records))
        self.assertTrue(all(report["complete"] for report in reports))
        self.assertNotIn("test-key", logs)
        self.assertEqual([1, 2], [r["cycle"] for r in records])
        self.assertEqual(records[0]["runId"], records[1]["runId"])
        self.assertIsNone(records[0]["cycleStartIntervalMs"])
        self.assertGreaterEqual(records[1]["cycleStartIntervalMs"], 0)
        self.assertEqual([4, 5], [r["ble"]["maxReplayedInputsPerSensor"] for r in records])
        for record in records:
            self.assertEqual("published", record["ble"]["status"])
            self.assertEqual(1, record["ble"]["imported"])
            self.assertEqual("complete", record["direct"]["status"])
            self.assertEqual("complete", record["mobile"]["status"])
            self.assertGreaterEqual(record["direct"]["startOffsetMs"], record["ble"]["startOffsetMs"])
            self.assertGreaterEqual(record["mobile"]["startOffsetMs"], record["direct"]["startOffsetMs"])
            self.assertTrue(all(b["resultSensors"] == 34 for b in record["direct"]["batches"]))
            self.assertTrue(all(b["resultSensors"] == 34 for b in record["mobile"]["batches"]))
        summary = perf.summarize_worker(records)[0]
        self.assertEqual(1, summary["direct"]["firstBatchStartInterval"]["samples"])
        self.assertEqual(2, summary["ble"]["incrementalElapsed"]["samples"])
        self.assertEqual(5, summary["ble"]["maxIncrementalReplayedInputsPerSensor"])
        self.assertEqual({"sensor 01":{"cycles":2,"maxInputs":5}}, summary["ble"]["incrementalReplayedBySensor"])

    def test_ble_error_is_counted_without_blocking_research(self):
        before = self.f.ledger()
        code, _, logs = self.f.cli(mobile=True)
        self.assertEqual(0, code)
        record, = telemetry(logs)
        self.assertEqual("VERSION_MISMATCH", record["ble"]["status"])
        self.assertNotIn("publicationAt", record["ble"])
        self.assertEqual("complete", record["direct"]["status"])
        self.assertEqual("complete", record["mobile"]["status"])
        self.assertEqual(before, self.f.ledger())

    def test_rate_limit_records_mobile_deferred_not_faked_timing(self):
        from time import monotonic
        t = monotonic()
        metrics = CyclePerformance("test", 1, 300, True, started_tick=t,
                                   run_start_tick=t, previous_tick=None)
        batch = DirectBatchResult((), ("sensor 01",), at(30))
        with patch("direct_sync_worker.collect_direct_batch", return_value=batch), \
                patch("direct_sync_worker.collect_mobile_batch") as mobile:
            reports = run_sync_cycle(self.f.path, Mock(), timedelta(minutes=5),
                                     clock=lambda: at(20), telemetry=metrics)
        mobile.assert_not_called()
        self.assertFalse(reports[0]["complete"])
        self.assertEqual("rate_limited", metrics.data["direct"]["status"])
        self.assertEqual("deferred_by_direct", metrics.data["mobile"]["status"])
        self.assertNotIn("startedAt", metrics.data["mobile"])


class ProbeAndSummaryTest(unittest.TestCase):
    def fake_response(self, text, status=200):
        response = Mock()
        response.status = status
        response.read.return_value = text.encode("utf-8")
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_probe_only_admin_get_and_never_records_credentials_or_body(self):
        opener = Mock()
        opener.open.side_effect = [
            self.fake_response("센서 현황 private-secret-body"),
            self.fake_response('센서 현황 <h2 id="detail-title">sensor 01</h2>'),
        ]
        output = io.StringIO()
        samples = perf.probe("http://127.0.0.1:8000", ("test-user", "test-password"), output,
                             sensor="sensor 01", rounds=1, interval=15, timeout=10, opener=opener)
        self.assertEqual(["ok", "ok"], [s["outcome"] for s in samples])
        urls = [call.args[0].full_url for call in opener.open.call_args_list]
        self.assertEqual(["http://127.0.0.1:8000/admin/",
                          "http://127.0.0.1:8000/admin/?sensor=sensor+01"], urls)
        self.assertTrue(all(call.args[0].get_method() == "GET" for call in opener.open.call_args_list))
        for secret in ("test-user", "test-password", "private-secret-body", "Authorization"):
            self.assertNotIn(secret, output.getvalue())

    def test_session_probe_logs_in_over_https_and_never_uses_basic_header(self):
        opener = Mock()
        login = self.fake_response("", 303)
        login.headers = {"Location": "/admin/sensors"}
        opener.open.side_effect = [
            self.fake_response('<input name="csrfToken" value="temporary-token">'),
            login,
            self.fake_response("센서 현황"),
            self.fake_response('센서 현황 <h2 id="detail-title">sample</h2>'),
        ]
        output = io.StringIO()
        samples = perf.probe("https://example.org", ("operator", "secret"), output, auth_mode="session",
                             sensor="sensor 01", rounds=1, interval=15, timeout=10, opener=opener)
        self.assertEqual(["ok", "ok"], [row["outcome"] for row in samples])
        requests = [item.args[0] for item in opener.open.call_args_list]
        self.assertEqual(["GET", "POST", "GET", "GET"], [request.get_method() for request in requests])
        self.assertTrue(all(not request.has_header("Authorization") for request in requests))
        self.assertNotIn("temporary-token", output.getvalue())
        self.assertNotIn("secret", output.getvalue())
        with self.assertRaisesRegex(ValueError, "requires HTTPS"):
            perf.probe("http://127.0.0.1", ("operator", "secret"), io.StringIO(), auth_mode="session",
                       sensor="sensor 01", rounds=1, interval=15, timeout=10, opener=opener)

    def test_invalid_auth_stops_and_timeout_is_recorded(self):
        opener = Mock()
        opener.open.side_effect = HTTPError("http://127.0.0.1/admin/", 401, "Unauthorized", {}, None)
        output = io.StringIO()
        rows = perf.probe("http://127.0.0.1", ("a", "b"), output,
                          sensor="sensor 01", rounds=2, interval=15, timeout=1, opener=opener)
        self.assertEqual(1, len(rows))
        self.assertEqual(401, rows[0]["httpStatus"])
        opener.open.side_effect = URLError(TimeoutError())
        self.assertEqual("timeout", perf.probe_one(opener, "http://127.0.0.1",
                                                  ("a","b"), "list", "sensor 01", 1)["outcome"])

    def test_url_rules_and_invalid_200_page(self):
        for url in ("http://example.org", "https://a:b@example.org", "https://example.org/admin/",
                    "https://example.org/?x=1", "ftp://example.org"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                perf.base_url(url)
        self.assertEqual("http://[::1]:8000", perf.base_url("http://[::1]:8000/"))
        self.assertEqual("https://example.org", perf.base_url("https://example.org/"))
        opener = Mock()
        opener.open.return_value = self.fake_response("not an admin page")
        self.assertEqual("invalid_page", perf.probe_one(opener, "http://127.0.0.1",
                                                      ("a","b"), "detail", "sensor 01", 1)["outcome"])
        self.assertIsNone(perf.NoRedirect().redirect_request(None, None, 302, None, None, "https://other"))

    def test_stats_overlap_and_missing_cycles(self):
        def stamp(seconds):
            return (datetime(2026,12,10,tzinfo=timezone.utc)+timedelta(seconds=seconds)).isoformat()
        def worker(index,start,end):
            return {"runId":"w", "cycle":index, "startedAt":stamp(start), "finishedAt":stamp(end)}
        def admin(start,end,elapsed,outcome="ok"):
            return {"route":"list", "startedAt":stamp(start), "finishedAt":stamp(end),
                    "elapsedMs":elapsed,"outcome":outcome,"httpStatus":200 if outcome=="ok" else 503}
        w = [worker(1,10,20), worker(2,30,40),worker(4,50,60)]
        rows = [admin(12,13,100), admin(22,23,50), admin(45,46,500,"http_error"), admin(65,66,30)]
        result = perf.summarize_admin(rows,w)["list"]
        self.assertEqual(4,result["all"]["attempts"])
        self.assertEqual(1,result["all"]["failures"])
        self.assertEqual(50,result["all"]["successfulResponse"]["medianMs"])
        self.assertEqual(100,result["all"]["successfulResponse"]["p95Ms"])
        self.assertEqual(1,result["byWorkerOverlap"]["during_logged_cycle"]["attempts"])
        self.assertEqual(1,result["byWorkerOverlap"]["between_logged_cycles"]["attempts"])
        self.assertEqual(2,result["byWorkerOverlap"]["unmatched"]["attempts"])
        self.assertIsNone(perf.latency_stats([])["p95Ms"])

    def test_summary_log_dedup_and_restart_boundaries(self):
        phase = {"status":"complete","batches":[],"startOffsetMs":40}
        def row(run,cycle,offset):
            return {"version":1,"runId":run,"cycle":cycle,"runElapsedMs":offset,
                    "intervalSeconds":300,"status":"complete","elapsedMs":500,"overrunMs":0,
                    "cycleStartIntervalMs":None,"ble":{"status":"database_busy"},
                    "direct":phase,"mobile":{"status":"disabled","batches":[]}}
        a,b,c,d = row("one",1,0),row("one",2,300000),row("one",4,900000),row("two",1,0)
        self.assertEqual([300000],perf.span_start_intervals([a,b,c],"direct"))
        with TemporaryDirectory() as folder:
            log = Path(folder)/"worker.log"
            log.write_text("old log\n" + "".join(PREFIX+json.dumps(r)+"\n" for r in (a,a,b,c,d)),encoding="utf-8")
            parsed = perf.read_worker_log(log)
            self.assertEqual(4,len(parsed))
            summaries = perf.summarize_worker(parsed)
            self.assertEqual(2,len(summaries))
            self.assertEqual(1,summaries[0]["missingCyclesWithinRange"])
            self.assertEqual(1,summaries[0]["direct"]["phaseStartInterval"]["samples"])
            self.assertEqual(0,summaries[1]["direct"]["phaseStartInterval"]["samples"])
            log.write_text(PREFIX+"bad json\n",encoding="utf-8")
            with self.assertRaises(ValueError):
                perf.read_worker_log(log)


if __name__ == "__main__":
    unittest.main()
