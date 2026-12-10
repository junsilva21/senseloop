"""Low-rate authenticated admin probe and offline worker/probe log summary.

Measure GET /admin/ with Basic auth or an HTTPS administrator session.
The probe never opens SQLite or contacts Research.
"""
import argparse
import base64
from collections import Counter, defaultdict
from datetime import datetime, timezone
from getpass import getpass
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from http.client import HTTPException
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import statistics
import sys
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from worker_performance import PREFIX, VERSION, ms
from sensor_analysis.history import SENSORS

MAX_PAGE_BYTES = 8 * 1024 * 1024


def now():
    return datetime.now(timezone.utc)


def base_url(value):
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("Use a server origin only, without credentials, path, query or fragment.")
    # Validate port and never transmit Basic auth over public cleartext HTTP.
    _ = parts.port
    if parts.scheme == "http":
        try:
            local = ipaddress.ip_address(parts.hostname).is_loopback
        except ValueError:
            local = parts.hostname == "localhost"
        if not local:
            raise ValueError("Use HTTPS, or HTTP only on the local loopback interface.")
    return parts.geturl().rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def latency_stats(values):
    values = sorted(value for value in values if isinstance(value, (float, int))
                    and not isinstance(value, bool) and math.isfinite(value) and value >= 0)
    n = len(values)
    if not n:
        return {"samples": 0, "medianMs": None, "p95Ms": None, "maxMs": None}
    return {
        "samples": n, "medianMs": round(statistics.median(values), 3),
        "p95Ms": round(values[math.ceil(.95*n)-1], 3), "maxMs": round(values[-1], 3),
    }


class LoginTokenParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tokens = []

    def handle_starttag(self, tag, attributes):
        fields = dict(attributes)
        if tag == "input" and fields.get("name") == "csrfToken" and fields.get("value"):
            self.tokens.append(fields["value"])


def login_session(opener, origin, auth, timeout):
    if urlsplit(origin).scheme != "https":
        raise ValueError("Session authentication requires HTTPS.")
    login_url = origin + "/admin/login"
    try:
        with opener.open(Request(login_url, headers={"Accept": "text/html"}), timeout=timeout) as response:
            body = response.read(MAX_PAGE_BYTES + 1)
            if response.status != 200 or len(body) > MAX_PAGE_BYTES:
                raise ValueError("Administrator login form unavailable.")
        parser = LoginTokenParser()
        parser.feed(body.decode("utf-8"))
        if len(parser.tokens) != 1:
            raise ValueError("Administrator login form has no unambiguous CSRF token.")
        data = urlencode({"username": auth[0], "password": auth[1], "csrfToken": parser.tokens[0]})
        request = Request(login_url, data=data.encode(), headers={
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "text/html",
        })
        try:
            with opener.open(request, timeout=timeout) as response:
                status, location = response.status, response.headers.get("Location")
        except HTTPError as exc:
            with exc:
                status, location = exc.code, exc.headers.get("Location")
    except (OSError, HTTPException) as exc:
        raise ValueError("Administrator session authentication failed.") from exc
    if status != 303 or location != "/admin/sensors":
        raise ValueError("Administrator session login was rejected.")


def probe_one(opener, origin, auth, route, sensor, timeout):
    path = "/admin/" if route == "list" else "/admin/?" + urlencode({"sensor": sensor})
    request = Request(origin + path, headers={"Accept": "text/html", "Cache-Control": "no-cache"})
    if auth is not None:
        credential = base64.b64encode((auth[0] + ":" + auth[1]).encode("utf-8")).decode("ascii")
        request.add_unredirected_header("Authorization", "Basic " + credential)
    start, tick = now(), monotonic()
    status = None
    outcome = "network_error"
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            if status != 200:
                outcome = "http_error"
            else:
                payload = response.read(MAX_PAGE_BYTES + 1)
                if len(payload) > MAX_PAGE_BYTES:
                    outcome = "too_large"
                else:
                    try:
                        html = payload.decode("utf-8")
                        valid = "센서 현황" in html and (route == "list" or 'id="detail-title"' in html)
                        outcome = "ok" if valid else "invalid_page"
                    except UnicodeDecodeError:
                        outcome = "invalid_page"
    except HTTPError as exc:
        status, outcome = exc.code, "http_error"
        exc.close()
    except (TimeoutError, socket.timeout):
        outcome = "timeout"
    except URLError as exc:
        outcome = "timeout" if isinstance(exc.reason, TimeoutError) else "network_error"
    except (OSError, HTTPException):
        outcome = "network_error"
    return {
        "version": VERSION, "route": route, "sensor": sensor if route == "detail" else None,
        "startedAt": start.isoformat(), "finishedAt": now().isoformat(),
        "elapsedMs": ms(monotonic() - tick), "httpStatus": status, "outcome": outcome,
    }


