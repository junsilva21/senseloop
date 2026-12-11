"""Read-only comparison of OCI access logs and persisted termination evidence (KST)."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess

KST = timezone(timedelta(hours=9))
ACCESS = re.compile(r'POST /(?:api/v1/)?attempts/([^/ ?]+)/terminations/? HTTP/[0-9.]+"? (\d{3})')


def evidence_checks(body, gps_at, deadline, settings):
    """Check values known at rest. The original receive time is not kept for rejected requests."""
    t = datetime.fromisoformat
    occurred = t(body["occurredAt"])
    anchor = t(body["phaseAnchorAt"])
    offset = body["offsetMs"]
    fix = body.get("gpsFix")
    device = body["deviceEvent"]
    checks = {
        "phase": body["phase"] == "ACTIVE" and bool(gps_at and deadline),
        "anchor": gps_at and t(gps_at).replace(microsecond=t(gps_at).microsecond // 1000 * 1000) == anchor,
        "offset": abs((occurred - anchor).total_seconds() * 1000 - offset) <= 1,
        "window": gps_at and deadline and t(gps_at) <= occurred <= t(deadline),
        "device": device["offsetMs"] == offset and t(device["observedAt"]) == occurred,
        "fix": bool(fix),
    }
    if fix:
        checks.update(
            sampledOffsetMs=fix["sampledOffsetMs"] <= offset,
            age=fix["fixAgeMs"] + offset - fix["sampledOffsetMs"] <= settings["maxFixAgeMs"],
            accuracy=fix["accuracyMeters"] <= settings["startAccuracyMeters"],
            distance=fix["distanceMeters"] > settings["startRadiusMeters"],
        )
    return [name for name, ok in checks.items() if not ok]


def report(db, lines, sensor, start, end):
    # Never print source IPs, session or user IDs, coordinates, or request bodies.
    sessions = {row[0] for row in db.execute("SELECT session_id FROM attempts WHERE sensor_id=?", (sensor,))}
    seen = set()
    for line in lines:
        entry = json.loads(line)
        match = ACCESS.search(entry.get("MESSAGE", ""))
        if match and match[1] in sessions:
            stamp = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1e6, KST)
            if start <= stamp < end:
                seen.add(match[1])
                print("ACCESS", stamp.isoformat(), sensor, match[2])
    if not seen:
        print("NO_MATCHING_ACCESS_LOG")
    count = 0
    for sid, raw, status, code, gps, deadline, frozen in db.execute(
        """SELECT a.session_id,t.payload,t.error_status,t.error_code,a.gps_at,a.active_deadline,
                  json_extract(a.snapshot,'$.settings')
           FROM attempt_terminations t JOIN attempts a USING(session_id)
           WHERE a.sensor_id=? AND json_extract(t.payload,'$.reasonCode')='OUT_OF_RANGE'""", (sensor,)
    ):
        body = json.loads(raw)
        stamp = datetime.fromisoformat(body["occurredAt"]).astimezone(KST)
        if sid not in seen and not start <= stamp < end:
            continue
        failed = evidence_checks(body, gps, deadline, json.loads(frozen))
        # Older deployments allowed no lead. Report the actual delta independently
        # so the script can also diagnose sessions recorded under a different build.
        fix = body.get("gpsFix") or {}
        lead = None
        if fix.get("sampledAt"):
            lead = (datetime.fromisoformat(fix["sampledAt"]) - stamp) / timedelta(milliseconds=1)
        print("DB", stamp.isoformat(), sensor, "OUT_OF_RANGE", status or 200, code or "OK",
              "otherFailedFields", failed, "sampleMinusEventMs", lead, "fixAgeMs", fix.get("fixAgeMs"),
              "offsetDiffMs", body["offsetMs"] - fix["sampledOffsetMs"] if fix else None)
        count += 1
    if not count:
        print("NO_STORED_OUT_OF_RANGE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", help="YYYY-MM-DD")
    parser.add_argument("start", help="HH:MM in KST")
    parser.add_argument("end", help="HH:MM in KST, exclusive")
    parser.add_argument("--sensor", default="sensor 07")
    parser.add_argument("--db", type=Path, default=Path("/home/opc/senseloop-data/senseloop.sqlite3"))
    args = parser.parse_args()
    start, end = (datetime.fromisoformat(args.date + "T" + hm).replace(tzinfo=KST)
                  for hm in (args.start, args.end))
    if not start < end:
        parser.error("end must be after start")
    result = subprocess.run(["sudo", "journalctl", "-u", "senseloop-backend.service", "--no-pager",
                             "-o", "json", "--since", f"@{int(start.timestamp())}",
                             "--until", f"@{int(end.timestamp())}"], text=True, stdout=subprocess.PIPE, check=True)
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        report(db, result.stdout.splitlines(), args.sensor, start, end)
