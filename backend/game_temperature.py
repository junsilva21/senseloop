"""Publish and freeze the daily game temperature basis from stored Direct data."""

import json
from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from direct_history_pipeline import KST, utc
from direct_temperature_dataset import DATASET_RULE_VERSION, read_temperature_dataset
from history_database import connect_history_database
from sensor_read_model import has_table
from temperature_recheck_requests import read_temperature_recheck_requests


RULE_VERSION = "temperature-type7-v1"
MIN_SENSORS = 10
MIN_MEASUREMENTS = 300


def type7(values, percentile):
    rank = (len(values) - 1) * Decimal(percentile) / 100
    start = int(rank)
    if start == len(values) - 1:
        return values[start]
    return values[start] + (rank - start) * (values[start + 1] - values[start])


def prepare_temperature_basis(db):
    db.execute("""CREATE TABLE IF NOT EXISTS game_temperature_basis (
        day TEXT PRIMARY KEY, version TEXT UNIQUE NOT NULL, published_at TEXT NOT NULL,
        dataset_version TEXT NOT NULL, q33 TEXT NOT NULL, q67 TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS game_temperature_review (
        day TEXT PRIMARY KEY, marker TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS game_temperature_review_requests (
        day TEXT PRIMARY KEY, revision INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS game_temperature_evaluations (
        day TEXT NOT NULL, marker TEXT NOT NULL, evaluated_at TEXT NOT NULL,
        report_json TEXT NOT NULL, PRIMARY KEY(day, marker)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS temperature_evaluations_time
        ON game_temperature_evaluations(evaluated_at DESC)""")


def request_temperature_recheck(db, days):
    """Record affected KST dates in the caller's data correction transaction."""
    prepare_temperature_basis(db)
    keys = sorted({day.isoformat() for day in days})
    db.executemany("""INSERT INTO game_temperature_review_requests(day, revision)
        SELECT ?, 1 WHERE NOT EXISTS (SELECT 1 FROM game_temperature_basis WHERE day=?)
        ON CONFLICT(day) DO UPDATE SET revision=revision + 1""", [(key, key) for key in keys])


def review_marker(db, day, stamp):
    first = datetime.combine(day, time.min, KST)
    last = first + timedelta(days=1)
    count, checked_at = (0, None)
    if has_table(db, "direct_history_windows"):
        count, checked_at = db.execute("""SELECT COUNT(*), MAX(checked_at)
            FROM direct_history_windows WHERE checked_at<=? AND end_at>?
            AND json_extract(window_key, '$[2]')<?""",
            (utc(stamp).isoformat(), utc(first).isoformat(), utc(last).isoformat())).fetchone()
    after_auxiliary_review = stamp >= last + timedelta(hours=3, minutes=30)
    requested = db.execute("SELECT revision FROM game_temperature_review_requests WHERE day=?",
                           (day.isoformat(),)).fetchone()
    revision = requested[0] if requested else 0
    marker = f"{DATASET_RULE_VERSION}/{count}/{checked_at}/{after_auxiliary_review}/{revision}"
    dataset_revision = read_temperature_recheck_requests(db).get(day, 0)
    # Preserve previously evaluated markers for dates with only legacy requests.
    return f"{marker}/dataset:{dataset_revision}" if dataset_revision else marker


def evaluate_basis(dataset):
    failures = []
    if not dataset.complete:
        failures.append("INCOMPLETE_DATASET")
    if dataset.valid_sensor_count < MIN_SENSORS:
        failures.append("INSUFFICIENT_VALID_SENSORS")
    if dataset.independent_count < MIN_MEASUREMENTS:
        failures.append("INSUFFICIENT_MEASUREMENTS")
    values = [record.temperature_c for record in dataset.records]
    q33 = q67 = None
    distribution = None
    if not failures:
        values.sort()
        q33, q67 = type7(values, 33), type7(values, 67)
        if q33 >= q67:
            failures.append("DEGENERATE_QUANTILES")
        else:
            thresholds = {"q33": q33, "q67": q67}
            counts = Counter(element_for(thresholds, value) for value in values)
            distribution = {element: counts[element] for element in ("ICE", "EARTH", "FIRE")}
    return {
        "result": "FAILED" if failures else "PUBLISHED",
        "failureReasons": failures,
        "ruleVersion": RULE_VERSION,
        "datasetVersion": dataset.dataset_version, "complete": dataset.complete,
        "validSensorCount": dataset.valid_sensor_count, "independentCount": dataset.independent_count,
        "minSensors": MIN_SENSORS, "minMeasurements": MIN_MEASUREMENTS,
        "countsBySensor": dataset.counts_by_sensor,
        "conflictingTimestampCount": dataset.conflicting_timestamp_count,
        "incompleteReasons": sorted({reason for issue in dataset.incomplete for reason in issue.reason.split(",")}),
        "minTempC": str(min(values)) if values else None, "maxTempC": str(max(values)) if values else None,
        "q33": str(q33) if q33 is not None else None, "q67": str(q67) if q67 is not None else None,
        "elementCounts": distribution,
    }