def probe(origin, auth, output, *, sensor, rounds, interval, timeout, auth_mode="basic", opener=None):
    origin = base_url(origin)
    if sensor not in SENSORS or not 1 <= rounds <= 240 or not 10 <= interval <= 300 or not 1 <= timeout <= 30:
        raise ValueError("Invalid sensor, round count, interval or timeout.")
    # No redirects/proxy forwarding of admin credentials, TLS verification remains enabled.
    if auth_mode == "session":
        opener = opener or build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(CookieJar()))
        login_session(opener, origin, auth, timeout)
        auth = None
    else:
        opener = opener or build_opener(ProxyHandler({}), NoRedirect())
    samples = []
    probe_id = uuid4().hex
    for number in range(1, rounds + 1):
        started = monotonic()
        for route in ("list", "detail"):
            row = probe_one(opener, origin, auth, route, sensor, timeout)
            row.update(probeId=probe_id, round=number)
            output.write(json.dumps(row, ensure_ascii=True) + "\n")
            output.flush()
            samples.append(row)
            if row["httpStatus"] in (401, 403) or (
                    row["httpStatus"] is not None and 300 <= row["httpStatus"] < 400):
                # Bad credentials/redirect require operator correction, not repeated requests.
                return samples
        if number < rounds:
            sleep(max(0, interval - (monotonic() - started)))
    return samples


def read_worker_log(path):
    records = {}
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.startswith(PREFIX):
                continue
            try:
                row = json.loads(line[len(PREFIX):])
                if row["version"] != VERSION:
                    raise ValueError("Unsupported worker log version.")
                key = row["runId"], row["cycle"]
                if key in records and records[key] != row:
                    raise ValueError("Conflicting duplicate cycle.")
                records[key] = row
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"Invalid worker telemetry at line {line_number}.") from exc
    return list(records.values())


def read_admin_log(path):
    records = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if row["version"] != VERSION or row["route"] not in ("list", "detail"):
                    raise ValueError("Unsupported probe record.")
                records.append(row)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"Invalid admin probe at line {line_number}.") from exc
    return records


def span_start_intervals(cycles, mode, *, first_batch=False):
    """Monotonic offsets within a single worker process; never bridge a missing cycle."""
    offsets = []
    previous = None
    for cycle in cycles:
        phase = cycle[mode]
        selected = (phase["batches"][0] if phase.get("batches") else {}) if first_batch else phase
        if "startOffsetMs" in selected:
            offset = cycle["runElapsedMs"] + selected["startOffsetMs"]
            if previous is not None and cycle["cycle"] == previous[0] + 1:
                offsets.append(offset - previous[1])
            previous = cycle["cycle"], offset
        else:
            previous = None
    return offsets


def summarize_worker(records):
    grouped = defaultdict(list)
    for row in records:
        grouped[row["runId"]].append(row)
    summaries = []
    for run_id, rows in grouped.items():
        rows.sort(key=lambda row: row["cycle"])
        def stats(key):
            return latency_stats(row.get(key) for row in rows)
        # Only published, non-bootstrap samples approximate current operation.
        ble = [row["ble"] for row in rows]
        bootstrap = [item for item in ble if item["status"] == "published" and item["bootstrap"]]
        incremental = [item for item in ble if item["status"] == "published" and not item["bootstrap"]]
        per_sensor = defaultdict(list)
        for item in incremental:
            for sensor, count in item.get("replayedBySensor", {}).items():
                per_sensor[sensor].append(count)
        modes = {}
        for mode in ("direct", "mobile"):
            phases = [row[mode] for row in rows]
            batches = [batch for phase in phases for batch in phase.get("batches", [])]
            modes[mode] = {
                "statuses": dict(Counter(phase["status"] for phase in phases)),
                "phaseElapsed": latency_stats(phase.get("elapsedMs") for phase in phases),
                "phaseStartInterval": latency_stats(span_start_intervals(rows, mode)),
                "firstBatchStartInterval": latency_stats(span_start_intervals(rows, mode, first_batch=True)),
                "batchElapsed": latency_stats(batch.get("elapsedMs") for batch in batches),
                "batchStatuses": dict(Counter(batch["status"] for batch in batches)),
            }
        summaries.append({
            "runId": run_id, "cycles": len(rows),
            "firstCycle": rows[0]["cycle"], "lastCycle": rows[-1]["cycle"],
            "missingCyclesWithinRange": rows[-1]["cycle"] - rows[0]["cycle"] + 1 - len(rows),
            "targetIntervalSeconds": sorted({row["intervalSeconds"] for row in rows}),
            "statuses": dict(Counter(row["status"] for row in rows)),
            "cycleElapsed": stats("elapsedMs"), "cycleStartInterval": stats("cycleStartIntervalMs"),
            "overrun": stats("overrunMs"),
            "cyclesOverTarget": sum(row["overrunMs"] > 0 for row in rows),
            "ble": {
                "statuses": dict(Counter(item["status"] for item in ble)),
                "bootstrapElapsed": latency_stats(item["elapsedMs"] for item in bootstrap),
                "incrementalElapsed": latency_stats(item["elapsedMs"] for item in incremental),
                "incrementalCycleMaxObservedToPublish": latency_stats(
                    item.get("observedToPublishMaxMs") for item in incremental),
                "maxIncrementalReplayedInputsPerSensor": max(
                    (item["maxReplayedInputsPerSensor"] for item in incremental), default=None),
                "incrementalReplayedBySensor": {
                    sensor: {"cycles": len(counts), "maxInputs": max(counts, default=0)}
                    for sensor, counts in sorted(per_sensor.items())
                },
            },
            **modes,
        })
    return summaries


