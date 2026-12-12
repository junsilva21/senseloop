"""Read the administrator JSON models from persisted analysis and session data."""

import hmac
import json
import os
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from analysis_policy import SETTINGS
from analysis_snapshot import configured_max_sync_lag, evaluate_sensor, read_analysis_inputs
from field_ble_quality_store import decode_field_ble_assessment
from sensor_analysis.ble_quality import assess_ble_quality
from history_database import connect_history_database
from known_sensor_issues import active_issue_scopes, read_registered_zero_rules
from map_read_model import sensor_map_status
from observation_retention import retention_table_exists
from sensor_analysis.history import SENSORS
from sensor_analysis.ble_timestamp import aware_timestamp
from sensor_measurement_history import compare_latest_measurements, read_measurement_history
from sensor_operations import (
    effective_state, operation_version, prepare_operations, read_operation, reconcile_campaigns, record_sensor_state,
)
from sensor_read_model import (
    ANALYSIS_RULE_VERSION, DirectSnapshot, FieldEvidence, has_table,
)
from session_reporting import GHOST_SCAN_REQUIRED_MS, read_uploads

FIELD_RECHECK_CODES = {"BLE_NO_OBSERVATION_REPEATED"}
HOUR_MS = 3_600_000


def iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds") if value is not None else None


@dataclass(frozen=True)
class AnalysisView:
    direct: DirectSnapshot
    field: FieldEvidence
    state: str
    need: str | None
    missing: list[str]
    reasons: list[dict]
    high_reasons: set[str]
    field_recheck_codes: set[str]
    known_issues: tuple[dict, ...] = ()


def analysis_views(db, stamp, sensors):
    direct, fields, quality = read_analysis_inputs(
        db, as_of=stamp, sensors=sensors, max_sync_lag=configured_max_sync_lag(),
    )
    return views_from_inputs(direct, fields, quality, known_issues=active_issue_scopes(db, as_of=stamp))


def views_from_inputs(direct, fields, quality, *, known_issues=None):
    views = {}
    for sensor, snapshot in direct.items():
        field = fields[sensor]
        assessment = evaluate_sensor(sensor, snapshot, field, quality)
        missing = [item.label for item in assessment.missing]
        reasons = []
        if snapshot.reason:
            stale = snapshot.reason == "DIRECT_STALE"
            threshold = SETTINGS.direct_stale_seconds if stale else SETTINGS.direct_delayed_seconds
            since = snapshot.last_direct_at + timedelta(seconds=threshold) if snapshot.last_direct_at else None
            # The history window ends before the collector finishes its HTTP request.
            actual = snapshot.confirmed_age.total_seconds() if snapshot.confirmed_age is not None else None
            reasons.append(reason_detail(snapshot.reason, since, snapshot.checked_at,
                                         ANALYSIS_RULE_VERSION, actual, threshold, "s"))
        if field.ble_reason:
            reasons.append(reason_detail(field.ble_reason, None, field.ble_checkpoint_at,
                                         ANALYSIS_RULE_VERSION))
        if field.ble_data_reason:
            measurement = field.ble_measurement
            reasons.append(reason_detail(
                measurement.reason, measurement.observed_at, measurement.observed_at,
                ANALYSIS_RULE_VERSION, measurement.age.total_seconds(), SETTINGS.ble_stale_seconds, "s",
                [f"{measurement.session_id}/{measurement.event_id}"],
            ))
        high = {"DIRECT_STALE"} if snapshot.reason == "DIRECT_STALE" else set()
        if field.ble_reason == "BLE_NO_OBSERVATION_REPEATED":
            high.add(field.ble_reason)
        recheck = set(FIELD_RECHECK_CODES)
        for scope, reason in assessment.quality_reasons:
            if reason.need_level == "HIGH":
                key = f"{scope.mode}/{scope.metric}/{reason.code}"
                high.add(key)
                if scope.mode == "ble":
                    recheck.add(key)
            latest = reason.evidence[-1] if reason.evidence else None
            refs = [ref for item in reason.evidence for ref in item.fingerprints]
            if scope.mode == "ble" and field.ble_quality is not None:
                references = field.ble_quality.references
                refs = ["/".join(references[ref]) if ref in references else ref for ref in refs]
            reasons.append(reason_detail(
                reason.code, reason.activated_at, reason.confirmed_at, quality[(sensor, scope.mode)].report.rule_version,
                float(latest.value) if latest and latest.value is not None else None,
                refs=refs,
                mode=scope.mode, metric=scope.metric,
            ))
        settings = tuple(known_issues.get(sensor, ())) if known_issues else ()
        views[sensor] = AnalysisView(snapshot, field, assessment.state, assessment.need, missing, reasons, high, recheck,
                                     settings)
    return views


