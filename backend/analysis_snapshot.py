"""Shared read-only analysis contract for Admin and the internal game Backend.

This module does not draw monsters, calculate scores or decide mission access.
"""
import os

from analysis_policy import SETTINGS, describe_policy
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from direct_history_pipeline import utc
from known_sensor_issues import active_issue_scopes
from measurement_quality_store import StoredQuality, read_quality_checkpoints
from sensor_analysis.history import SENSORS
from sensor_analysis.quality import QualityReason, QualityScope
from sensor_read_model import (
    ANALYSIS_RULE_VERSION, DirectSnapshot, FieldEvidence, managed_sensors,
    read_direct_snapshots, read_field_evidence, summarize_confirmed_reasons,
)

CONTRACT_VERSION = "analysis-snapshot-1"
CHECKPOINT_ERRORS = {
    "VERSION_MISMATCH": "규칙 버전 불일치 · 마이그레이션 필요",
    "MISSING_META": "체크포인트 버전 정보 누락 · 복구 필요",
    "INCOMPLETE": "체크포인트 저장 불완전 · 복구 필요",
    "INVALID_DATA": "체크포인트 데이터 해석 오류 · 복구 필요",
    "STORAGE_ERROR": "체크포인트 저장 구조 오류 · 복구 필요",
    "AS_OF_UNSUPPORTED": "체크포인트보다 이전 시각 조회 불가",
    "INCOMPATIBLE": "체크포인트 호환성 확인 필요",
}
MODES = ("direct", "mobile", "ble")


def configured_max_sync_lag() -> timedelta | None:
    raw = os.environ.get("SENSELOOP_DIRECT_MAX_LAG_SECONDS")
    seconds = int(raw) if raw is not None else SETTINGS.direct_max_sync_lag_seconds
    lag = timedelta(seconds=seconds) if seconds is not None else None
    if lag is not None and lag <= timedelta(0):
        raise ValueError("Sync lag must be positive.")
    return lag


def mode_label(mode):
    return "현장 BLE" if mode == "ble" else mode.title()


@dataclass(frozen=True)
class MissingInput:
    code: str
    label: str
    mode: str | None = None
    metric: str | None = None
    detail: str | None = None

    def export(self):
        return {"code": self.code, "mode": self.mode, "metric": self.metric, "detail": self.detail}


def sensor_quality_reasons(checkpoints, sensor):
    return tuple(
        (scope, reason)
        for mode in MODES
        if (stored := checkpoints.get((sensor, mode))) is not None
        for scope, snapshot in stored.report.snapshots.items()
        for reason in snapshot.reasons
    )


def quality_missing_details(checkpoints, sensor):
    missing = []
    for mode in MODES:
        name = mode_label(mode)
        stored = checkpoints.get((sensor, mode))
        if stored is None:
            missing.append(MissingInput("QUALITY_NO_EVIDENCE", f"{name} 품질 근거 부족", mode))
            continue
        if stored.bootstrap_incomplete:
            missing.append(MissingInput("QUALITY_BOOTSTRAP_INCOMPLETE", f"{name} 기존 품질 이력 일부 확보 불가", mode))
        snapshots = stored.report.snapshots
        if not snapshots:
            missing.append(MissingInput("QUALITY_NO_EVIDENCE", f"{name} 품질 근거 부족", mode))
            continue
        if not any(scope.metric == "TEMP" and snap.latest for scope, snap in snapshots.items()):
            missing.append(MissingInput("QUALITY_METRIC_UNCONFIRMED", f"{name} 온도 근거 부족", mode, "TEMP"))
        if not any(scope.metric in ("CO2", "ECO2") and snap.latest for scope, snap in snapshots.items()):
            missing.append(MissingInput("QUALITY_GAS_UNCONFIRMED", f"{name} 가스 종류 또는 측정 근거 미확인", mode))
    return missing


def quality_missing_inputs(checkpoints, sensor):
    """Compatibility helper for the authenticated Admin detail view."""
    return [item.label for item in quality_missing_details(checkpoints, sensor)]


@dataclass(frozen=True)
class SensorAssessment:
    state: str
    need: str | None
    missing: tuple[MissingInput, ...]
    quality_reasons: tuple[tuple[QualityScope, QualityReason], ...]