def span(row):
    if "startedAt" not in row or "finishedAt" not in row:
        return None
    start, end = (datetime.fromisoformat(row[key]) for key in ("startedAt", "finishedAt"))
    if start.utcoffset() is None or end.utcoffset() is None or end < start:
        return None
    return start, end


def overlaps(a, b):
    return a is not None and b is not None and a[0] <= b[1] and b[0] <= a[1]


def classify(row, workers, gaps):
    request = span(row)
    if request is None:
        return "unmatched"
    if any(overlaps(request, value) for value in workers):
        return "during_logged_cycle"
    if any(start <= request[0] <= request[1] <= end for start, end in gaps):
        return "between_logged_cycles"
    # Never call an uncovered time range "idle".
    return "unmatched"


def summarize_admin(samples, workers=()):
    intervals = [value for row in workers if (value := span(row)) is not None]
    groups = defaultdict(list)
    for row in workers:
        groups[row["runId"]].append(row)
    gaps = []
    for rows in groups.values():
        rows.sort(key=lambda row: row["cycle"])
        for before, after in zip(rows, rows[1:]):
            a, b = span(before), span(after)
            if a and b and after["cycle"] == before["cycle"] + 1 and a[1] <= b[0]:
                gaps.append((a[1], b[0]))
    result = {}
    for route in ("list", "detail"):
        selected = [row for row in samples if row["route"] == route]
        partitions = defaultdict(list)
        for row in selected:
            partitions[classify(row, intervals, gaps)].append(row)
        def stats(rows):
            return {
                "attempts": len(rows), "failures": sum(row["outcome"] != "ok" for row in rows),
                "outcomes": dict(Counter(row["outcome"] for row in rows)),
                "httpStatuses": dict(Counter(str(row["httpStatus"]) for row in rows)),
                "successfulResponse": latency_stats(row["elapsedMs"] for row in rows if row["outcome"] == "ok"),
            }
        result[route] = {"all": stats(selected), "byWorkerOverlap": {
            label: stats(partitions[label]) for label in (
                "during_logged_cycle", "between_logged_cycles", "unmatched")}}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    p = modes.add_parser("probe", help="Sample the existing admin GET endpoints, sequentially.")
    p.add_argument("--base-url", required=True)
    p.add_argument("--sensor", choices=SENSORS, default=SENSORS[0])
    p.add_argument("--rounds", type=int, default=80)
    p.add_argument("--interval-seconds", type=int, default=15)
    p.add_argument("--timeout-seconds", type=int, default=10)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--auth", choices=("basic", "session"), default="basic",
                   help="Use session after enabling administrator form login (HTTPS required).")
    p = modes.add_parser("summarize", help="Summarize locally saved logs, without contacting the server.")
    p.add_argument("--worker-log", type=Path)
    p.add_argument("--admin-log", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "probe":
            base_url(args.base_url)
            if not 1 <= args.rounds <= 240 or not 10 <= args.interval_seconds <= 300 or not 1 <= args.timeout_seconds <= 30:
                parser.error("rounds=1..240, interval=10..300 seconds, timeout=1..30 seconds.")
            username = os.environ.get("ADMIN_ID") or getpass("Admin ID: ")
            password = os.environ.get("ADMIN_PASSWORD") or getpass("Admin password: ")
            if not username or not password or (args.auth == "basic" and ":" in username):
                parser.error("A valid admin ID and password are required.")
            with args.output.open("x", encoding="utf-8") as output:
                samples = probe(args.base_url, (username, password), output,
                                sensor=args.sensor, rounds=args.rounds,
                                interval=args.interval_seconds, timeout=args.timeout_seconds,
                                auth_mode=args.auth)
            print(json.dumps({"admin": summarize_admin(samples)}, indent=2))
            return int(any(row["outcome"] != "ok" for row in samples))
        if args.worker_log is None and args.admin_log is None:
            parser.error("Provide at least one log.")
        workers = read_worker_log(args.worker_log) if args.worker_log else []
        samples = read_admin_log(args.admin_log) if args.admin_log else []
        result = {"workerRuns": summarize_worker(workers), "admin": summarize_admin(samples, workers)}
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Avoid printing arbitrary HTTP exception bodies or authorization headers.
        parser.exit(2, f"Performance tool failed: {type(exc).__name__}. Check inputs/log files.\n")


if __name__ == "__main__":
    raise SystemExit(main())