def read_evaluations(db, limit):
    if not has_table(db, "game_temperature_evaluations"):
        return []
    return [{"day": day, "evaluatedAt": at, **json.loads(report)} for day, at, report in db.execute(
        """SELECT day,evaluated_at,report_json FROM game_temperature_evaluations
           ORDER BY evaluated_at DESC,day DESC LIMIT ?""", (limit,))]


def publish_temperature_basis(db_path, stamp):
    """Review the prior KST day and unpublished days with changed inputs."""
    local = stamp.astimezone(KST)
    previous = local.date() - timedelta(days=1)
    with closing(connect_history_database(db_path)) as db, db:
        prepare_temperature_basis(db)
        latest_due = previous if local.time() >= time(0, 30) else previous - timedelta(days=1)
        pending = {date.fromisoformat(row[0]) for row in db.execute("""SELECT day FROM (
            SELECT day FROM game_temperature_review
            UNION SELECT day FROM game_temperature_review_requests
        ) WHERE day <= ? AND day NOT IN (SELECT day FROM game_temperature_basis)""", (latest_due.isoformat(),))}
        published = {date.fromisoformat(row[0]) for row in db.execute(
            "SELECT day FROM game_temperature_basis"
        )}
        pending.update(day for day in read_temperature_recheck_requests(db)
                       if day <= latest_due and day not in published)
        if local.time() >= time(0, 30):
            pending.add(previous)
        for day in sorted(pending):
            day_key = day.isoformat()
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM game_temperature_basis WHERE day=?", (day_key,)).fetchone():
                db.commit()
                continue
            marker = review_marker(db, day, local)
            reviewed = db.execute("SELECT marker FROM game_temperature_review WHERE day=?", (day_key,)).fetchone()
            if reviewed and reviewed[0] == marker:
                db.commit()
                continue
            dataset = read_temperature_dataset(db, day, evaluated_at=stamp)
            db.commit()
            report = evaluate_basis(dataset)

            # A correction may commit after the read snapshot is released.
            # Leave its revision for the next cycle instead of publishing stale data.
            db.execute("BEGIN IMMEDIATE")
            if review_marker(db, day, local) != marker:
                db.rollback()
                continue
            if db.execute("SELECT 1 FROM game_temperature_basis WHERE day=?", (day_key,)).fetchone():
                db.commit()
                continue
            evaluated_at = utc(stamp).isoformat(timespec="microseconds")
            if report["result"] == "PUBLISHED":
                version = RULE_VERSION + "/" + day_key
                db.execute("""INSERT INTO game_temperature_basis VALUES (?, ?, ?, ?, ?, ?)""",
                           (day_key, version, evaluated_at, dataset.dataset_version, report["q33"], report["q67"]))
                report["publishedVersion"] = version
            else:
                fallback = current_basis(db, evaluated_at)
                report["fallbackVersion"] = fallback["version"] if fallback else None
                report["fallback"] = "PREVIOUS_BASIS" if fallback else "EARTH"
            db.execute("""INSERT OR IGNORE INTO game_temperature_evaluations VALUES (?,?,?,?)""",
                       (day_key, marker, evaluated_at, json.dumps(report)))
            db.execute("""INSERT INTO game_temperature_review VALUES (?, ?)
                ON CONFLICT(day) DO UPDATE SET marker=excluded.marker""", (day_key, marker))
            db.commit()


def current_basis(db, stamp):
    if not has_table(db, "game_temperature_basis"):
        return None
    freshness = utc(datetime.fromisoformat(stamp) - timedelta(hours=168)).isoformat(timespec="microseconds")
    row = db.execute("""SELECT version, q33, q67 FROM game_temperature_basis
        WHERE published_at>? AND published_at<=? ORDER BY day DESC LIMIT 1""",
        (freshness, stamp)).fetchone()
    if row is None:
        return None
    return {"version": row[0], "q33": row[1], "q67": row[2]}


def element_for(basis, temperature):
    if basis is None or temperature is None:
        return "EARTH"
    if temperature < Decimal(basis["q33"]):
        return "ICE"
    if temperature >= Decimal(basis["q67"]):
        return "FIRE"
    return "EARTH"
