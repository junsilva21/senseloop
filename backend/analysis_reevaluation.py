"""Independent, durable sensor re-evaluation (FR-38~41).

The API/collector enqueue an event in the source transaction. One analysis
worker refreshes BLE and evaluates using the existing shared analysis contract.
No game, session, operation Gate or reward mutation belongs here.
"""
import os
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from analysis_snapshot import read_analysis_snapshot
from field_ble_quality_store import (
    BleCheckpointIncompatible, is_checkpoint_storage_error, refresh_field_ble_checkpoints,
)
from history_database import ExistingHistoryDatabase, HistoryDatabaseUnavailable, connect_history_database
from sensor_analysis.history import SENSORS, canonical_sensor

UTC = timezone.utc
DEFAULT_INTERVAL_SECONDS = 60
DEFAULT_RETRY_SECONDS = 60
REQUEST_BATCH_LIMIT = 1000
KINDS = frozenset({"OBSERVATION", "VERIFIED_NEGATIVE", "FINAL_COMPLETION",
                   "DIRECT_HISTORY", "MOBILE_HISTORY"})
BLE_KINDS = frozenset({"OBSERVATION", "VERIFIED_NEGATIVE"})


class AnalysisOwnerUnavailable(RuntimeError):
    pass


class AnalysisRequestConflict(ValueError):
    pass


def utc(value):
    if value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required.")
    return value.astimezone(UTC)


def stamp(value):
    return utc(value).isoformat(timespec="microseconds")


def now_utc():
    return datetime.now(UTC)


def prepare_analysis_queue(db):
    """No commits: safe to call inside the source transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_requests (
        kind TEXT NOT NULL, event_key TEXT NOT NULL, sensor_id TEXT NOT NULL,
        requested_at TEXT NOT NULL, processed_at TEXT,
        retry_at TEXT, last_error TEXT,
        PRIMARY KEY(kind,event_key)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS analysis_recheck_pending
        ON analysis_recheck_requests(requested_at,kind,event_key)
        WHERE processed_at IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_control (
        id INTEGER PRIMARY KEY CHECK(id=1), last_full_at TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_recheck_progress (
        sensor_id TEXT PRIMARY KEY, evaluated_at TEXT NOT NULL,
        analysis_rule_version TEXT NOT NULL,
        ble_checkpoint_at TEXT, ble_checkpoint_error TEXT
    )""")


def enqueue_analysis_recheck(db: sqlite3.Connection, *, sensor_id: str, kind: str,
                             event_key: str, requested_at: datetime) -> bool:
    """Request evaluation as part of the transaction persisting verified source.

    event_key is the stable server identity (e.g. session/event pair, session
    ID for verification/completion, or the complete history window identity).
    Identical replay is a no-op even after processing. Conflicting sensor
    ownership is rejected. The caller commits/rolls back, never this function.
    """
    sensor = canonical_sensor(sensor_id)
    if sensor is None or kind not in KINDS or not isinstance(event_key,str) or not event_key.strip() or len(event_key)>2048:
        raise ValueError("Invalid analysis request identity.")
    requested = stamp(requested_at)
    if not db.in_transaction:
        raise ValueError("Enqueue inside the transaction storing the source event.")
    prepare_analysis_queue(db)
    existing = db.execute("""SELECT sensor_id FROM analysis_recheck_requests
                            WHERE kind=? AND event_key=?""",(kind,event_key)).fetchone()
    if existing is not None:
        if existing[0] != sensor:
            raise AnalysisRequestConflict("Analysis event identity belongs to another sensor.")
        return False
    db.execute("""INSERT INTO analysis_recheck_requests(kind,event_key,sensor_id,requested_at)
                  VALUES(?,?,?,?)""",(kind,event_key,sensor,requested))
    return True


@dataclass(frozen=True)
class Request:
    kind: str
    event_key: str
    sensor: str
    requested_at: str


@dataclass(frozen=True)
class Plan:
    full: bool
    sensors: tuple[str, ...]
    requests: tuple[Request, ...]
    as_of: datetime