def reason_detail(code, since, checked, rule, actual=None, threshold=None, unit=None,
                  refs=(), mode=None, metric=None):
    return {
        "code": code, "sinceAt": iso(since), "lastCheckedAt": iso(checked),
        "actualValue": actual, "thresholdValue": threshold, "unit": unit,
        "firstDetectedAt": iso(since), "lastConfirmedAt": iso(checked), "lastEvaluatedAt": iso(checked),
        "resolvedAt": None, "evidenceRefs": list(refs), "ruleVersion": rule,
        "mode": mode, "metric": metric,
    }


def mobile_latest(db, sensor, stamp):
    if not has_table(db, "mobile_history_windows"):
        return None, None
    checked = db.execute("""SELECT MAX(checked_at) FROM mobile_history_windows
        WHERE sensor=? AND checked_at<=? AND end_at<=?""", (sensor, iso(stamp), iso(stamp))).fetchone()[0]
    measured = None
    if has_table(db, "direct_history_assessments"):
        measured = db.execute("""SELECT MAX(measured_at) FROM direct_history_assessments
            WHERE sensor=? AND mode='mobile' AND evaluated_at<=? AND measured_at<=? AND input_errors='[]'""",
            (sensor, iso(stamp), iso(stamp))).fetchone()[0]
    return checked, measured


def gap_class(gap):
    if gap is None:
        return "NO_HISTORY"
    if gap == 0:
        return "NONE"
    if gap < 48 * HOUR_MS:
        return "LT_T"
    if gap < 96 * HOUR_MS:
        return "T_TO_2T"
    if gap < 144 * HOUR_MS:
        return "T2_TO_3T"
    return "GE_3T"


def sensor_summary(db, sensor, stamp, view, location, map_snapshot=None):
    snapshot, field = view.direct, view.field
    state, safety, reason, version, changed = read_operation(db, sensor)
    operation = effective_state(db, sensor, state, view.high_reasons, view.field_recheck_codes)
    version = operation_version(db, sensor, state, operation, version, view.high_reasons)
    _, mobile = mobile_latest(db, sensor, stamp)
    map_sync = sensor_map_status(map_snapshot, sensor) if map_snapshot is not None else None
    return {
        "sensorId": sensor, "locationName": location.locationName if location else None,
        "latitude": location.latitude if location else None, "longitude": location.longitude if location else None,
        "sensorState": view.state,
        "knownIssues": list(view.known_issues),
        "activeReasons": [{key: item[key] for key in ("code", "sinceAt", "lastCheckedAt")}
                          for item in view.reasons],
        "needLevel": view.need, "needUnavailableReason": "; ".join(view.missing) if view.need is None else None,
        "lastCompletedAt": iso(field.last_completed_at), "fieldGapMs": field.field_gap_ms,
        "noCompletionHistory": field.no_completion_history, "gapClass": gap_class(field.field_gap_ms),
        "operationState": operation, "safetyRestriction": (
            {"active": bool(safety), "reason": reason if safety else None, "version": version} if changed else None
        ),
        "latestAvailable": snapshot.latest_available, "latestUnavailableReason": snapshot.unavailable_reason,
        "lastMapSyncAt": map_sync["lastSeenAt"] if map_sync else None,
        "mapSync": {key: value for key, value in map_sync.items() if key != "byMode"} if map_sync else None,
        "lastHistorySyncAt": iso(snapshot.checked_at),
        "lastDirectMeasuredAt": iso(snapshot.last_direct_at), "lastMobileMeasuredAt": mobile,
        "lastBleObservedAt": iso(field.last_ble_observed_at),
        "evaluatedAt": iso(stamp), "analysisRuleVersion": ANALYSIS_RULE_VERSION, "operationVersion": version,
    }


def checkpoint_sensor_states(db_path, stamp):
    """Record observed analysis changes from the collector's known read snapshot."""
    with closing(connect_history_database(db_path)) as db, db:
        db.execute("BEGIN")
        views = analysis_views(db, stamp, SENSORS)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        write_sensor_states(db, stamp, views)


