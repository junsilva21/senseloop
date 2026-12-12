"""Research map cache (FR-01/50). Independent of history/analysis and game decisions."""
import json
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from history_database import HistoryDatabase, connect_history_database
from map_read_model import coordinate_info
from sensor_coordinates import prepare as prepare_coordinates, record_coordinates
from sensor_analysis.history import SENSORS, canonical_sensor, number

UTC = timezone.utc
KST = timezone(timedelta(hours=9))
MIN_INTERVAL_SECONDS = 60
# Conservative crash-recovery reservation. The deployed collector must have
# exactly one owner across the team; a second process is not an HA worker.
PENDING_RESERVATION_SECONDS = 120
MAX_RESPONSE_BYTES = 1024 * 1024
FIELDS = ("sensor", "mode", "latitude", "longitude", "temperature", "co2", "time", "fresh")


def utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("A timezone is required.")
    return value.astimezone(UTC)


def stamp(value: datetime) -> str:
    return utc(value).isoformat(timespec="microseconds")


def later(value: datetime, seconds: int) -> datetime:
    try:
        return value + timedelta(seconds=seconds)
    except OverflowError:
        return datetime.max.replace(tzinfo=UTC)


class MapFetchError(RuntimeError):
    def __init__(self, code: str, retry_after: str | None = None):
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # An automatic redirect would be another Research HTTP request.
        return None


def reject_constant(value):
    raise ValueError("Non-finite JSON number")