def evaluate_sensor(sensor, direct: DirectSnapshot, field: FieldEvidence, quality) -> SensorAssessment:
    """One implementation of the existing Admin inputs and C-04 precedence."""
    missing = quality_missing_details(quality, sensor)
    if not direct.latest_available or direct.last_direct_at is None:
        missing.append(MissingInput("LATEST_DIRECT_UNCONFIRMED", "최신 Direct 자료", "direct",
                                    detail=direct.unavailable_reason))
    if field.ble_checkpoint_error is not None:
        label = CHECKPOINT_ERRORS.get(field.ble_checkpoint_error, "체크포인트 확인 필요")
        missing.append(MissingInput("BLE_CHECKPOINT_UNAVAILABLE", "현장 BLE 판정 보류 · " + label,
                                    "ble", detail=field.ble_checkpoint_error))
    elif field.ble_measurement is None:
        missing.append(MissingInput("BLE_MEASUREMENT_TIME_UNCONFIRMED", "현장 BLE 측정 시각 근거 부족", "ble"))
    quality_reasons = sensor_quality_reasons(quality, sensor)
    state, need = summarize_confirmed_reasons(
        direct, field, missing_inputs=tuple(item.label for item in missing),
        quality_reasons=tuple(reason for _, reason in quality_reasons),
    )
    return SensorAssessment(state, need, tuple(missing), quality_reasons)


def read_analysis_inputs(db: sqlite3.Connection, *, as_of: datetime, sensors=SENSORS,
                         max_sync_lag: timedelta | None = None):
    """Read inputs inside the caller's consistent SQLite transaction."""
    ids = managed_sensors(sensors)
    direct = read_direct_snapshots(db, as_of=as_of, sensors=ids, max_sync_lag=max_sync_lag)
    fields = read_field_evidence(db, as_of=as_of, sensors=ids)
    quality = read_quality_checkpoints(db, as_of=as_of)
    # Use the same BLE checkpoint/error isolation as the previous Admin path.
    for sensor_id, field in fields.items():
        if field.ble_checkpoint_error is not None:
            quality.pop((sensor_id, "ble"), None)
        elif field.ble_quality is not None:
            quality[(sensor_id, "ble")] = StoredQuality(field.ble_quality.report, False)
    return direct, fields, quality


def iso(value):
    return utc(value).isoformat(timespec="microseconds") if value is not None else None


def active_reasons(direct: DirectSnapshot, field: FieldEvidence, assessment: SensorAssessment):
    reasons = []

    def add(code, mode, need, state, *, metric=None, activated=None, confirmed=None, version=None, evidence=None):
        # This is a stable scope/code key, NOT an activation episode ID for C-07.
        key = ":".join(part for part in (mode, metric, code) if part is not None)
        reasons.append({"reason_key": key, "code": code, "mode": mode, "metric": metric,
                        "need": need, "state": state, "activated_at": iso(activated),
                        "confirmed_at": iso(confirmed), "rule_version": version, "evidence": evidence})

    if direct.reason is not None:
        add(direct.reason.value, "direct", direct.need_level, "CAUTION", version=ANALYSIS_RULE_VERSION,
            evidence={"last_measured_at": iso(direct.last_direct_at),
                      "checked_at": iso(direct.checked_at), "latest_available": direct.latest_available,
                      "threshold_seconds": SETTINGS.direct_stale_seconds if direct.reason.value == "DIRECT_STALE" else SETTINGS.direct_delayed_seconds})
    if field.ble_reason:
        repeated = field.ble_reason == "BLE_NO_OBSERVATION_REPEATED"
        add(field.ble_reason, "ble", "HIGH" if repeated else "MEDIUM",
            "INSPECTION_CANDIDATE" if repeated else "CAUTION", version=ANALYSIS_RULE_VERSION)
    if field.ble_data_reason:
        add(field.ble_data_reason, "ble", "MEDIUM", "CAUTION", metric="TIMESTAMP",
            version=ANALYSIS_RULE_VERSION,
            evidence={"measured_at": iso(field.ble_measurement.measured_at),
                      "observed_at": iso(field.ble_measurement.observed_at),
                      "age_ms": field.ble_measurement.age // timedelta(milliseconds=1),
                      "threshold_seconds": SETTINGS.ble_stale_seconds})
    for scope, reason in assessment.quality_reasons:
        add(reason.code, scope.mode, reason.need_level, reason.state, metric=scope.metric,
            activated=reason.activated_at, confirmed=reason.confirmed_at,
            evidence=[{"measured_at": iso(item.measured_at), "evaluated_at": iso(item.evaluated_at),
                       "errors": list(item.errors), "ambiguous": item.ambiguous,
                       "value": str(item.value) if item.value is not None else None}
                      for item in reason.evidence])
    return reasons


