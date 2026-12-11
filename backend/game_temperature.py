"""Publish and freeze the daily game temperature basis from stored Direct data."""

from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from direct_history_pipeline import KST, utc
from direct_temperature_dataset import DATASET_RULE_VERSION, read_temperature_dataset
from history_database import connect_history_database
from sensor_read_model import has_table


RULE_VERSION = "temperature-type7-v1"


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
    return f"{DATASET_RULE_VERSION}/{count}/{checked_at}/{after_auxiliary_review}/{revision}"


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

            thresholds = None
            if dataset.complete and dataset.valid_sensor_count >= 10 and dataset.independent_count >= 300:
                values = sorted(record.temperature_c for record in dataset.records)
                q33, q67 = type7(values, 33), type7(values, 67)
                if q33 < q67:
                    thresholds = (str(q33), str(q67))

            # A correction may commit after the read snapshot is released.
            # Leave its revision for the next cycle instead of publishing stale data.
            db.execute("BEGIN IMMEDIATE")
            if review_marker(db, day, local) != marker:
                db.rollback()
                continue
            if thresholds is not None:
                version = RULE_VERSION + "/" + day_key
                db.execute("""INSERT OR IGNORE INTO game_temperature_basis VALUES (?, ?, ?, ?, ?, ?)""",
                           (day_key, version, utc(stamp).isoformat(timespec="microseconds"),
                            dataset.dataset_version, *thresholds))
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
