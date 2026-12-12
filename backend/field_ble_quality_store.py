"""Durable materialized field BLE analysis, owned by the analysis worker.

The observation API is append-only by (session_id,event_id). Keep compact,
versioned first assessments, independent of raw observation retention. Rebuild
only sensors with new committed inputs (event-time replay handles late/conflicting
evidence). No network I/O or mission/game writes in this module.
"""
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone

from analysis_policy import bind_policy, require_policy
from history_database import HistoryDatabase, connect_history_database
from known_sensor_issues import read_registered_zero_rules
from measurement_quality_store import _evidence_list, _json, _load_report, _stamp, _stamp_or_none
from observation_retention import retention_table_exists
from sensor_analysis.ble_quality import (
    BLE_INPUT_RULE_VERSION, BleQualityReplay, assess_ble_quality, replay_ble_quality,
)
from sensor_analysis.ble_timestamp import (
    BleMeasurementTime, aware_timestamp, latest_evidence, measurement_time_evidence,
)
from sensor_analysis.history import Field, HistoryRow, SENSORS, number
from sensor_analysis.quality import RULE_VERSION, QualityScope, QualityTransition


STORE_VERSION = f"field-ble-store-v1:{BLE_INPUT_RULE_VERSION}:{RULE_VERSION}"
DISPLAY_HISTORY_LIMIT = 20


class BleCheckpointIncompatible(RuntimeError):
    """Checkpoint cannot safely be interpreted; never overwrite it implicitly."""

    def __init__(self, message, *, code="INCOMPATIBLE"):
        super().__init__(message)
        self.code = code