def export_sensor(sensor, direct, field, quality, assessment, *, known_issues=()):
    reasons = active_reasons(direct, field, assessment)
    sources = {}
    for mode in MODES:
        stored = quality.get((sensor, mode))
        sources[mode] = ({"evaluated_at": iso(stored.report.evaluated_at),
                          "rule_version": stored.report.rule_version,
                          "bootstrap_incomplete": stored.bootstrap_incomplete}
                         if stored is not None else None)
    for reason in reasons:
        if reason["rule_version"] is None and (source := sources[reason["mode"]]) is not None:
            reason["rule_version"] = source["rule_version"]
    return {
        "sensor_id": sensor,
        "state": assessment.state,
        "recheck_need": assessment.need,
        "need_unavailable_reason": "INSUFFICIENT_DATA" if assessment.need is None else None,
        "insufficient_data": bool(assessment.missing),
        "missing_inputs": [item.export() for item in assessment.missing],
        "active_reasons": reasons,
        "known_issues": list(known_issues),
        "direct": {
            "latest_available": direct.latest_available,
            "last_measured_at": iso(direct.last_direct_at),
            "checked_at": iso(direct.checked_at),
            "failed_at": iso(direct.failed_at),
            "unavailable_reason": direct.unavailable_reason,
            "window_has_measurement": direct.window_has_measurement,
        },
        "field": {
            "last_qualified_ble_observed_at": iso(field.last_ble_observed_at),
            "ble_measurement_at": iso(field.ble_measurement.measured_at) if field.ble_measurement else None,
            "ble_measurement_observed_at": iso(field.ble_measurement.observed_at) if field.ble_measurement else None,
            "ble_checkpoint_at": iso(field.ble_checkpoint_at),
            "ble_checkpoint_error": field.ble_checkpoint_error,
            "last_completed_at": iso(field.last_completed_at),
            "field_gap_ms": field.field_gap_ms,
            "no_completion_history": field.no_completion_history,
            "gap_resolution_version": None,  # no durable source contract yet
        },
        "quality_sources": sources,
        # Never silently grant eligibility or treat unknown safety as unrestricted.
        "operation": {"status": "NOT_INTEGRATED", "gate": None, "accessible": None,
                      "safety_restriction": None, "version": None},
    }


def read_analysis_snapshot(db: sqlite3.Connection, *, sensors=SENSORS,
                           clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                           max_sync_lag: timedelta | None = None) -> dict:
    """Current internal server-only snapshot; no HTTP, writes or game side effects.

    If a transaction already exists, never commit or roll it back here. When
    no explicit lag is supplied, use the same configuration as Admin.
    """
    lag = configured_max_sync_lag() if max_sync_lag is None else max_sync_lag
    if lag is not None and lag <= timedelta(0):
        raise ValueError("Sync lag must be positive.")
    owns_read = not db.in_transaction
    if owns_read:
        db.execute("BEGIN")
    try:
        db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        now = utc(clock())
        direct, fields, quality = read_analysis_inputs(db, as_of=now, sensors=sensors, max_sync_lag=lag)
        known_issues = active_issue_scopes(db, as_of=now)
        return {
            "contract_version": CONTRACT_VERSION,
            "analysis_rule_version": ANALYSIS_RULE_VERSION,
            "analysis_policy": describe_policy(db),
            "evaluated_at": iso(now),
            "direct_max_sync_lag_seconds": lag.total_seconds() if lag is not None else None,
            "sensors": {
                sensor: export_sensor(sensor, status, fields[sensor], quality,
                                      evaluate_sensor(sensor, status, fields[sensor], quality),
                                      known_issues=known_issues.get(sensor, ()))
                for sensor, status in direct.items()
            },
        }
    finally:
        if owns_read:
            db.rollback()
