"""PR25-compatible local benchmark using temporary SQLite only.

Run from backend: python -m benchmarks.field_ble_checkpoint
Optional benchmark dependency: httpx (FastAPI TestClient).
Never uses the production DB or calls Research over the network.
"""
import base64
import json
import struct
import os
import sqlite3
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient
from admin_sensor_view import create_admin_router
from field_ble_quality_store import refresh_field_ble_checkpoints
from direct_sync_worker import run_cycle, require_existing_database
from main import prepare_attempts
from sensor_analysis.history import SENSORS

NOW = datetime.now(timezone.utc).replace(microsecond=0)
OPENSRC = {"sensor 07": "opensrc1", "sensor 15": "opensrc2", "sensor 31": "opensrc3",
           "sensor 32": "opensrc4", "sensor 33": "opensrc5"}


def seed(path, per_sensor, duplicate_count):
    with closing(sqlite3.connect(path)) as db, db:
        prepare_attempts(db)
        attempts = []
        observations = []
        for sensor in SENSORS:
            kind = "OPENSRC" if sensor in OPENSRC else "GENERAL"
            name = OPENSRC.get(sensor, sensor)
            for i in range(per_sensor):
                group = i // 50
                session = f"{sensor}-{group}"
                # Each synthetic session is 250 seconds; spread over earlier days.
                start = NOW - timedelta(days=14) + timedelta(hours=group)
                observed = start + timedelta(seconds=(i % 50)*5)
                measured = start + timedelta(seconds=((i % 50)//duplicate_count)*duplicate_count*5)
                sample = i//duplicate_count
                temp = -5000 if sample % 11 in (0, 1, 2) else 2150
                gas = 65000 if sample % 17 in (0, 1, 2) else 750
                snapshot = json.dumps({"sensorBinding":
                    {"labId": sensor, "bleName": name, "packetType": kind}})
                if i % 50 == 0:
                    attempts.append((session, f"user-{session}", sensor, f"request-{session}",
                                     "ghost-core-v2", "FAILED", "TEST_FIXTURE", start.isoformat(),
                                     (start+timedelta(seconds=180)).isoformat(), start.isoformat(),
                                     (start+timedelta(seconds=300)).isoformat(),
                                     (start+timedelta(seconds=900)).isoformat(), snapshot))
                epoch = int(measured.timestamp())
                raw = (struct.pack("<Hhi", gas, temp, epoch) if kind=="GENERAL" else
                       struct.pack("<hHBHHI", temp, 4000, 1, 10, gas, epoch))
                ad = b"\x16\x1a\x18" + raw
                event_id = f"e-{i}"
                payload = {
                    "eventId": event_id, "sensorId": sensor, "phase": "ACTIVE",
                    "ruleVersion": "ghost-core-v2", "targetObserved": True, "packetParsed": True,
                    "observedAt": observed.isoformat(), "measuredAt": measured.isoformat(),
                    "phaseAnchorAt": start.isoformat(), "offsetMs": (i%50)*5000,
                    "distanceMeters": 10, "accuracyMeters": 5, "fixAgeMs": 0,
                    "advertisement": {"bleName": name, "rawEncoding": "BASE64",
                        "rawData": base64.b64encode(bytes([len(ad)])+ad).decode()},
                    "gpsFix": {"sampledAt": observed.isoformat(), "sampledOffsetMs": (i%50)*5000,
                               "distanceMeters": 10, "accuracyMeters": 5, "fixAgeMs": 0},
                    "deviceEvent": {"observedAt": observed.isoformat(), "offsetMs": (i%50)*5000,
                                    "foreground": True, "missionScreenActive": True,
                                    "bluetoothEnabled": True, "permissionsGranted": True,
                                    "locationServiceEnabled": True, "scanRunning": True},
                }
                observations.append((session, event_id, json.dumps(payload), "ACTIVE_QUALIFIED", None))
        db.executemany("""INSERT INTO attempts(session_id,user_id,sensor_id,request_id,core_version,
          status,reason,started_at,gps_deadline,gps_at,active_deadline,submission_deadline,snapshot)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", attempts)
        db.executemany("INSERT INTO observations VALUES (?,?,?,?,?)", observations)
    return len(observations), len(attempts)


URLS = ("/admin/", "/admin/?sensor=sensor%2001")
AUTH = ("bench-admin", "bench-only")


def stats(values):
    return {"runs":len(values), "median_ms":round(statistics.median(values),2),
            "min_ms":round(min(values),2), "max_ms":round(max(values),2)}


def call(client, url):
    start = time.perf_counter()
    response = client.get(url, auth=AUTH)
    elapsed = (time.perf_counter()-start)*1000
    assert response.status_code == 200, response.text[:200]
    assert "센서 34대" in response.text
    if "?sensor" in url:
        assert "현장 BLE 최근 독립 측정" in response.text
    return elapsed


def measure(client):
    result={}
    for name, url in zip(("list", "detail"), URLS):
        call(client, url)
        result[name] = stats([call(client, url) for _ in range(3)])
    return result


class FakeResearch:
    def __init__(self):
        self.pages = 0
    def fetch_page(self, *, sensor, mode, start, end, cursor):
        time.sleep(0.025)
        self.pages += 1
        start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
        # A small valid batch per sensor/window. No external API access.
        return {"rows":[{"sensor":sensor,"mode":mode,"timestamp":
                         (end-timedelta(seconds=30*(i+1))).timestamp(),
                         "temp":20+i/10,"co2":500} for i in range(8)
                        if end-timedelta(seconds=30*(i+1)) >= start], "next_cursor":None}


def concurrent_measure(client,path):
    source = FakeResearch()
    def collect():
        started = time.perf_counter()
        guarded = require_existing_database(path)
        refreshed = refresh_field_ble_checkpoints(guarded)
        reports = run_cycle(guarded, source, timedelta(minutes=5))
        assert reports
        assert all(report["complete"] for report in reports), reports
        return {"worker_ms":round((time.perf_counter()-started)*1000,2),
                "pages":source.pages,"imported":refreshed.imported_observations,
                "rebuilt":refreshed.rebuilt_sensors}
    results=[[],[]]
    with ThreadPoolExecutor(max_workers=1) as pool:
        running=pool.submit(collect)
        while not running.done():
            for i,url in enumerate(URLS):
                if not running.done():
                    results[i].append(call(client,url))
        worker=running.result()
    return {"worker":worker,"list":stats(results[0]),"detail":stats(results[1]),
            "http_failures":0}


def run(per_sensor,dup,with_concurrency=False):
    with TemporaryDirectory() as folder:
        path = Path(folder)/"perf.sqlite3"
        count, attempts = seed(path,per_sensor,dup)
        base_size=path.stat().st_size
        app=FastAPI(); app.include_router(create_admin_router(lambda:path))
        with TestClient(app) as client:
            before=measure(client)
            started=time.perf_counter()
            result=refresh_field_ble_checkpoints(require_existing_database(path))
            bootstrap_ms=(time.perf_counter()-started)*1000
            after=measure(client)
            t=time.perf_counter()
            clean=refresh_field_ble_checkpoints(require_existing_database(path))
            clean_ms=(time.perf_counter()-t)*1000
            assert result.imported_observations==count and result.rebuilt_sensors==34
            assert clean.imported_observations==0 and clean.rebuilt_sensors==0
            row={"observations":count,"independent":count//dup,"before":before,
                 "after":after,"bootstrap_ms":round(bootstrap_ms,2),"no_change_ms":round(clean_ms,2),
                 "before_mib":round(base_size/1024**2,2),"after_mib":round(path.stat().st_size/1024**2,2)}
            print(json.dumps(row),flush=True)
            if with_concurrency:
                # Append one persisted qualified event for a dirty sensor (a repeat advertisement)
                with closing(sqlite3.connect(path)) as db,db:
                    sess,event,payload,qualification,reason=db.execute(
                        "SELECT * FROM observations WHERE session_id LIKE 'sensor 01-%' LIMIT 1").fetchone()
                    item=json.loads(payload); item["eventId"]="new-repeat"
                    db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                               (sess,"new-repeat",json.dumps(item),qualification,reason))
                print(json.dumps({"concurrent":concurrent_measure(client,path)}),flush=True)


if __name__=="__main__":
    os.environ["ADMIN_ID"],os.environ["ADMIN_PASSWORD"]=AUTH
    os.environ.pop("SENSELOOP_DIRECT_MAX_LAG_SECONDS",None)
    # Exact same cases as prior PR25 synthetic benchmark.
    for n,d in [(0,5),(100,5),(500,5),(1000,5),(1000,1)]:
        run(n,d,with_concurrency=(n,d)==(1000,1))