def is_checkpoint_storage_error(exc: sqlite3.Error) -> bool:
    """Local SQL/schema/constraint errors only, within a checkpoint operation.

    Do not mask a missing DB, corruption, I/O failure, full disk or other
    shared-database failures. BUSY/LOCKED have their own retry policy.
    """
    return (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (
        sqlite3.SQLITE_ERROR, sqlite3.SQLITE_SCHEMA, sqlite3.SQLITE_CONSTRAINT,
    )


@dataclass(frozen=True)
class StoredFieldBle:
    observed_at: datetime | None
    measurement: BleMeasurementTime | None
    quality: BleQualityReplay | None


@dataclass(frozen=True)
class FieldBleCheckpoint:
    refreshed_at: datetime
    sensors: dict[str, StoredFieldBle]


@dataclass(frozen=True)
class RefreshResult:
    imported_observations: int
    rebuilt_sensors: int
    refreshed_at: datetime | None
    concurrent_refresh: bool = False
    published: bool = False
    bootstrap: bool = False
    replayed_inputs: int = 0
    max_replayed_inputs_per_sensor: int = 0
    replayed_by_sensor: tuple[tuple[str, int], ...] = ()
    published_at: datetime | None = None
    oldest_imported_observed_at: datetime | None = None
    newest_imported_observed_at: datetime | None = None


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def observation_rows(db, sensors, *, only_new=False):
    """Exactly the same persisted, server-qualified gate in both replay paths."""
    if not _exists(db, "observations") or not _exists(db, "attempts"):
        return ()
    marks = ",".join("?" for _ in sensors)
    sources = ""
    if only_new:
        compacted = ("""EXISTS (SELECT 1 FROM observation_raw_retention r
                        WHERE r.session_id=o.session_id AND r.event_id=o.event_id)"""
                     if retention_table_exists(db) else "0")
        sources = f", o.event_id, {compacted}"
    anti_join = """
      AND NOT EXISTS (
        SELECT 1 FROM field_ble_inputs AS saved
        WHERE saved.session_id=o.session_id AND saved.event_id=o.event_id
      )""" if only_new else ""
    return db.execute(f"""SELECT a.sensor_id, a.session_id, o.payload,
                    json_extract(a.snapshot, '$.sensorBinding'){sources}
                FROM observations o JOIN attempts a ON a.session_id=o.session_id
                WHERE a.sensor_id IN ({marks})
                  AND o.qualification='ACTIVE_QUALIFIED' AND o.reason IS NULL
                  AND json_extract(o.payload, '$.sensorId')=a.sensor_id
                  AND json_extract(o.payload, '$.phase')='ACTIVE'
                  AND json_extract(o.payload, '$.targetObserved')=1 {anti_join}""",
                sensors)


def _prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS field_ble_meta (
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
        version TEXT NOT NULL, refreshed_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS field_ble_inputs (
        session_id TEXT NOT NULL, event_id TEXT NOT NULL, sensor TEXT NOT NULL,
        observed_at TEXT NOT NULL, measurement_json TEXT, assessment_json TEXT,
        PRIMARY KEY(session_id,event_id)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS field_ble_inputs_sensor_time
        ON field_ble_inputs(sensor, observed_at)""")
    db.execute("""CREATE TABLE IF NOT EXISTS field_ble_checkpoints (
        sensor TEXT PRIMARY KEY, observed_at TEXT,
        measurement_json TEXT, quality_json TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS field_ble_transitions (
        sensor TEXT NOT NULL, ordinal INTEGER NOT NULL,
        evaluated_at TEXT NOT NULL, payload_json TEXT NOT NULL,
        PRIMARY KEY(sensor,ordinal)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS field_ble_transitions_sensor_time
        ON field_ble_transitions(sensor,evaluated_at DESC,ordinal DESC)""")


def _meta(db):
    row = (db.execute("SELECT revision,version,refreshed_at FROM field_ble_meta WHERE id=1").fetchone()
           if _exists(db, "field_ble_meta") else None)
    if row is None:
        # An absent version is a new bootstrap only when no old ledger exists.
        for table in ("field_ble_inputs", "field_ble_checkpoints", "field_ble_transitions"):
            if _exists(db, table) and db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise BleCheckpointIncompatible(
                    "Field BLE checkpoint metadata is missing; repair required.", code="MISSING_META")
        if retention_table_exists(db) and _exists(db, "observations") and db.execute("""
            SELECT 1 FROM observation_raw_retention JOIN observations USING(session_id,event_id)
            WHERE qualification='ACTIVE_QUALIFIED' AND reason IS NULL LIMIT 1
        """).fetchone():
            raise BleCheckpointIncompatible(
                "Retained field BLE observations lack checkpoint metadata.", code="MISSING_META")
        return None
    if row[1] != STORE_VERSION:
        raise BleCheckpointIncompatible(
            "Field BLE checkpoint rule version differs; migration required.", code="VERSION_MISMATCH")
    try:
        at = datetime.fromisoformat(row[2])
        if at.utcoffset() is None or not isinstance(row[0], int) or row[0] < 1:
            raise ValueError("Invalid checkpoint metadata")
    except (ValueError, TypeError, OverflowError) as exc:
        raise BleCheckpointIncompatible(
            "Field BLE checkpoint metadata is invalid; repair required.", code="INVALID_DATA") from exc
    return row[0], at


def _require_complete(db, sensors):
    marks = ",".join("?" for _ in sensors)
    if not _exists(db, "field_ble_checkpoints") or {
        row[0] for row in db.execute(
            f"SELECT sensor FROM field_ble_checkpoints WHERE sensor IN ({marks})", sensors)
    } != set(sensors):
        raise BleCheckpointIncompatible(
            "Field BLE checkpoint is incomplete; repair required.", code="INCOMPLETE")


def decode_field_ble_measurement(payload):
    if payload is None:
        return None
    item = json.loads(payload)
    return BleMeasurementTime(item["session_id"], item["event_id"], item["packet_type"],
                              datetime.fromisoformat(item["observed_at"]),
                              datetime.fromisoformat(item["measured_at"]))


def decode_field_ble_assessment(payload):
    if payload is None:
        return None
    item = json.loads(payload)
    def field(value):
        return Field(number(value["value"]), value["unit"], value["error"])
    return HistoryRow(item["raw"], item["sensor"], item["mode"],
                      _stamp_or_none(item["measured_at"]), datetime.fromisoformat(item["evaluated_at"]),
                      tuple(item["input_errors"]), field(item["temperature"]), field(item["gas"]),
                      item["gas_kind"], item["rule_version"],
                      humidity=field(item["humidity"]) if item.get("humidity") else None,
                      source_fingerprint=item.get("source_fingerprint"))


def _input(sensor, session, payload, binding, source_id, compacted, as_of, zero_rules):
    if compacted:
        raise BleCheckpointIncompatible(
            "A retained field BLE input is missing its assessment ledger.", code="INCOMPLETE")
    event = json.loads(payload)
    observed = aware_timestamp(event.get("observedAt"))
    event_id = event.get("eventId")
    if observed is None or observed > as_of or not isinstance(event_id, str) or not event_id or event_id != source_id:
        return None
    bound = json.loads(binding) if binding is not None else None
    stamp = measurement_time_evidence(event, bound, session)
    assessed = assess_ble_quality(event, bound, session, zero_rules=zero_rules)
    return (session, event_id, sensor, _stamp(observed),
            _json(asdict(stamp)) if stamp else None,
            _json(asdict(assessed)) if assessed else None)


def _rebuild(rows, as_of):
    observed = None
    measurement = None
    assessments = []
    for _, _, _, at, stamp, assessed in rows:
        at = datetime.fromisoformat(at)
        if at > as_of:
            continue
        observed = at if observed is None else max(observed, at)
        measurement = latest_evidence(measurement, decode_field_ble_measurement(stamp))
        if assessed is not None:
            assessments.append(decode_field_ble_assessment(assessed))
    return StoredFieldBle(observed, measurement, replay_ble_quality(assessments, as_of=as_of))


def _refs_for(replay, evidence):
    return {fp: replay.references[fp] for item in evidence for fp in item.fingerprints
            if fp in replay.references}


def _compact_quality(replay):
    if replay is None:
        return None
    report = replay.report
    latest_events = report.transitions[-DISPLAY_HISTORY_LIMIT:]
    evidence = []
    for snapshot in report.snapshots.values():
        evidence.extend(snapshot.latest)
        for reason in snapshot.reasons:
            evidence.extend(reason.evidence)
    evidence.extend(item for transition in latest_events for item in transition.evidence)
    return _json({
        "evaluated_at": report.evaluated_at,
        "rule_version": report.rule_version,
        "snapshots": [asdict(item) for item in report.snapshots.values()],
        "transitions": [asdict(item) for item in latest_events],
        "references": _refs_for(replay, evidence),
    })


def _load_quality(payload):
    if payload is None:
        return None
    item = json.loads(payload)
    report = _load_report(item["evaluated_at"], item["rule_version"], _json(item["snapshots"]))
    events = tuple(QualityTransition(QualityScope(**t["scope"]), t["code"], t["action"],
                                    datetime.fromisoformat(t["at"]), _evidence_list(t["evidence"]))
                   for t in item["transitions"])
    return BleQualityReplay(replace(report, transitions=events),
                            {key: tuple(value) for key, value in item["references"].items()})


def _encode_sensor(sensor, stored):
    checkpoint = (sensor, _stamp(stored.observed_at) if stored.observed_at else None,
                  _json(asdict(stored.measurement)) if stored.measurement else None,
                  _compact_quality(stored.quality))
    transitions = []
    if stored.quality:
        replay = stored.quality
        transitions = [
            (sensor, i, _stamp(t.at), _json({"transition": asdict(t),
                                            "rule_version": replay.report.rule_version,
                                            "references": _refs_for(replay, t.evidence)}))
            for i, t in enumerate(replay.report.transitions)
        ]
    return checkpoint, transitions


def _write_sensor(db, checkpoint, transitions):
    db.execute("""INSERT INTO field_ble_checkpoints(sensor,observed_at,measurement_json,quality_json)
        VALUES (?,?,?,?) ON CONFLICT(sensor) DO UPDATE SET
          observed_at=excluded.observed_at,measurement_json=excluded.measurement_json,
          quality_json=excluded.quality_json""", checkpoint)
    # This is reconstructed event-time history, NOT an append-only receipt audit.
    # Replace the affected sensor's derived timeline atomically, never raw input.
    db.execute("DELETE FROM field_ble_transitions WHERE sensor=?", (checkpoint[0],))
    db.executemany("""INSERT INTO field_ble_transitions(sensor,ordinal,evaluated_at,payload_json)
        VALUES (?,?,?,?)""", transitions)


def refresh_field_ble_checkpoints(db_path: HistoryDatabase, *, as_of=None) -> RefreshResult:
    """Read committed data; compute outside write transaction; publish atomically.

    Single analysis worker is the normal owner. Revision comparison prevents
    two accidental refreshes from publishing stale overlapping input snapshots.
    New API observations committed after the read snapshot wait for next cycle.
    """
    as_of = as_of or datetime.now(timezone.utc)
    as_of = datetime.fromisoformat(_stamp(as_of))
    with closing(connect_history_database(db_path)) as db:
        require_policy(db)
        # No BLE observation schema yet; do not announce a completed bootstrap.
        if not _exists(db, "attempts") or not _exists(db, "observations"):
            return RefreshResult(0, 0, None)
        with db:
            db.execute("BEGIN IMMEDIATE")
            bind_policy(db)
            existing = _meta(db)
            if existing is not None:
                _require_complete(db, SENSORS)
                if not all(_exists(db, table) for table in ("field_ble_inputs", "field_ble_transitions")):
                    raise BleCheckpointIncompatible(
                        "Field BLE checkpoint ledger is incomplete; repair required.", code="INCOMPLETE")
            _prepare(db)
        # Coherent source/ledger snapshot; release read lock before CPU replay.
        db.execute("BEGIN")
        try:
            previous = _meta(db)
            if previous is not None:
                _require_complete(db, SENSORS)
            if previous and as_of < previous[1]:
                return RefreshResult(0, 0, previous[1])
            raw_new = list(observation_rows(db, SENSORS, only_new=True))
            zero_rules = read_registered_zero_rules(db, "ble") if raw_new else {}
            # Decode later, outside the read transaction. Candidate sensors
            # may have future or invalid observations; such rows aren't imported.
            dirty = set(SENSORS if previous is None else (row[0] for row in raw_new))
            archives = defaultdict(list)
            if dirty:
                marks = ",".join("?" for _ in dirty)
                for item in db.execute(f"""SELECT session_id,event_id,sensor,observed_at,
                            measurement_json,assessment_json FROM field_ble_inputs
                            WHERE sensor IN ({marks})""", tuple(sorted(dirty))):
                    archives[item[2]].append(tuple(item))
        finally:
            db.rollback()

        try:
            new_rows = []
            for raw in raw_new:
                item = _input(*raw, as_of, zero_rules)
                if item is not None:
                    new_rows.append(item)
                    archives[item[2]].append(item)
            if previous is not None:
                dirty = {item[2] for item in new_rows}
            # Serialize the summaries and transitions before taking a write lock.
            derived = [_encode_sensor(sensor, _rebuild(archives[sensor], as_of))
                       for sensor in sorted(dirty)]
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
            raise BleCheckpointIncompatible(
                "Field BLE stored input cannot be decoded; repair required.", code="INVALID_DATA") from exc

        with db:
            db.execute("BEGIN IMMEDIATE")
            if _meta(db) != previous:
                return RefreshResult(0, 0, previous[1] if previous else None, True)
            db.executemany("""INSERT INTO field_ble_inputs(session_id,event_id,sensor,observed_at,
                measurement_json,assessment_json) VALUES (?,?,?,?,?,?)""", new_rows)
            for checkpoint, transitions in derived:
                _write_sensor(db, checkpoint, transitions)
            revision = previous[0]+1 if previous else 1
            db.execute("""INSERT INTO field_ble_meta(id,revision,version,refreshed_at) VALUES (1,?,?,?)
                ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,
                version=excluded.version,refreshed_at=excluded.refreshed_at""",
                (revision, STORE_VERSION, _stamp(as_of)))
        # Capture actual commit completion, not the earlier evaluation cutoff.
        published_at = datetime.now(timezone.utc)
    # No additional DB scan: all counts/timestamps come from already-read inputs.
    replayed_by_sensor = tuple((sensor, len(archives[sensor])) for sensor in sorted(dirty))
    replay_counts = [count for _, count in replayed_by_sensor]
    oldest = min((row[3] for row in new_rows), default=None)
    newest = max((row[3] for row in new_rows), default=None)
    return RefreshResult(
        len(new_rows), len(derived), as_of, published=True, bootstrap=previous is None,
        replayed_inputs=sum(replay_counts), max_replayed_inputs_per_sensor=max(replay_counts, default=0),
        replayed_by_sensor=replayed_by_sensor, published_at=published_at, oldest_imported_observed_at=_stamp_or_none(oldest),
        newest_imported_observed_at=_stamp_or_none(newest),
    )


def read_field_ble_checkpoint(db, *, as_of, sensors=SENSORS):
    """Bounded, strict read. The caller decides how to present unavailable BLE."""
    require_policy(db)
    try:
        meta = _meta(db)
        if meta is None:
            return None
        if meta[1] > as_of:
            # Do not fall back to raw-only history when older raw rows may have expired.
            raise BleCheckpointIncompatible(
                "Requested time precedes the stored field BLE checkpoint.", code="AS_OF_UNSUPPORTED")
        _require_complete(db, sensors)
        if not all(_exists(db, table) for table in ("field_ble_inputs", "field_ble_transitions")):
            raise BleCheckpointIncompatible(
                "Field BLE checkpoint ledger is incomplete; repair required.", code="INCOMPLETE")
        marks = ",".join("?" for _ in sensors)
        result = {
            sensor: StoredFieldBle(_stamp_or_none(observed), decode_field_ble_measurement(measurement), _load_quality(quality))
            for sensor, observed, measurement, quality in db.execute(f"""SELECT sensor,observed_at,
                measurement_json,quality_json FROM field_ble_checkpoints WHERE sensor IN ({marks})""",
                sensors)
        }
        return FieldBleCheckpoint(meta[1], result)
    except sqlite3.Error as exc:
        if not is_checkpoint_storage_error(exc):
            raise
        raise BleCheckpointIncompatible(
            "Field BLE checkpoint schema cannot be read; repair required.", code="STORAGE_ERROR") from exc
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise BleCheckpointIncompatible(
            "Field BLE checkpoint data cannot be decoded; repair required.", code="INVALID_DATA") from exc