def write_sensor_states(db, stamp, views):
    """Share the publisher transaction with the reason history and queue ACKs."""
    prepare_operations(db)
    stored_at = iso(stamp)
    for sensor, view in views.items():
        previous = db.execute("SELECT evaluated_at FROM sensor_state_checkpoints WHERE sensor_id=?",
                              (sensor,)).fetchone()
        if previous and previous[0] > stored_at:
            continue
        state, _, _, _, changed_at = read_operation(db, sensor)
        # This evaluation predated an explicit administrator update.
        if changed_at and changed_at > stored_at:
            continue
        eligible = view.high_reasons & view.field_recheck_codes if state not in (
            "INSPECTION_PENDING", "UNAVAILABLE"
        ) else set()
        reconcile_campaigns(db, sensor, eligible, ANALYSIS_RULE_VERSION, stored_at)
        record_sensor_state(db, sensor_summary(db, sensor, stamp, view, None), reasons=view.reasons)


def measurement_series(history, field):
    if field == "temp":
        metrics = ("TEMP",)
    else:
        metrics = tuple(metric for metric in ("CO2", "ECO2")
                        if any(row.gas_kind == metric for row in history.measurements)) or ("CO2",)
    series = []
    gaps = []
    for metric in metrics:
        points = []
        for row in history.measurements:
            if metric != "TEMP" and row.gas_kind != metric:
                continue
            observed_field = row.temperature if metric == "TEMP" else row.gas
            issue = next(iter(row.input_errors), None) or observed_field.error
            points.append({
                "measuredAt": iso(row.measured_at), "value": (
                    float(observed_field.value) if observed_field.value is not None else None
                ),
                "valid": issue is None, "errorCode": issue, "recordId": row.fingerprint,
            })
        mode = history.mode.upper()
        series.append({
            "mode": mode, "metric": metric, "unit": "°C" if metric == "TEMP" else "ppm",
            "points": points, "latestMeasuredAt": max(
                (point["measuredAt"] for point in points if point["valid"] and point["measuredAt"]), default=None
            ),
            "dataCheckedAt": iso(history.checked_at),
        })
        gaps.extend({"mode": mode, "metric": metric, "startAt": iso(start),
                     "endAt": iso(end), "reason": "HISTORY_NOT_CHECKED"}
                    for start, end in history.missing_ranges)
        timed = [point["measuredAt"] for point in points if point["measuredAt"]]
        for start, end in history.confirmed:
            if not any(iso(start) <= measured < iso(end) for measured in timed):
                gaps.append({"mode": mode, "metric": metric, "startAt": iso(start),
                             "endAt": iso(end), "reason": "NO_SOURCE_MEASUREMENTS"})
    return series, gaps


def measurement_response(db, sensor, stamp, start, end, mode, field):
    histories = {
        source: read_measurement_history(db, sensor, mode=source, as_of=stamp, start=start, end=end)
        for source in (("direct", "mobile") if mode == "all" else (mode,))
    }
    series, gaps, comparisons = [], [], []
    for history in histories.values():
        values, missing = measurement_series(history, field)
        series.extend(values)
        gaps.extend(missing)
    if mode == "all":
        for item in compare_latest_measurements(histories["direct"], histories["mobile"]):
            if (item.metric == "TEMP") != (field == "temp"):
                continue
            direct, mobile = item.direct or item.nearby_direct, item.mobile
            comparable = item.direct is not None and item.unavailable_reason is None
            comparisons.append({
                "metric": item.metric, "directMode": "DIRECT", "mobileMode": "MOBILE",
                "directMeasuredAt": iso(direct.measured_at) if direct else None,
                "mobileMeasuredAt": iso(mobile.measured_at) if mobile else None,
                "deltaSeconds": (mobile.measured_at - direct.measured_at).total_seconds() if direct and mobile else None,
                "valueDifference": float(mobile.usable_value(item.metric) - direct.usable_value(item.metric))
                if comparable else None,
                "comparable": comparable, "reason": item.unavailable_reason,
            })
    return {
        "series": series, "gaps": gaps, "comparisons": comparisons,
        "complete": all(not history.missing_ranges for history in histories.values()),
        "checkedAt": iso(max((h.checked_at for h in histories.values() if h.checked_at), default=None)),
    }


