"""Read persisted sensor analysis and field evidence without external API calls."""

import json
import sqlite3

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from analysis_policy import SETTINGS, require_policy

from direct_history_pipeline import saved_result, utc
from direct_status import DirectReason
from field_ble_quality_store import (
    BleCheckpointIncompatible, observation_rows, read_field_ble_checkpoint,
)
from known_sensor_issues import read_registered_temperature_rules
from sensor_analysis.history import SENSORS, canonical_sensor
from sensor_analysis.ble_timestamp import (
    BleMeasurementTime, aware_timestamp, latest_evidence, measurement_time_evidence,
)
from sensor_analysis.quality import QualityReason
from sensor_analysis.negative_evidence import read_verified_negatives
from sensor_analysis.ble_quality import BleQualityReplay, assess_ble_quality, replay_ble_quality

ANALYSIS_RULE_VERSION = "v2026-11-22"


def managed_sensors(sensors):
    result = {}
    for value in sensors:
        sensor = canonical_sensor(value)
        if sensor is None:
            raise ValueError(f"Unmanaged sensor: {value!r}")
        result[sensor] = None
    if not result:
        raise ValueError("Select at least one sensor.")
    return tuple(result)


# Preserve the legacy base version used by the approved defaults.
ANALYSIS_RULE_VERSION = SETTINGS.rule_version(ANALYSIS_RULE_VERSION)


def has_table(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
    ).fetchone() is not None


@dataclass(frozen=True)
class DirectSnapshot:
    sensor: str
    latest_available: bool = False
    reason: DirectReason | None = None
    need_level: str | None = None
    last_direct_at: datetime | None = None
    checked_at: datetime | None = None
    failed_at: datetime | None = None
    unavailable_reason: str | None = "HISTORY_NOT_CHECKED"
    window_has_measurement: bool | None = None
    confirmed_age: timedelta | None = None


def read_direct_snapshots(
    db: sqlite3.Connection,
    *,
    as_of: datetime,
    sensors=SENSORS,
    max_sync_lag: timedelta | None = None,
) -> dict[str, DirectSnapshot]:
    """Return last confirmed Direct reasons alongside the newest sync outcome."""
    require_policy(db)
    ids = managed_sensors(sensors)
    as_of = utc(as_of)
    result = {sensor: DirectSnapshot(sensor) for sensor in ids}
    # A held batch did not contact these sensors. A later completed window
    # supersedes a hold even when it came from a compacted or retried job.
    deferred = {}
    if has_table(db, "direct_history_deferrals"):
        deferred = dict(db.execute(
            """SELECT sensor, MAX(end_at) FROM direct_history_deferrals
               WHERE end_at<=? AND deferred_at<=? GROUP BY sensor""",
            (as_of.isoformat(), as_of.isoformat()),
        ))
    if not has_table(db, "direct_history_windows"):
        for sensor in ids:
            if sensor in deferred:
                result[sensor] = DirectSnapshot(sensor, unavailable_reason="HISTORY_DEFERRED")
        return result
    has_table_failures = has_table(db, "direct_history_failures")

    for sensor in ids:
        success = db.execute(
            """SELECT last_direct_at, checked_at, reason, end_at, window_key
               FROM direct_history_windows
               WHERE sensor=? AND checked_at<=? AND end_at<=?
               ORDER BY end_at DESC, checked_at DESC, window_key DESC LIMIT 1""",
            (sensor, as_of.isoformat(), as_of.isoformat()),
        ).fetchone()
        failed = None
        if has_table_failures:
            failed = db.execute(
                """SELECT f.failed_at, f.error, w.end_at
                   FROM direct_history_failures f
                   JOIN direct_history_windows w ON w.window_key=f.window_key
                   WHERE w.sensor=? AND f.failed_at<=? AND w.end_at<=?
                   ORDER BY w.end_at DESC, f.failed_at DESC, w.window_key DESC LIMIT 1""",
                (sensor, as_of.isoformat(), as_of.isoformat()),
            ).fetchone()

        confirmed = saved_result(db, sensor, success[4], success[:3]) if success is not None else None
        failure_is_latest = failed is not None and (
            success is None or (failed[2], failed[0]) > (success[3], success[1])
        )
        lagged = success is not None and max_sync_lag is not None and (
            as_of - datetime.fromisoformat(success[3]) > max_sync_lag
        )
        unavailable_reason = None
        held_until = deferred.get(sensor)
        if (held_until is not None and (success is None or held_until > success[3])
                and (failed is None or held_until > failed[2])):
            unavailable_reason = "HISTORY_DEFERRED"
            failure_is_latest = False
        elif failure_is_latest:
            unavailable_reason = failed[1]
        elif confirmed is None:
            unavailable_reason = "HISTORY_NOT_CHECKED"
        elif lagged:
            unavailable_reason = "HISTORY_SYNC_DELAYED"

        available = unavailable_reason is None
        reason = confirmed.status.reason if confirmed is not None else None
        need = confirmed.status.recheck_need if confirmed is not None else None
        # Preserve a confirmed reason during an outage, but do not report LOW on stale evidence.
        if not available and reason is None:
            need = None
        measured_at = confirmed.last_direct_at if confirmed else None
        if confirmed is not None and measured_at is None:
            previous_measurement = db.execute(
                """SELECT MAX(last_direct_at) FROM direct_history_windows
                   WHERE sensor=? AND checked_at<=? AND end_at<=?""",
                (sensor, as_of.isoformat(), success[3]),
            ).fetchone()[0]
            if previous_measurement is not None:
                measured_at = datetime.fromisoformat(previous_measurement)
        result[sensor] = DirectSnapshot(
            sensor, available, reason, need,
            measured_at,
            confirmed.checked_at if confirmed else None,
            datetime.fromisoformat(failed[0]) if failure_is_latest else None,
            unavailable_reason,
            success[0] is not None if success is not None else None,
            confirmed.status.age if confirmed else None,
        )
    return result