@dataclass(frozen=True)
class CycleResult:
    status: str
    full: bool = False
    evaluated_at: str | None = None
    sensors: int = 0
    processed: int = 0
    deferred: int = 0
    ble_error: str | None = None
    snapshot: dict | None = None

    def report(self):
        counts = Counter(row["state"] for row in self.snapshot["sensors"].values()) if self.snapshot else {}
        return {"status":self.status,"full":self.full,"evaluatedAt":self.evaluated_at,
                "sensors":self.sensors,"processedRequests":self.processed,
                "deferredRequests":self.deferred,"bleError":self.ble_error,
                "stateCounts":dict(counts)}


@contextmanager
def analysis_owner(path: Path):
    """Per-database process lock during a cycle, automatically released on crash."""
    target=path.resolve()
    # Different lock from the map worker; both have independent duties.
    lock_path=target.with_name(target.name+".analysis-worker.lock")
    try:
        file=lock_path.open("a+b")
    except OSError:
        raise AnalysisOwnerUnavailable("Cannot open analysis worker lock.") from None
    with file:
        try:
            if os.name=="nt":
                import msvcrt
                if file.seek(0,os.SEEK_END)==0:
                    file.write(b"0")
                    file.flush()
                file.seek(0)
                msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise AnalysisOwnerUnavailable("Another analysis cycle owns the database lock.") from None
        yield


def plan_cycle(target, interval_seconds, clock):
    with closing(connect_history_database(target)) as db:
        # Avoid schema-changing statements on every 1s idle poll.
        if db.execute("""SELECT COUNT(*) FROM sqlite_master WHERE type='table'
            AND name IN ('analysis_recheck_requests','analysis_recheck_control','analysis_recheck_progress')""").fetchone()[0] != 3:
            with db:
                db.execute("BEGIN IMMEDIATE")
                prepare_analysis_queue(db)
        db.execute("BEGIN")
        db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        selected_at=utc(clock())
        control=db.execute("SELECT last_full_at FROM analysis_recheck_control WHERE id=1").fetchone()
        last_full=datetime.fromisoformat(control[0]) if control and control[0] else None
        full=last_full is None or selected_at>=last_full+timedelta(seconds=interval_seconds)
        requests=tuple(Request(*row) for row in db.execute("""
            SELECT kind,event_key,sensor_id,requested_at FROM analysis_recheck_requests
            WHERE processed_at IS NULL AND requested_at<=?
              AND (retry_at IS NULL OR retry_at<=?)
            ORDER BY requested_at,kind,event_key LIMIT ?""",
            (stamp(selected_at),stamp(selected_at),REQUEST_BATCH_LIMIT)))
        sensors=SENSORS if full else tuple(sorted({r.sensor for r in requests}))
        return Plan(full,sensors,requests,selected_at)


def lock_busy(exc):
    return (getattr(exc,"sqlite_errorcode",0)&0xff) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)


def evaluate_plan(target, plan, clock):
    """Refresh committed BLE inputs, then evaluate one consistent read snapshot."""
    ble_error=None
    refreshed=False
    try:
        result=refresh_field_ble_checkpoints(target,as_of=plan.as_of)
        refreshed=result.published and not result.concurrent_refresh
        if not refreshed:
            ble_error = ("BLE_REFRESH_CONCURRENT" if result.concurrent_refresh else
                         "BLE_SOURCE_UNAVAILABLE" if result.refreshed_at is None else "BLE_REFRESH_NOT_PUBLISHED")
    except BleCheckpointIncompatible as exc:
        ble_error=exc.code
    except sqlite3.Error as exc:
        if lock_busy(exc):
            ble_error="BLE_REFRESH_BUSY"
        elif is_checkpoint_storage_error(exc):
            ble_error="BLE_STORAGE_ERROR"
        else:
            raise
    # If BLE refresh is unavailable, the established shared model separates
    # BLE unknown from confirmed Direct and final completion.
    with closing(connect_history_database(target)) as db:
        snapshot=read_analysis_snapshot(db,sensors=plan.sensors,clock=clock)
    if datetime.fromisoformat(snapshot["evaluated_at"]) < plan.as_of:
        raise ValueError("Server clock moved backwards during analysis; requests retained.")
    read_errors = {row["field"]["ble_checkpoint_error"] for row in snapshot["sensors"].values()} - {None}
    if read_errors:
        refreshed = False
        ble_error = sorted(read_errors)[0]
    return snapshot,refreshed,ble_error