class MapClient:
    """One GET to API v4 map, without query parameters or API key."""

    def __init__(self, base_url: str, *, timeout: float = 10, opener=None):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or timeout <= 0):
            raise ValueError("Set a valid Research base URL and positive timeout.")
        self.url = base_url.rstrip("/") + "/sensor/api/map/"
        self.timeout = timeout
        self.opener = opener if opener is not None else build_opener(NoRedirect()).open

    def fetch(self):
        request = Request(self.url, headers={"Accept": "application/json"}, method="GET")
        try:
            with self.opener(request, timeout=self.timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            code = exc.code
            retry = exc.headers.get("Retry-After") if exc.headers and code in (429, 503) else None
            exc.close()
            raise MapFetchError(f"HTTP_{code}", retry) from None
        except (OSError, URLError, HTTPException):
            raise MapFetchError("MAP_CONNECTION_FAILED") from None
        if len(data) > MAX_RESPONSE_BYTES:
            raise MapFetchError("MAP_RESPONSE_TOO_LARGE")
        try:
            return json.loads(data, parse_constant=reject_constant)
        except (ValueError, UnicodeError, RecursionError):
            raise MapFetchError("MAP_INVALID_RESPONSE") from None


def retry_until(header: str | None, now: datetime) -> datetime:
    """Retry-After may be delta seconds or an HTTP-date. No retry within a GET."""
    if header:
        header = header.strip()
        if header.isascii() and header.isdecimal():
            try:
                return later(now, int(header))
            except ValueError:  # excessively long decimal
                return datetime.max.replace(tzinfo=UTC)
        try:
            return max(now, utc(parsedate_to_datetime(header)))
        except (ValueError, TypeError, OverflowError, AttributeError):
            pass
    return now


def coordinate(raw, lower, upper):
    value = number(raw)
    return float(value) if value is not None and lower <= value <= upper else None


def parse_time(raw, received_at):
    # V4 map time is a KST wall-clock string, not history's Unix timestamp.
    if not isinstance(raw, str):
        return None
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
            value = datetime.fromisoformat(raw)
        elif re.fullmatch(r"[A-Za-z]{3} [A-Za-z]{3} +\d{1,2} \d{2}:\d{2}:\d{2} \d{4}", raw):
            # V4 example: Tue Nov 10 07:09:55 2026. Parse English names regardless of server locale.
            value = parsedate_to_datetime(raw)
        else:
            return None
        if value.utcoffset() is None:
            value = value.replace(tzinfo=KST)
        value = utc(value)
        return stamp(value) if value <= later(received_at, 30) else None
    except (ValueError, OverflowError):
        return None


def normalize_map(payload, *, received_at: datetime):
    """Validate the envelope and path identity; raw map values are NOT history validity."""
    if not isinstance(payload, list):
        raise MapFetchError("MAP_INVALID_RESPONSE")
    rows = {}
    ignored = 0
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("sensor"), str) or not item["sensor"].strip():
            raise MapFetchError("MAP_INVALID_RESPONSE")
        sensor = canonical_sensor(item["sensor"])
        if sensor is None:
            ignored += 1
            continue
        source_mode = item.get("mode")
        mode = source_mode.strip().lower() if isinstance(source_mode, str) else None
        if mode not in ("direct", "mobile"):
            raise MapFetchError("MAP_INVALID_RESPONSE")
        raw = {key: item.get(key) for key in FIELDS}
        # Do not persist unknown fields or nested values from an unexpected protocol.
        if any((value is not None and not isinstance(value, (str, int, float, bool)))
               or (isinstance(value, float) and not math.isfinite(value))
               for value in raw.values()):
            raise MapFetchError("MAP_INVALID_RESPONSE")
        measured_at = parse_time(raw["time"], received_at)
        lat = coordinate(raw["latitude"], -90, 90)
        lon = coordinate(raw["longitude"], -180, 180)
        fresh = raw["fresh"] if isinstance(raw["fresh"], bool) else None
        warnings = []
        if measured_at is None:
            warnings.append("MAP_TIME_UNCONFIRMED")
        if lat is None or lon is None or (lat, lon) == (0, 0):
            lat = lon = None
            warnings.append("MAP_COORDINATES_UNCONFIRMED")
        if fresh is None:
            warnings.append("MAP_FRESH_UNCONFIRMED")
        record = {
            "sensor": sensor, "mode": mode, "source_sensor": item["sensor"],
            "measured_at": measured_at, "latitude": lat, "longitude": lon,
            "source_fresh": fresh, "raw": raw, "warnings": warnings,
        }
        key = (sensor, mode)
        if key in rows and rows[key] != record:
            # A contradictory response is not a new trusted snapshot.
            raise MapFetchError("MAP_DUPLICATE_SENSOR_MODE")
        rows[key] = record
    return rows, ignored


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS research_map_state (
        id INTEGER PRIMARY KEY CHECK(id=1),
        attempt_id TEXT NOT NULL, status TEXT NOT NULL,
        last_attempt_at TEXT NOT NULL, last_finished_at TEXT,
        last_success_at TEXT, last_success_id TEXT,
        next_request_at TEXT NOT NULL, error TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS research_map_rows (
        sensor TEXT NOT NULL, mode TEXT NOT NULL,
        seen_attempt_id TEXT NOT NULL, cached_at TEXT NOT NULL,
        record_json TEXT NOT NULL, PRIMARY KEY(sensor,mode)
    )""")
    prepare_coordinates(db)


def record_map_coordinates(db, snapshot, at):
    for sensor in SENSORS:
        info = coordinate_info(snapshot, sensor)
        record_coordinates(db, sensor, "MAP_CACHE", "RESEARCH_MAP", info["coordinateStatus"],
                           info["latitude"], info["longitude"], at)


@dataclass(frozen=True)
class MapCycle:
    status: str
    next_request_at: datetime
    received_rows: int = 0
    ignored_rows: int = 0
    error: str | None = None

    def report(self):
        return {"status": self.status, "nextRequestAt": stamp(self.next_request_at),
                "receivedRows": self.received_rows, "ignoredRows": self.ignored_rows,
                "error": self.error}


def sync_map(db_path: HistoryDatabase, client: MapClient, *, interval_seconds: int = 60,
             clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> MapCycle:
    """Reserve one durable request slot, fetch outside SQLite locks, then publish atomically.

    All team callers must use one designated collector and the shared DB. The
    DB reservation prevents duplicate starts on immediate restart/concurrent
    attempts; it is not a distributed leader-election service.
    """
    if not MIN_INTERVAL_SECONDS <= interval_seconds <= 86400:
        raise ValueError("Map interval must be between 60 and 86400 seconds.")
    attempt = uuid4().hex
    with closing(connect_history_database(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        now = utc(clock())
        prior = db.execute("SELECT next_request_at,status FROM research_map_state WHERE id=1").fetchone()
        if prior and datetime.fromisoformat(prior[0]) > now:
            return MapCycle("SKIPPED", datetime.fromisoformat(prior[0]))
        if prior and prior[1] == "IN_FLIGHT":
            # The sole collector may have crashed at any point after reserving
            # its slot. Its actual HTTP start/finish is unknown. Wait another
            # full interval from discovery rather than treating the lease
            # expiry as evidence that a request ended 60 seconds ago.
            recovered_at = later(now, interval_seconds)
            db.execute("""UPDATE research_map_state SET status='FAILED',
                          error='MAP_ATTEMPT_INTERRUPTED',next_request_at=? WHERE id=1""",
                       (stamp(recovered_at),))
            return MapCycle("DEFERRED", recovered_at, error="MAP_ATTEMPT_INTERRUPTED")
        reserved_until = later(now, max(interval_seconds, PENDING_RESERVATION_SECONDS))
        db.execute("""INSERT INTO research_map_state
                      (id,attempt_id,status,last_attempt_at,next_request_at)
                      VALUES(1,?,'IN_FLIGHT',?,?)
                      ON CONFLICT(id) DO UPDATE SET
                      attempt_id=excluded.attempt_id,status='IN_FLIGHT',
                      last_attempt_at=excluded.last_attempt_at,
                      last_finished_at=NULL,error=NULL,next_request_at=excluded.next_request_at""",
                   (attempt, stamp(now), stamp(reserved_until)))

    failure = None
    rows, ignored = {}, 0
    try:
        payload = client.fetch()
        checked_at = utc(clock())
        rows, ignored = normalize_map(payload, received_at=checked_at)
    except MapFetchError as exc:
        failure = exc

    # Hold a short write transaction only after the network/validation work.
    with closing(connect_history_database(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        finished = max(now, utc(clock()))
        # At least 60s after the previous request finishes: conservative
        # spacing also covers delay between reservation and actual HTTP start.
        next_at = later(finished, interval_seconds)
        state = db.execute("SELECT attempt_id,next_request_at,status FROM research_map_state WHERE id=1").fetchone()
        if state is None or state[0] != attempt or state[2] != "IN_FLIGHT":
            # An obsolete response cannot overwrite a newer snapshot.
            return MapCycle("SUPERSEDED", datetime.fromisoformat(state[1]) if state else next_at)
        if failure is not None:
            next_at = max(next_at, retry_until(failure.retry_after, finished))
            db.execute("""UPDATE research_map_state SET status='FAILED',error=?,
                          last_finished_at=?,next_request_at=? WHERE id=1""",
                       (failure.code, stamp(finished), stamp(next_at)))
            return MapCycle("FAILED", next_at, error=failure.code)
        if not db.execute("SELECT 1 FROM sensor_coordinate_history WHERE purpose='MAP_CACHE' LIMIT 1").fetchone():
            previous = read_map_snapshot(db)
            if previous["last_success_at"] is not None:
                record_map_coordinates(db, previous, previous["last_success_at"])
        for (sensor, mode), row in rows.items():
            db.execute("""INSERT INTO research_map_rows VALUES(?,?,?,?,?)
                          ON CONFLICT(sensor,mode) DO UPDATE SET
                          seen_attempt_id=excluded.seen_attempt_id,cached_at=excluded.cached_at,
                          record_json=excluded.record_json""",
                       (sensor, mode, attempt, stamp(finished),
                        json.dumps(row, ensure_ascii=False, allow_nan=False)))
        db.execute("""UPDATE research_map_state SET status='SUCCESS',error=NULL,
                      last_finished_at=?,last_success_at=?,last_success_id=?,next_request_at=? WHERE id=1""",
                   (stamp(finished), stamp(finished), attempt, stamp(next_at)))
        record_map_coordinates(db, read_map_snapshot(db), stamp(finished))
        return MapCycle("SUCCESS", next_at, len(rows), ignored)


def read_map_snapshot(db: sqlite3.Connection) -> dict:
    """Read all 34 canonical sensors from a consistent snapshot; no HTTP or writes.

    Rows omitted by the last successful map remain cached, with an explicit
    present_in_latest_success=false. A failed/latest pending request only
    changes sync availability, never a sensor's analysis or mission eligibility.
    latest_available describes the last attempted request; consumers must also
    inspect last_success_at and their own freshness requirements.
    """
    owns_read = not db.in_transaction
    if owns_read:
        db.execute("BEGIN")
    try:
        result = {"status": "NOT_CHECKED", "latest_available": False,
                  "last_attempt_at": None, "last_finished_at": None, "last_success_at": None,
                  "next_request_at": None, "error": None,
                  "sensors": {sensor: {"direct": None, "mobile": None} for sensor in SENSORS}}
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_map_state'").fetchone():
            return result
        state = db.execute("""SELECT status,last_attempt_at,last_finished_at,last_success_at,
                              next_request_at,error,last_success_id FROM research_map_state WHERE id=1""").fetchone()
        if state is None:
            return result
        result.update(zip(("status", "last_attempt_at", "last_finished_at", "last_success_at",
                           "next_request_at", "error"), state[:6]))
        result["latest_available"] = state[0] == "SUCCESS"
        for sensor, mode, seen, cached_at, encoded in db.execute(
                "SELECT sensor,mode,seen_attempt_id,cached_at,record_json FROM research_map_rows"):
            row = json.loads(encoded)
            row["cached_at"] = cached_at
            row["present_in_latest_success"] = seen == state[6]
            result["sensors"][sensor][mode] = row
        return result
    finally:
        if owns_read:
            db.rollback()