def verification_summary(db, row, key):
    snapshot = json.loads(row["snapshot"])
    completion = snapshot.get("completion", {})
    receipt = snapshot.get("completionReceipt", {})
    submission = completion.get("submission", {})
    status = row["status"]
    outcome = submission.get("outcomeClaim")
    if status == "COMPLETED":
        outcome = "GHOST" if outcome == "NEGATIVE_COMPLETE" else "OBSERVED_COMPLETE"
    elif status in ("FAILED", "CANCELLED", "EXPIRED"):
        outcome = "FAILED" if status == "FAILED" else "INCOMPLETE"
    else:
        outcome = "PENDING"
    uploads = read_uploads(db, row["session_id"]) if has_table(db, "research_uploads") else []
    counts = Counter(upload["status"] for upload in uploads)
    pseudonym = hmac.new(key.encode(), row["user_id"].encode(), "sha256").hexdigest()[:24]
    observed = []
    if has_table(db, "observations"):
        observed = [
            stamp for (payload,) in db.execute(
                "SELECT payload FROM observations WHERE session_id=? AND reason IS NULL", (row["session_id"],)
            ) if (stamp := aware_timestamp(json.loads(payload).get("observedAt"))) is not None
        ]
    observed_range = {"from": iso(min(observed)), "to": iso(max(observed))} if observed else None
    return {
        "sessionId": row["session_id"], "sensorId": row["sensor_id"], "userPseudonym": pseudonym,
        "outcome": outcome, "status": status, "reasonCode": row["reason"],
        "processingPhase": "RECEIVING" if receipt and status in ("ACTIVE", "SUBMISSION_GRACE") else None,
        "startedAt": row["started_at"], "activeAt": row["gps_at"], "observedAtRange": observed_range,
        "receivedAt": completion.get("receivedAt", receipt.get("receivedAt")),
        **{field: completion.get(field) for field in ("storedAt", "verifiedAt", "completedAt")},
        "researchUploadSummary": {"total": len(uploads), "pending": counts["PENDING"],
                                  "succeeded": counts["SUCCEEDED"], "failed": counts["FAILED"],
                                  "unknown": counts["UNKNOWN"], "notAttempted": counts["NOT_ATTEMPTED"]},
        "detailUrl": "/admin/attempts/" + quote(row["session_id"], safe=""),
    }