def finish_cycle(target, plan, snapshot, refreshed, ble_error, retry_seconds, publish):
    """Commit optional history publication, watermarks and captured request ACKs."""
    evaluated_at=snapshot["evaluated_at"]
    evaluated=datetime.fromisoformat(evaluated_at)
    retry_at=stamp(evaluated+timedelta(seconds=retry_seconds))
    processed=deferred=0
    with closing(connect_history_database(target)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        # Future integration may persist existing reason/operation history here.
        # It must not commit, re-read a different analysis generation, or
        # replace a newer administrator/analysis version.
        if publish is not None:
            publish(db,snapshot,ble_refresh_ok=refreshed,ble_refresh_error=ble_error)
            if not db.in_transaction:
                raise RuntimeError("Analysis publisher must keep the transaction open.")
        for sensor,row in snapshot["sensors"].items():
            field=row["field"]
            error=field["ble_checkpoint_error"] or ble_error
            db.execute("""INSERT INTO analysis_recheck_progress VALUES(?,?,?,?,?)
                ON CONFLICT(sensor_id) DO UPDATE SET
                evaluated_at=excluded.evaluated_at,analysis_rule_version=excluded.analysis_rule_version,
                ble_checkpoint_at=excluded.ble_checkpoint_at,ble_checkpoint_error=excluded.ble_checkpoint_error
                WHERE excluded.evaluated_at>=analysis_recheck_progress.evaluated_at""",
                (sensor,evaluated_at,snapshot["analysis_rule_version"],field["ble_checkpoint_at"],error))
        for req in plan.requests:
            field=snapshot["sensors"][req.sensor]["field"]
            # Only acknowledge A when our coherent refresh was published after
            # selecting a committed request. Do not assume a newer-looking
            # checkpoint from a competing refresh proves inclusion.
            blocked=(req.kind in BLE_KINDS and (
                not refreshed or field["ble_checkpoint_error"] is not None
                or field["ble_checkpoint_at"] is None
                or datetime.fromisoformat(field["ble_checkpoint_at"])<datetime.fromisoformat(req.requested_at)))
            if blocked:
                deferred+=db.execute("""UPDATE analysis_recheck_requests SET retry_at=?,last_error=?
                    WHERE kind=? AND event_key=? AND processed_at IS NULL""",
                    (retry_at,field["ble_checkpoint_error"] or ble_error or "BLE_NOT_CONFIRMED",req.kind,req.event_key)).rowcount
            else:
                processed+=db.execute("""UPDATE analysis_recheck_requests SET processed_at=?,retry_at=NULL,last_error=NULL
                    WHERE kind=? AND event_key=? AND processed_at IS NULL""",
                    (evaluated_at,req.kind,req.event_key)).rowcount
        if plan.full:
            db.execute("""INSERT INTO analysis_recheck_control VALUES(1,?)
                ON CONFLICT(id) DO UPDATE SET last_full_at=excluded.last_full_at
                WHERE analysis_recheck_control.last_full_at IS NULL
                   OR excluded.last_full_at>=analysis_recheck_control.last_full_at""",(evaluated_at,))
    return CycleResult("DEFERRED" if deferred else "EVALUATED",plan.full,evaluated_at,
                       len(plan.sensors),processed,deferred,ble_error,snapshot)


def run_analysis_cycle(db_path: Path, *, interval_seconds=DEFAULT_INTERVAL_SECONDS,
                       retry_seconds=DEFAULT_RETRY_SECONDS, clock: Callable[[],datetime]=now_utc,
                       publish=None):
    """Run due full tick or coalesced sensor requests. No real API calls.

    Uses existing DB only on every open; no overlapping cycles for the same
    database. A failed read or publisher leaves requests pending.
    """
    if any(not isinstance(value,int) or isinstance(value,bool) or not 1<=value<=86400
           for value in (interval_seconds,retry_seconds)):
        raise ValueError("Analysis interval/retry must be in 1..86400 seconds.")
    path=Path(db_path).resolve()
    if not path.is_file():
        raise HistoryDatabaseUnavailable("Existing SQLite database required for analysis.")
    target=ExistingHistoryDatabase(path)
    with analysis_owner(path):
        plan=plan_cycle(target,interval_seconds,clock)
        if not plan.sensors:
            return CycleResult("IDLE")
        snapshot,refreshed,ble_error=evaluate_plan(target,plan,clock)
        return finish_cycle(target,plan,snapshot,refreshed,ble_error,retry_seconds,publish)