@dataclass(frozen=True)
class FieldEvidence:
    last_ble_observed_at: datetime | None
    last_completed_at: datetime | None
    field_gap_ms: int | None
    no_completion_history: bool
    ble_reason: str | None
    ble_measurement: BleMeasurementTime | None = None
    ble_quality: BleQualityReplay | None = None
    ble_checkpoint_at: datetime | None = None
    ble_checkpoint_error: str | None = None
    # Same admitted negative inputs as the existing classifier; no user identity
    # or final reward state in this analysis-only summary.
    negative_count: int = 0
    last_negative_performed_at: datetime | None = None
    last_negative_confirmed_at: datetime | None = None
    negative_proof: dict | None = None

    @property
    def ble_data_reason(self) -> str | None:
        return self.ble_measurement.reason if self.ble_measurement else None


def _negative_indices(records, after):
    """Return the first independent pair, or one verified single after recovery."""
    accepted = []
    latest = None
    for index, (user, performed, confirmed) in enumerate(records):
        if after is not None and performed <= after:
            continue
        latest = index
        cutoff = confirmed - timedelta(seconds=SETTINGS.negative_window_seconds)
        accepted = [event for event in accepted if event[1] > cutoff]
        if performed > cutoff:
            for other, earlier, prior in accepted:
                if user != other or abs(performed - earlier) >= timedelta(seconds=SETTINGS.negative_independent_seconds):
                    return prior, index
            accepted.append((user, performed, index))
    return () if latest is None else (latest,)


def _negative_code(indices):
    return (None, "BLE_NO_OBSERVATION_SINGLE", "BLE_NO_OBSERVATION_REPEATED")[len(indices)]


def negative_reason(records, after: datetime | None) -> str | None:
    """Replay verified/stored negatives to retain promotion after its 24-hour window."""
    return _negative_code(_negative_indices(records, after))


def _negative_summary(records):
    indices = _negative_indices(((r.user_id, r.performed_at, r.verified_at) for r in records), None)
    if not indices:
        return None, None
    selected = [records[i] for i in indices]
    # Only the protected history receives the session references. No user IDs.
    proof = {"source_refs": "VERIFIED_SESSION_PROOF", "last_verified_session_id": records[-1].session_id,
             "sessions": [{
        "session_id": event.session_id, "performed_at": event.performed_at.isoformat(),
        "stored_at": event.stored_at.isoformat(), "verified_at": event.verified_at.isoformat(),
        "qualified_scan_ms": event.qualified_scan_ms, "required_scan_ms": event.required_scan_ms,
    } for event in selected]}
    if len(selected) == 2:
        first, second = selected
        proof["independence"] = {
            "different_users": first.user_id != second.user_id,
            "actual_interval_ms": abs(first.performed_at - second.performed_at) // timedelta(milliseconds=1),
        }
    return _negative_code(indices), proof


