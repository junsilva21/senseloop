"""Aggregate-only worker telemetry. No database writes or Research requests."""
import json
import sys
from datetime import datetime, timezone
from time import monotonic

PREFIX = "SenseLoop perf "
VERSION = 1


def utc_now():
    return datetime.now(timezone.utc)


def ms(seconds):
    return round(seconds * 1000, 3)


class CyclePerformance:
    def __init__(self, run_id, sequence, interval_seconds, include_mobile,
                 *, started_tick, run_start_tick, previous_tick):
        self.started_tick = started_tick
        self.data = {
            "version": VERSION, "runId": run_id, "cycle": sequence,
            "startedAt": utc_now().isoformat(),
            "runElapsedMs": ms(started_tick - run_start_tick),
            "intervalSeconds": interval_seconds,
            "cycleStartIntervalMs": ms(started_tick - previous_tick) if previous_tick is not None else None,
            "ble": {"status": "not_run"},
            "direct": {"status": "not_run", "batches": []},
            "mobile": {"status": "not_run" if include_mobile else "disabled", "batches": []},
        }

    def start_span(self):
        return utc_now(), monotonic()

    def finish_span(self, token):
        wall, tick = token
        end = monotonic()
        return {
            "startedAt": wall.isoformat(), "finishedAt": utc_now().isoformat(),
            "startOffsetMs": ms(tick - self.started_tick), "elapsedMs": ms(end - tick),
        }

    def finish_ble(self, token, *, result=None, error=None):
        span = self.finish_span(token)
        if error is not None:
            span.update(status=error)
        elif result is None:
            span.update(status="error")
        else:
            span.update(
                status=("published" if result.published else "concurrent_skip" if result.concurrent_refresh
                        else "no_source" if result.refreshed_at is None else "clock_skip"),
                cutoffAt=result.refreshed_at.isoformat() if result.refreshed_at else None,
                imported=result.imported_observations, rebuiltSensors=result.rebuilt_sensors,
                bootstrap=result.bootstrap, replayedInputs=result.replayed_inputs,
                maxReplayedInputsPerSensor=result.max_replayed_inputs_per_sensor,
                replayedBySensor=dict(result.replayed_by_sensor),
                publicationAt=result.published_at.isoformat() if result.published_at else None,
            )
            # Device observation -> committed summary time, NOT server receipt/commit latency.
            # Old bootstrap/late uploaded evidence can make this value very large.
            if result.published_at and result.oldest_imported_observed_at and result.newest_imported_observed_at:
                oldest = (result.published_at - result.oldest_imported_observed_at).total_seconds()
                newest = (result.published_at - result.newest_imported_observed_at).total_seconds()
                span["observedToPublishMinMs"] = ms(newest) if newest >= 0 else None
                span["observedToPublishMaxMs"] = ms(oldest) if newest >= 0 else None
            else:
                span.update(observedToPublishMinMs=None, observedToPublishMaxMs=None)
        self.data["ble"] = span

    def collect_mode(self, mode, collect):
        token = self.start_span()
        status = "error"
        try:
            reports = collect()
            status = ("no_jobs" if not reports else "complete" if all(r["complete"] for r in reports)
                      else "connection_failed" if any("HISTORY_CONNECTION_FAILED" in r["failureReasons"].values()
                                                      for r in reports)
                      else "access_denied" if any(e in ("HTTP 401", "HTTP 403")
                                                for r in reports for e in r["failureReasons"].values())
                      else "rate_limited" if any(r["retryAt"] is not None for r in reports)
                      else "incomplete")
            return reports
        finally:
            self.data[mode].update(self.finish_span(token), status=status)

    def collect_batch(self, mode, start_at, end_at, collect):
        token = self.start_span()
        report = {"windowStart": start_at, "windowEnd": end_at, "status": "error"}
        try:
            result = collect()
            report.update(
                status=("complete" if result.complete else "connection_failed"
                        if any(r.error == "HISTORY_CONNECTION_FAILED" for r in result.results)
                        else "access_denied" if any(r.error in ("HTTP 401", "HTTP 403") for r in result.results)
                        else "rate_limited" if result.retry_at else "incomplete"),
                resultSensors=len(result.results),
                failedSensors=sum(not item.complete for item in result.results),
                deferredSensors=len(result.deferred_sensors),
                retryAt=result.retry_at.isoformat() if result.retry_at else None,
            )
            return result
        finally:
            report.update(self.finish_span(token))
            self.data[mode]["batches"].append(report)

    def finish(self, status):
        elapsed = monotonic() - self.started_tick
        self.data.update(
            status=status, finishedAt=utc_now().isoformat(), elapsedMs=ms(elapsed),
            overrunMs=ms(max(0, elapsed - self.data["intervalSeconds"])),
        )
        # Existing stdout is machine-readable collection output; keep telemetry separate.
        print(PREFIX + json.dumps(self.data, ensure_ascii=True, separators=(",", ":")),
              file=sys.stderr, flush=True)