def verification_detail(db, row, key, include_evidence):
    result = verification_summary(db, row, key)
    snapshot = json.loads(row["snapshot"])
    completion = snapshot.get("completion", {})
    submitted = completion.get("submission", {})
    settings = snapshot.get("settings", {})
    manifest = submitted.get("observationManifest", {})
    uploads = read_uploads(db, row["session_id"]) if has_table(db, "research_uploads") else []
    observations = (
        db.execute("""SELECT event_id, payload, qualification, reason FROM observations
            WHERE session_id=? ORDER BY event_id""", (row["session_id"],)).fetchall()
        if has_table(db, "observations") else []
    )
    audit = {
        event_id: {"receivedAt": received, "storedAt": stored, "verifiedAt": verified,
                   "ghostConflict": conflict}
        for event_id, received, stored, verified, conflict in db.execute(
            """SELECT event_id, received_at, stored_at, verified_at, ghost_conflict
               FROM observation_audit WHERE session_id=?""", (row["session_id"],))
    } if has_table(db, "observation_audit") else {}
    compacted = {}
    if retention_table_exists(db):
        has_inputs = has_table(db, "field_ble_inputs")
        join_inputs = "LEFT JOIN field_ble_inputs USING(session_id,event_id)" if has_inputs else ""
        compacted = dict(db.execute(
            f"""SELECT event_id, {"assessment_json" if has_inputs else "NULL"}
                FROM observation_raw_retention {join_inputs} WHERE session_id=?""", (row["session_id"],),
        ))
    events = []
    accepted_ids = set()
    zero_rules = read_registered_zero_rules(db, "ble") if observations else {}
    for event_id, payload, qualification, reason in observations:
        event = json.loads(payload)
        if reason is None:
            accepted_ids.add(event_id)
        if event_id in compacted:
            assessed = decode_field_ble_assessment(compacted[event_id])
        elif qualification == "ACTIVE_QUALIFIED" and reason is None:
            assessed = assess_ble_quality(event, snapshot.get("sensorBinding"), row["session_id"],
                                          zero_rules=zero_rules)
        else:
            assessed = None
        measurement_id, validity, errors = None, None, None
        if assessed is not None:
            if assessed.measured_at is not None:
                measurement_id = f"{assessed.sensor}@{int(assessed.measured_at.timestamp())}"
            validity = {
                "measuredAt": not assessed.input_errors,
                "temp": assessed.temperature.error is None,
                "co2": assessed.gas.error is None,
            }
            if assessed.humidity is not None:
                humidity_error = assessed.humidity.error
                validity["humidity"] = False if humidity_error == "KNOWN_ZERO" else None
                errors = {"humidity": humidity_error}
        events.append({
            "eventId": event_id, "phase": event.get("phase"), "observedAt": event.get("observedAt"),
            "measuredAt": event.get("measuredAt"), "ruleVersion": event.get("ruleVersion"),
            "reasonCode": reason, **audit.get(event_id, {}),
            "targetObserved": event.get("targetObserved"), "packetParsed": event.get("packetParsed"),
            "qualification": qualification, "storeStatus": "REJECTED" if reason else "STORED",
            "rawAvailable": event_id not in compacted,
            "measurementId": measurement_id, "measurementValidity": validity,
            "measurementErrors": errors,
            "clientUploadIds": [item["clientUploadId"] for item in uploads if measurement_id is not None
                                and item["measurementId"] == measurement_id],
        })
    missing = sorted(set(manifest.get("eventIds", ())) - accepted_ids)
    termination = snapshot.get("termination", {})
    outcome_codes = [row["reason"]] if row["reason"] else []
    if row["status"] == "COMPLETED":
        outcome_codes.append(submitted.get("outcomeClaim"))
    result.update({
        "gpsDeadlineAt": row["gps_deadline"], "gpsReceivedAt": row["gps_at"],
        "activeDeadlineAt": row["active_deadline"], "submissionDeadlineAt": row["submission_deadline"],
        "gpsReceiptProof": row["gps_at"],
        **{field: submitted.get(field) for field in (
            "totalValidScanMs", "qualifiedNegativeScanMs", "miningActiveMs", "finalHp",
        )},
        "observationQualifications": {
            "preActiveObserved": any(e["qualification"] == "PRE_ACTIVE_GHOST_EXCLUSION" for e in events),
            "sessionTargetObserved": any(e["targetObserved"] and e["storeStatus"] == "STORED" for e in events),
            "activeQualifiedObserved": any(e["qualification"] == "ACTIVE_QUALIFIED" for e in events),
        },
        "observedEventRefs": events if include_evidence else [],
        "cancelledAt": snapshot.get("cancelledAt"),
        "ghostConflictCount": sum(bool(e.get("ghostConflict")) for e in events),
        "deviceStopReason": termination.get("reasonCode"),
        "gpsValidation": {
            "coordinateProof": snapshot.get("gpsCoordinateProof"),
            "generalSatisfied": (submitted["totalValidScanMs"] >= settings.get("minScanMs", 30_000)
                                 if "totalValidScanMs" in submitted else None),
            "strictSatisfiedOrInternalOnly": (
                submitted["qualifiedNegativeScanMs"] >= snapshot.get(
                    "ghostScanRequiredMs", GHOST_SCAN_REQUIRED_MS if "miningDamageUnitsPerMs" in settings else 75_000
                ) if submitted.get("outcomeClaim") == "NEGATIVE_COMPLETE" else None
            ),
            "qualityPauses": None, "exitReason": termination.get("reasonCode"),
        },
        "completionEvidence": {
            "manifestComplete": manifest.get("complete") and not missing if manifest else None,
            "missingEventIds": missing, "reconciliationDeadlineAt": completion.get("reconciliationDeadlineAt"),
        },
        "outcomeDecision": {"reasonCodes": [code for code in outcome_codes if code],
                            "verifiedAt": completion.get("verifiedAt"), "ruleVersion": settings.get("ruleVersion")},
        "researchUploads": uploads, "pseudonymousActor": result["userPseudonym"],
        "administratorAudit": snapshot.get("safetyCancellation"),
        "startSnapshot": snapshot.get("startAudit"),
        "coordinateVersion": snapshot.get("sensorBinding", {}).get("coordinateVersion"),
        "drawResult": snapshot.get("drawResult"),
        "temperatureBasisVersion": snapshot.get("temperatureBasisVersion"),
        "temperatureDecision": snapshot.get("temperatureDecision"),
        "reward": completion.get("reward") if row["status"] == "COMPLETED" else None,
    })
    result["cooldownUntil"] = result["reward"]["cooldownUntil"] if result["reward"] else None
    if include_evidence:
        result["rawAvailable"] = bool(observations) and not missing and not compacted
        result["gpsReceiptProof"] = json.loads(row["gps_request"]) if row["gps_request"] else None
    return result