def read_field_evidence(
    db: sqlite3.Connection, *, as_of: datetime, sensors=SENSORS,
) -> dict[str, FieldEvidence]:
    """Read qualified observation A and finalized completion B independently."""
    require_policy(db)
    ids = managed_sensors(sensors)
    as_of = utc(as_of)
    completed: dict[str, datetime] = {}
    observed: dict[str, datetime] = {}
    ble_measurements: dict[str, BleMeasurementTime] = {}
    negatives = defaultdict(list)
    ble_quality_rows = defaultdict(list)
    checkpoint_error = None
    try:
        checkpoint = read_field_ble_checkpoint(db, as_of=as_of, sensors=ids)
    except BleCheckpointIncompatible as exc:
        # Old rules may be incompatible and old raw events may have expired.
        # Neither reuse the incompatible summary nor replay partial raw evidence.
        # Finalized mission completion remains independently available below.
        checkpoint = None
        checkpoint_error = exc.code
    ble_as_of = checkpoint.refreshed_at if checkpoint else as_of
    placeholders = ", ".join("?" for _ in ids)
    if has_table(db, "attempts"):
        for sensor, stamp in db.execute(
            f"""SELECT sensor_id, MAX(json_extract(snapshot, '$.completion.completedAt'))
                FROM attempts WHERE status='COMPLETED' AND sensor_id IN ({placeholders})
                  AND json_extract(snapshot, '$.completion.completedAt') <= ?
                GROUP BY sensor_id""",
            (*ids, as_of.isoformat(timespec="microseconds")),
        ):
            completed[sensor] = utc(datetime.fromisoformat(stamp))

        if checkpoint_error is None:
            # Event A becomes available upon server verification/storage, not
            # final reward. Use the same cutoff as positive BLE checkpoint
            # evidence to avoid mixing a newer negative with an older positive.
            # A known contradiction immediately invalidates the old proof.
            # New negatives still wait for a coherent positive BLE checkpoint.
            for evidence in read_verified_negatives(db, sensors=ids, as_of=as_of):
                if evidence.verified_at <= ble_as_of:
                    negatives[evidence.sensor_id].append(evidence)

            if checkpoint is None:
                temperature_rules = read_registered_temperature_rules(db, "ble")
                for sensor, session, payload, binding in observation_rows(db, ids):
                    event = json.loads(payload)
                    observed_at = aware_timestamp(event.get("observedAt"))
                    if observed_at is None or observed_at > as_of:
                        continue
                    latest = observed.get(sensor)
                    if latest is None or observed_at > latest:
                        observed[sensor] = observed_at
                    # A parsed/valid measurement is separate from target presence:
                    # invalid timestamp or packet never cancels actual observation.
                    bound = json.loads(binding) if binding is not None else None
                    evidence = measurement_time_evidence(event, bound, session)
                    assessed = assess_ble_quality(event, bound, session, temperature_rules=temperature_rules)
                    if assessed is not None:
                        ble_quality_rows[sensor].append(assessed)
                    if evidence is not None:
                        ble_measurements[sensor] = latest_evidence(ble_measurements.get(sensor), evidence)

    result = {}
    for sensor in ids:
        after = checkpoint.sensors[sensor].observed_at if checkpoint else observed.get(sensor)
        current = [event for event in negatives[sensor] if after is None or event.performed_at > after]
        code, proof = _negative_summary(current)
        result[sensor] = FieldEvidence(
            after, completed.get(sensor),
            (as_of - completed[sensor]) // timedelta(milliseconds=1) if sensor in completed else None,
            sensor not in completed, code,
            checkpoint.sensors[sensor].measurement if checkpoint else ble_measurements.get(sensor),
            None if checkpoint_error else (checkpoint.sensors[sensor].quality if checkpoint else replay_ble_quality(
                ble_quality_rows[sensor], as_of=as_of)),
            checkpoint.refreshed_at if checkpoint else None,
            checkpoint_error,
            len(current),
            max((event.performed_at for event in current), default=None),
            max((event.verified_at for event in current), default=None),
            proof,
        )
    return result


def summarize_confirmed_reasons(
    direct: DirectSnapshot, field: FieldEvidence, *, missing_inputs: tuple[str, ...],
    quality_reasons: tuple[QualityReason, ...] = (),
) -> tuple[str, str | None]:
    """Apply C-04 to confirmed Direct/BLE/quality reasons and input coverage."""
    if (field.ble_reason == "BLE_NO_OBSERVATION_REPEATED"
            or any(reason.state == "INSPECTION_CANDIDATE" for reason in quality_reasons)):
        return "INSPECTION_CANDIDATE", "HIGH"
    if direct.reason == DirectReason.STALE:
        return "CAUTION", "HIGH"
    if (direct.reason == DirectReason.DELAYED or field.ble_reason == "BLE_NO_OBSERVATION_SINGLE"
            or field.ble_data_reason == "BLE_DATA_STALE"
            or any(reason.state == "CAUTION" for reason in quality_reasons)):
        return "CAUTION", "MEDIUM"
    if missing_inputs or field.ble_checkpoint_error is not None:
        return "PENDING", None
    return "NORMAL", "LOW"
