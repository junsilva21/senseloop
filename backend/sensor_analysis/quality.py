"""FR-15~17: independent, path-specific measurement quality evaluation.

Input is the original, persisted preprocessing decisions (HistoryRow), restricted
to the sensor/path and query window actually collected by the caller. Replay
does not revalidate old packets using today's clock. The caller must retain the
decision history (or an equivalent durable checkpoint) across evaluations.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import groupby
from typing import Iterable

from analysis_policy import SETTINGS
from sensor_analysis.history import HistoryRow, SENSORS, history_row_fingerprint

RULE_VERSION = SETTINGS.rule_version("measurement-quality-2026-11-24")
ERROR_WINDOW = timedelta(seconds=SETTINGS.quality_error_window_seconds)
REQUIRED_SAMPLES = SETTINGS.quality_required_samples


@dataclass(frozen=True, order=True)
class QualityScope:
    sensor: str
    mode: str
    metric: str


@dataclass(frozen=True)
class QualityEvidence:
    measured_at: datetime | None
    evaluated_at: datetime
    fingerprints: tuple[str, ...]
    errors: tuple[str, ...] = ()
    value: Decimal | None = None
    ambiguous: bool = False

    @property
    def valid(self) -> bool:
        return not self.errors and not self.ambiguous

    @property
    def invalid(self) -> bool:
        return bool(self.errors) and not self.ambiguous


@dataclass(frozen=True)
class QualityReason:
    code: str
    state: str
    need_level: str
    activated_at: datetime
    confirmed_at: datetime
    evidence: tuple[QualityEvidence, ...]


@dataclass(frozen=True)
class QualityTransition:
    scope: QualityScope
    code: str
    action: str
    at: datetime
    evidence: tuple[QualityEvidence, ...]


@dataclass(frozen=True)
class QualitySnapshot:
    scope: QualityScope
    latest: tuple[QualityEvidence, ...]
    reasons: tuple[QualityReason, ...]


@dataclass(frozen=True)
class QualityReport:
    evaluated_at: datetime
    snapshots: dict[QualityScope, QualitySnapshot]
    transitions: tuple[QualityTransition, ...]
    rule_version: str = RULE_VERSION


@dataclass
class _Tracker:
    samples: dict[datetime, QualityEvidence] = field(default_factory=dict)
    reasons: dict[str, QualityReason] = field(default_factory=dict)


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamps are required.")
    return value.astimezone(timezone.utc)


def _merge(old: QualityEvidence, new: QualityEvidence) -> QualityEvidence:
    # A different raw record at the same measured time never makes a new
    # independent measurement. Contradictory values cannot prove recovery.
    conflict = (
        old.ambiguous or new.ambiguous or old.valid != new.valid
        or (old.valid and new.valid and old.value != new.value)
    )
    return QualityEvidence(
        old.measured_at, max(old.evaluated_at, new.evaluated_at),
        tuple(sorted(set(old.fingerprints + new.fingerprints))),
        tuple(sorted(set(old.errors + new.errors))),
        old.value if old.value == new.value else None, conflict,
    )


def _record(tracker: _Tracker, evidence: QualityEvidence) -> None:
    stamp = evidence.measured_at
    existing = tracker.samples.get(stamp)
    tracker.samples[stamp] = _merge(existing, evidence) if existing else evidence
    # Only the required latest distinct timestamps can affect the next decision.
    if len(tracker.samples) > REQUIRED_SAMPLES:
        del tracker.samples[min(tracker.samples)]


def _latest(tracker: _Tracker) -> tuple[QualityEvidence, ...]:
    return tuple(tracker.samples[stamp] for stamp in sorted(tracker.samples))


def _activate(tracker, scope, code, evidence, at, transitions, *, persistent=False):
    old = tracker.reasons.get(code)
    if old is not None and old.evidence == evidence:
        return
    tracker.reasons[code] = QualityReason(
        code, "INSPECTION_CANDIDATE" if persistent else "CAUTION",
        "HIGH" if persistent else "MEDIUM", old.activated_at if old else at, at, evidence,
    )
    if old is None:
        transitions.append(QualityTransition(scope, code, "ACTIVATED", at, evidence))


def _clear(tracker, scope, code, evidence, at, transitions):
    if code in tracker.reasons:
        del tracker.reasons[code]
        transitions.append(QualityTransition(scope, code, "CLEARED", at, evidence))


def _evaluate_fields(tracker, scope, at, transitions, recovery_exclusions=()):
    latest = _latest(tracker)
    if not latest:
        return
    newest = latest[-1]
    if newest.invalid:
        _activate(tracker, scope, "MEASUREMENT_ERROR", (newest,), at, transitions)
    elif newest.valid and newest.measured_at not in recovery_exclusions:
        _clear(tracker, scope, "MEASUREMENT_ERROR", (newest,), at, transitions)
    # An ambiguous same-time input cannot clear a previously confirmed warning.

    if len(latest) != REQUIRED_SAMPLES:
        return
    if all(item.invalid for item in latest) and all(
        at - ERROR_WINDOW <= item.measured_at <= at for item in latest
    ):
        _activate(tracker, scope, "PERSISTENT_MEASUREMENT_ERROR", latest,
                  at, transitions, persistent=True)
    elif all(item.valid and item.measured_at not in recovery_exclusions for item in latest):
        previous = tracker.reasons.get("PERSISTENT_MEASUREMENT_ERROR")
        if previous is not None and latest[0].measured_at > previous.evidence[-1].measured_at:
            _clear(tracker, scope, "PERSISTENT_MEASUREMENT_ERROR", latest, at, transitions)
    # No data or an aged-out window never clears a persistent reason.


def evaluate_measurement_quality(
    rows: Iterable[HistoryRow], *, as_of: datetime,
    previous: QualityReport | None = None,
) -> QualityReport:
    """Replay first assessments in availability order and use actual measurement
    time for the latest independent samples. No external I/O or game-state change.

    A future/unknown timestamp is a separate warning, never a synthesized
    independent sample. Unconfirmed gas kind remains its own path/metric.
    The ten-minute promotion window includes its exact left boundary.
    New promotions occur on accepted assessment batches, not on empty ticks.
    Same-time contradictory samples are ambiguous, not proof of error/recovery.
    When continuing from a checkpoint, the caller must supply only previously
    unprocessed fingerprints in chronological acceptance order. Only new
    transitions are returned.
    """
    as_of = _utc(as_of)
    ordered = sorted(
        (row for row in rows if _utc(row.evaluated_at) <= as_of),
        key=lambda row: (_utc(row.evaluated_at), history_row_fingerprint(row.raw)),
    )
    # Field BLE is a reconstructed view of all stored observations as of
    # this query. An independently measured timestamp with contradictory
    # variants cannot prove recovery, even if a variant arrived later.
    # Keep original activation chronology; never erase an already observed
    # persistent error merely because a later conflict invalidates a sample.
    # Research paths retain their existing durable checkpoint semantics.
    variants = defaultdict(set)
    for row in ordered:
        if (row.mode != "ble" or row.sensor not in SENSORS
                or row.input_errors or row.measured_at is None):
            continue
        gas_metric = row.gas_kind if row.gas_kind in ("CO2", "ECO2") else "GAS_UNKNOWN"
        for metric, item in (("TEMP", row.temperature), (gas_metric, row.gas)):
            valid = item.error is None and item.value is not None
            variants[(QualityScope(row.sensor, row.mode, metric), _utc(row.measured_at))].add(
                (valid, item.value if valid else None)
            )
    recovery_exclusions = defaultdict(set)
    for (scope, stamp), values in variants.items():
        if len(values) > 1:
            recovery_exclusions[scope].add(stamp)
    seen = set()
    trackers = defaultdict(_Tracker)
    transitions = []
    latest_timestamp = {}
    if previous is not None:
        if previous.rule_version != RULE_VERSION or previous.evaluated_at > as_of:
            raise ValueError("Incompatible quality checkpoint.")
        if any(_utc(row.evaluated_at) < previous.evaluated_at for row in ordered):
            raise ValueError("Quality acceptance time precedes the checkpoint.")
        for scope, snapshot in previous.snapshots.items():
            trackers[scope] = _Tracker(
                {item.measured_at: item for item in snapshot.latest},
                {reason.code: reason for reason in snapshot.reasons},
            )
            if scope.metric == "TIMESTAMP" and snapshot.latest:
                latest_timestamp[scope] = snapshot.latest[-1].measured_at

    for at, batch in groupby(ordered, key=lambda row: _utc(row.evaluated_at)):
        touched = set()
        timestamp_errors = defaultdict(list)
        valid_timestamps = {}
        for row in batch:
            if row.sensor not in SENSORS or row.mode not in ("direct", "mobile", "ble"):
                continue
            fingerprint = history_row_fingerprint(row.raw)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            measured = _utc(row.measured_at) if row.measured_at is not None else None
            time_scope = QualityScope(row.sensor, row.mode, "TIMESTAMP")
            time_errors = tuple(error for error in row.input_errors
                                if error in ("INVALID_TIMESTAMP", "FUTURE_TIMESTAMP"))
            if time_errors or measured is None:
                timestamp_errors[time_scope].append(QualityEvidence(
                    measured, at, (fingerprint,), time_errors or ("INVALID_TIMESTAMP",),
                ))
                continue
            if row.input_errors:
                continue
            evidence = QualityEvidence(measured, at, (fingerprint,))
            if time_scope not in valid_timestamps or measured > valid_timestamps[time_scope].measured_at:
                valid_timestamps[time_scope] = evidence
            gas_metric = row.gas_kind if row.gas_kind in ("CO2", "ECO2") else "GAS_UNKNOWN"
            for metric, item in (("TEMP", row.temperature), (gas_metric, row.gas)):
                scope = QualityScope(row.sensor, row.mode, metric)
                errors = (item.error,) if item.error else (() if item.value is not None else ("MISSING",))
                _record(trackers[scope], QualityEvidence(
                    measured, at, (fingerprint,), errors, item.value,
                ))
                touched.add(scope)

        for scope in sorted(set(timestamp_errors) | set(valid_timestamps)):
            tracker = trackers[scope]
            valid = valid_timestamps.get(scope)
            prior = latest_timestamp.get(scope)
            # Missing time cannot be ordered by a made-up measured_at. An
            # error in the same assessment batch wins; only later newly
            # confirmed measurement time can recover this warning.
            if timestamp_errors[scope]:
                _activate(tracker, scope, "TIMESTAMP_ERROR",
                          tuple(timestamp_errors[scope]), at, transitions)
            elif valid is not None and (prior is None or valid.measured_at > prior):
                _clear(tracker, scope, "TIMESTAMP_ERROR", (valid,), at, transitions)
            if valid is not None and (prior is None or valid.measured_at > prior):
                latest_timestamp[scope] = valid.measured_at
                _record(tracker, valid)

        for scope in sorted(touched):
            _evaluate_fields(trackers[scope], scope, at, transitions, recovery_exclusions[scope])

    # Advancing the clock without a new assessment does not create a new
    # measurement, promote stale data, or erase a confirmed reason.

    return QualityReport(as_of, {
        scope: QualitySnapshot(scope, _latest(tracker), tuple(tracker.reasons.values()))
        for scope, tracker in sorted(trackers.items())
    }, tuple(transitions))
