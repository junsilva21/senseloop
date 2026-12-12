"""FR-27/42/43: durable lifecycle of independently evaluated analysis reasons.

Consumes the shared classification, not a second classifier or an operation Gate.
Only trusted source-specific recovery can close an episode. No source/API/game
writes, and no implicit commit. The scheduler is the intended sole publisher.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from analysis_policy import SETTINGS
from analysis_snapshot import (
    configured_max_sync_lag, evaluate_sensor, export_sensor, iso, read_analysis_inputs,
)
from direct_history_pipeline import saved_result, utc
from sensor_read_model import ANALYSIS_RULE_VERSION, has_table, managed_sensors
from field_ble_quality_store import observation_rows
from known_sensor_issues import active_issue_scopes
from measurement_quality_store import _evidence_list
from sensor_analysis.history import SENSORS, RULE_VERSION as INPUT_VERSION
from sensor_analysis.ble_quality import BLE_INPUT_RULE_VERSION
from sensor_analysis.ble_timestamp import BLE_STALE_AFTER
from sensor_analysis.negative_evidence import match_legacy_negative_sources, read_negative_retractions
from sensor_analysis.quality import ERROR_WINDOW, REQUIRED_SAMPLES, QualityScope

class ReasonHistorySnapshotChanged(RuntimeError):
    """The prepared worker snapshot no longer matches the committed sources."""


STORE_VERSION = "analysis-reason-history-1"
_CONFIGURED_LAG = object()
DIRECT_CODES = {"DIRECT_DELAYED", "DIRECT_STALE"}
NEGATIVE_CODES = {"BLE_NO_OBSERVATION_SINGLE", "BLE_NO_OBSERVATION_REPEATED"}
QUALITY_CODES = {"MEASUREMENT_ERROR", "PERSISTENT_MEASUREMENT_ERROR", "TIMESTAMP_ERROR"}
LEGACY_SOURCE_UNIDENTIFIED = "LEGACY_NEGATIVE_SOURCE_UNIDENTIFIED"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _dicts(cursor):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor]


def _stamp(value):
    return datetime.fromisoformat(value) if value is not None else None


def _later(new, old):
    return new is not None and (old is None or _stamp(new) > _stamp(old))


def _prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_reason_evaluations (
        sensor_id TEXT PRIMARY KEY, evaluated_at TEXT NOT NULL,
        store_version TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_reason_episodes (
        episode_id INTEGER PRIMARY KEY, sensor_id TEXT NOT NULL,
        reason_key TEXT NOT NULL, code TEXT NOT NULL, mode TEXT NOT NULL, metric TEXT,
        first_detected_at TEXT NOT NULL, last_confirmed_at TEXT,
        last_evaluated_at TEXT NOT NULL, cleared_at TEXT,
        certainty TEXT NOT NULL, initial_json TEXT NOT NULL,
        confirmed_json TEXT NOT NULL, recovery_json TEXT
    )""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS analysis_reason_one_open
        ON analysis_reason_episodes(sensor_id,reason_key) WHERE cleared_at IS NULL""")
    db.execute("""CREATE INDEX IF NOT EXISTS analysis_reason_episode_sensor
        ON analysis_reason_episodes(sensor_id,first_detected_at,episode_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_reason_events (
        event_id INTEGER PRIMARY KEY, episode_id INTEGER NOT NULL,
        sensor_id TEXT NOT NULL, evaluated_at TEXT NOT NULL,
        action TEXT NOT NULL, before_json TEXT, after_json TEXT,
        assessment_json TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS analysis_reason_event_sensor
        ON analysis_reason_events(sensor_id,evaluated_at DESC,event_id DESC)""")


def _config(max_sync_lag):
    # Record the applied constants, not an editable second set of parameters.
    return {"analysis_rule_version": ANALYSIS_RULE_VERSION,
            "input_rule_version": INPUT_VERSION, "ble_input_rule_version": BLE_INPUT_RULE_VERSION,
            "direct_max_sync_lag_seconds": max_sync_lag.total_seconds() if max_sync_lag else None,
            "direct_delayed_seconds": SETTINGS.direct_delayed_seconds,
            "direct_stale_seconds": SETTINGS.direct_stale_seconds,
            "ble_stale_seconds": BLE_STALE_AFTER.total_seconds(),
            "error_window_seconds": ERROR_WINDOW.total_seconds(),
            "required_samples": REQUIRED_SAMPLES,
            "negative_window_seconds": SETTINGS.negative_window_seconds,
            "negative_independent_seconds": SETTINGS.negative_independent_seconds,
            "negative_required_events": 2}


def _sample(item, references):
    result = {"measured_at": iso(item.measured_at), "evaluated_at": iso(item.evaluated_at),
              "fingerprints": list(item.fingerprints), "errors": list(item.errors),
              "value": str(item.value) if item.value is not None else None,
              "ambiguous": item.ambiguous, "valid": item.valid}
    # Protected internal source IDs only, never user identity/token/reward.
    result["field_refs"] = [{"session_id": references[fp][0], "event_id": references[fp][1]}
                            for fp in item.fingerprints if fp in references]
    return result


def _direct_proof(db, sensor, direct, as_of):
    result = {"last_measured_at": iso(direct.last_direct_at), "checked_at": iso(direct.checked_at),
              "latest_available": direct.latest_available, "window_has_measurement": direct.window_has_measurement,
              "coverage_end_at": None, "window_key": None, "age_ms": None}
    if not has_table(db, "direct_history_windows"):
        return result
    row = db.execute("""SELECT last_direct_at,checked_at,reason,end_at,window_key
        FROM direct_history_windows WHERE sensor=? AND checked_at<=? AND end_at<=?
        ORDER BY end_at DESC,checked_at DESC,window_key DESC LIMIT 1""",
        (sensor, as_of.isoformat(), as_of.isoformat())).fetchone()
    if row is not None:
        actual = saved_result(db, sensor, row[4], row[:3])
        result.update(coverage_end_at=iso(datetime.fromisoformat(row[3])), window_key=row[4],
                      last_measured_at=iso(actual.last_direct_at),
                      age_ms=actual.status.age // timedelta(milliseconds=1) if actual.status.age is not None else None)
    return result


def _field_proof(db, sensor, field):
    measurement = field.ble_measurement
    observed = iso(field.last_ble_observed_at)
    observation_ref = None
    if observed is not None:
        if field.ble_checkpoint_at is not None and has_table(db, "field_ble_inputs"):
            found = db.execute("""SELECT session_id,event_id FROM field_ble_inputs
                WHERE sensor=? AND observed_at=? ORDER BY session_id,event_id LIMIT 1""",
                (sensor, observed)).fetchone()
            if found:
                observation_ref = {"session_id": found[0], "event_id": found[1]}
        elif field.ble_checkpoint_at is None:
            from sensor_analysis.ble_timestamp import aware_timestamp
            candidates = []
            for _, session, raw, _ in observation_rows(db, (sensor,)):
                event = json.loads(raw)
                stamp = aware_timestamp(event.get("observedAt"))
                event_id = event.get("eventId")
                if stamp is not None and iso(stamp) == observed and isinstance(event_id, str):
                    candidates.append((session, event_id))
            if candidates:
                session, event_id = min(candidates)
                observation_ref = {"session_id": session, "event_id": event_id}
    return {
        "observed_at": observed, "observation_ref": observation_ref,
        "checkpoint_at": iso(field.ble_checkpoint_at),
        "negative_count": field.negative_count,  # all admitted after last observation, not just in-window independents
        "last_negative_performed_at": iso(field.last_negative_performed_at),
        "last_negative_confirmed_at": iso(field.last_negative_confirmed_at),
        "measurement": ({"session_id": measurement.session_id, "event_id": measurement.event_id,
                         "measured_at": iso(measurement.measured_at),
                         "observed_at": iso(measurement.observed_at),
                         "age_ms": measurement.age // timedelta(milliseconds=1)}
                        if measurement else None),
    }


def _metric_threshold(metric, mode):
    if metric == "TIMESTAMP":
        return {"future_seconds":0 if mode == "ble" else 30}
    if metric == "TEMP":
        return {"min":-40,"max":85,"unit":"°C","read_failure":-50,
                "known_zero_rule":BLE_INPUT_RULE_VERSION if mode == "ble" else INPUT_VERSION}
    if metric in ("CO2","ECO2","GAS_UNKNOWN"):
        return {"min":400,"max":64999,"unit":"ppm","read_failure":0,"saturation":65000}
    return None


def _reason_inputs(sensor, row, direct_proof, field_proof, quality, field, config):
    version = hashlib.sha256(_json(config).encode()).hexdigest()
    refs = field.ble_quality.references if field.ble_quality else {}
    reasons = {}
    for reason in row["active_reasons"]:
        code, mode, metric = reason["code"], reason["mode"], reason["metric"]
        source = quality.get((sensor, mode))
        payload = {**reason, "config_version": version, "config": config}
        if code in DIRECT_CODES:
            payload["evidence"] = {**direct_proof,
                                   "threshold_seconds": config[code.lower() + "_seconds"]}
            payload["confirmed_at"] = direct_proof["checked_at"]
        elif code in NEGATIVE_CODES:
            payload["evidence"] = {key: field_proof[key] for key in (
                "observed_at", "negative_count", "last_negative_performed_at", "last_negative_confirmed_at")}
            payload["evidence"]["threshold"] = {
                "window_seconds": config["negative_window_seconds"],
                "events": config["negative_required_events"],
                "same_user_interval_seconds": config["negative_independent_seconds"],
            }
            payload["evidence"].update(field.negative_proof or {"source_refs": "SUMMARY_ONLY"})
            payload["confirmed_at"] = field_proof["last_negative_confirmed_at"]
        elif code == "BLE_DATA_STALE":
            payload["evidence"] = {**field_proof["measurement"], "threshold_seconds": BLE_STALE_AFTER.total_seconds()}
            payload["confirmed_at"] = field_proof["measurement"]["observed_at"]
        elif code in QUALITY_CODES and source is not None:
            scope = source.report.snapshots.get(QualityScope(sensor, mode, metric))
            if scope is not None:
                matching = next(item for item in scope.reasons if item.code == code)
                payload["evidence"] = {"samples": [_sample(item, refs if mode == "ble" else {})
                                                  for item in matching.evidence],
                                       "threshold": {"required_samples": REQUIRED_SAMPLES,
                                                     "error_window_seconds": ERROR_WINDOW.total_seconds()}
                                       if code == "PERSISTENT_MEASUREMENT_ERROR" else
                                       {"metric": metric},
                                       "current_metric_policy": _metric_threshold(metric,mode)}
        reasons[reason["reason_key"]] = payload
    return reasons


def _trusted(reason, direct, field, quality, sensor, ble_ok):
    if reason["mode"] == "ble" and not ble_ok:
        return False
    if reason["code"] in DIRECT_CODES:
        return direct["latest_available"] and direct["age_ms"] is not None
    if reason["code"] in QUALITY_CODES:
        stored = quality.get((sensor, reason["mode"]))
        return stored is not None and not stored.bootstrap_incomplete
    if reason["code"] in NEGATIVE_CODES:
        return field["last_negative_performed_at"] is not None
    return True


def _quality_clear_event(db, sensor, old, quality, field, as_of, before=None):
    """Use the source's explicit recovery when it occurred between analysis ticks."""
    mode, metric, code = old["mode"], old["metric"], old["code"]
    stored = quality.get((sensor, mode))
    after = old["confirmed_at"]
    if (after is None or stored is None or stored.bootstrap_incomplete
            or stored.report.rule_version != old["rule_version"]):
        return None
    until = min(iso(as_of), before) if before else iso(as_of)
    candidates = []
    if mode == "ble":
        if field.ble_checkpoint_at is not None and has_table(db, "field_ble_transitions"):
            for (raw,) in db.execute("""SELECT payload_json FROM field_ble_transitions
                WHERE sensor=? AND evaluated_at>? AND evaluated_at<=?
                ORDER BY evaluated_at,ordinal""", (sensor,after,until)):
                payload = json.loads(raw)
                event = payload["transition"]
                if (event["scope"]["metric"] == metric and event["code"] == code
                        and event["action"] == "CLEARED" and payload["rule_version"] == old["rule_version"]):
                    candidates.append((event["at"],_evidence_list(event["evidence"]),payload["references"]))
        elif field.ble_quality is not None:
            for event in field.ble_quality.report.transitions:
                if (event.scope.metric == metric and event.code == code and event.action == "CLEARED"
                        and after < iso(event.at) <= until):
                    candidates.append((iso(event.at),event.evidence,field.ble_quality.references))
    elif has_table(db, "measurement_quality_transitions"):
        for stamp, raw in db.execute("""SELECT evaluated_at,evidence_json FROM measurement_quality_transitions
            WHERE sensor=? AND mode=? AND metric=? AND code=? AND action='CLEARED'
                AND rule_version=? AND evaluated_at>? AND evaluated_at<=? ORDER BY evaluated_at,id""",
            (sensor,mode,metric,code,old["rule_version"],after,until)):
            candidates.append((stamp,_evidence_list(json.loads(raw)),{}))
    if candidates:
        stamp, evidence, references = candidates[0]
        return {"cause":"SCOPE_QUALITY_RECOVERY","source_recovered_at":stamp,
                "evidence":{"samples":[_sample(item,references) for item in evidence],
                            "rule_version":old["rule_version"]}}
    return None


def _recovery(old, reasons, direct, field, quality, sensor, ble_ok, refs):
    code, mode, metric = old["code"], old["mode"], old["metric"]
    prior = old["evidence"]
    if mode == "ble" and not ble_ok:
        return None
    if code in DIRECT_CODES:
        if (not direct["latest_available"] or direct["age_ms"] is None
                or _later(prior["coverage_end_at"], direct["coverage_end_at"])
                or _later(prior["checked_at"], direct["checked_at"])):
            return None
        stale = reasons.get("direct:DIRECT_STALE")
        if code == "DIRECT_DELAYED" and stale is not None:
            return {"cause": "PROMOTED_TO_DIRECT_STALE", "evidence": stale["evidence"]}
        if _later(direct["last_measured_at"], prior["last_measured_at"]):
            return {"cause": "NEW_VALID_DIRECT", "evidence": direct}
        return None
    if code in NEGATIVE_CODES:
        repeated = reasons.get("ble:BLE_NO_OBSERVATION_REPEATED")
        if code == "BLE_NO_OBSERVATION_SINGLE" and repeated is not None:
            return {"cause": "PROMOTED_TO_REPEATED", "evidence": repeated["evidence"]}
        return None
    if code == "BLE_DATA_STALE":
        measured = field["measurement"]
        if (measured is not None and measured["age_ms"] < BLE_STALE_AFTER // timedelta(milliseconds=1)
                and _later(measured["observed_at"], prior["observed_at"])):
            return {"cause": "NEW_FRESH_BLE_MEASUREMENT", "evidence": measured}
        return None
    if code in QUALITY_CODES:
        stored = quality.get((sensor, mode))
        if stored is None or stored.bootstrap_incomplete or stored.report.rule_version != old["rule_version"]:
            return None
        scope = stored.report.snapshots.get(QualityScope(sensor, mode, metric))
        if scope is None or not scope.latest:
            return None
        samples = [_sample(item, refs if mode == "ble" else {}) for item in scope.latest]
        prior_samples = prior["samples"]
        if not prior_samples:
            return None
        last_measured = max((item["measured_at"] for item in prior_samples if item["measured_at"]), default=None)
        if code == "TIMESTAMP_ERROR":
            good = samples[-1:]
            valid = good[0]["valid"] and _later(good[0]["evaluated_at"], old["confirmed_at"])
        else:
            size = REQUIRED_SAMPLES if code == "PERSISTENT_MEASUREMENT_ERROR" else 1
            good = samples[-size:]
            valid = (len(good) == size and all(item["valid"] and _later(item["measured_at"], last_measured)
                                              for item in good))
        if valid:
            return {"cause": "SCOPE_QUALITY_RECOVERY", "evidence": {"samples": good,
                    "rule_version": stored.report.rule_version}}
    return None


def _event(db, episode_id, sensor, now, action, before, after, assessment):
    db.execute("""INSERT INTO analysis_reason_events
        (episode_id,sensor_id,evaluated_at,action,before_json,after_json,assessment_json)
        VALUES(?,?,?,?,?,?,?)""", (episode_id, sensor, now, action,
        _json(before) if before is not None else None, _json(after) if after is not None else None,
        _json(assessment)))


def _record_sensor(db, sensor, now, row, direct, field, quality, ble_ok, config):
    proof = _field_proof(db, sensor, field)
    reasons = _reason_inputs(sensor, row, direct, proof, quality, field, config)
    all_reasons = dict(reasons)
    assessment = {"state": row["state"], "recheck_need": row["recheck_need"],
                  "last_completed_at": row["field"]["last_completed_at"],
                  "field_gap_ms": row["field"]["field_gap_ms"],
                  "operation": row["operation"]["status"],
                  "insufficient_data": row["insufficient_data"]}
    previous = {item["reason_key"]: item for item in _dicts(db.execute(
        "SELECT * FROM analysis_reason_episodes WHERE sensor_id=? AND cleared_at IS NULL", (sensor,)))}
    for key, episode in previous.items():
        old = json.loads(episode["confirmed_json"])
        current = reasons.pop(key, None)
        trusted = current is not None and _trusted(current, direct, proof, quality, sensor, ble_ok)
        # A delayed source cannot move confirmation time back. When an
        # unrelated third negative is withdrawn, the original independent
        # pair remains confirmed even though its last verification is older.
        retracted = {}
        if ble_ok and old["code"] in NEGATIVE_CODES:
            retracted = read_negative_retractions(db, sensors=(sensor,), as_of=_stamp(now))
        if trusted and old["confirmed_at"] is not None:
            trusted = current["confirmed_at"] is not None and (
                _stamp(current["confirmed_at"]) >= _stamp(old["confirmed_at"])
                or old["evidence"].get("last_verified_session_id") in retracted)
        recovery = None
        hold_reason = None
        block_fallback = False
        # A recovery and second activation may occur between two ticks. Use
        # the source lifecycle or a new positive observation boundary, not
        # only equality of the final reason code.
        if old["code"] in QUALITY_CODES and (old["mode"] != "ble" or ble_ok):
            if current is None or (trusted and current["rule_version"] == old["rule_version"]
                                   and _later(current["activated_at"], old["confirmed_at"])
                                   and old["confirmed_at"] is not None):
                recovery = _quality_clear_event(db,sensor,old,quality,field,_stamp(now),
                                                current["activated_at"] if current else None)
        if ble_ok and old["code"] in NEGATIVE_CODES:
            # Retraction and genuine positive recovery are distinct reasons
            # to close an episode, even if the resulting code stays the same.
            prior = old["evidence"]
            withdrawn = next((retracted[s["session_id"]] for s in prior.get("sessions", ())
                              if s["session_id"] in retracted), None)
            legacy = prior.get("source_refs") == "SUMMARY_ONLY" and not prior.get("sessions")
            matched = None
            if legacy and retracted:
                matched = match_legacy_negative_sources(
                    db, sensor=sensor, code=old["code"], summary=prior,
                    evaluated_at=_stamp(episode["last_confirmed_at"]), retractions=retracted)
                if matched:
                    conflict = next((retracted[e.session_id] for e in matched if e.session_id in retracted), None)
                    if conflict:
                        withdrawn = {**conflict, "source_refs": "RECONSTRUCTED_LEGACY_SUMMARY",
                                     "sessions": [{"session_id": e.session_id,
                                                   "performed_at": iso(e.performed_at),
                                                   "stored_at": iso(e.stored_at),
                                                   "verified_at": iso(e.verified_at),
                                                   "qualified_scan_ms": e.qualified_scan_ms,
                                                   "required_scan_ms": e.required_scan_ms} for e in matched]}
                else:
                    # With a possible contradiction and no uniquely evidenced
                    # original session, do not replace the former proof with an
                    # unrelated currently active reason of the same code.
                    hold_reason = LEGACY_SOURCE_UNIDENTIFIED
                    block_fallback = True
                    trusted = False
            elif legacy and not trusted:
                hold_reason = LEGACY_SOURCE_UNIDENTIFIED
            if withdrawn:
                # Close only the episode supported by the withdrawn proof.
                # A remaining single or independent pair opens on its own proof.
                recovery = {"cause": "NEGATIVE_RETRACTED", "evidence": withdrawn}
            elif (prior["last_negative_performed_at"] is not None
                    and _later(proof["observed_at"], prior["last_negative_performed_at"])
                    and _later(proof["observed_at"], prior["observed_at"])):
                recovery = {"cause": "NEW_QUALIFIED_OBSERVATION",
                            "source_recovered_at": proof["observed_at"], "evidence": proof}
        if recovery is None and current is None and not block_fallback:
            recovery = _recovery(old, all_reasons, direct, proof, quality, sensor, ble_ok,
                                 field.ble_quality.references if field.ble_quality else {})
        if recovery is not None:
            recovery = {**recovery, "config":config, "config_version":hashlib.sha256(_json(config).encode()).hexdigest()}
            if current is not None:
                reasons[key] = current
            db.execute("""UPDATE analysis_reason_episodes SET cleared_at=?,last_evaluated_at=?,
                certainty='CLEARED',recovery_json=? WHERE episode_id=?""",
                (now, now, _json(recovery), episode["episode_id"]))
            _event(db, episode["episode_id"], sensor, now, "CLEARED", old, recovery, assessment)
        else:
            certainty = "CONFIRMED" if trusted else "UNCONFIRMED"
            confirmed = current if trusted else old
            db.execute("""UPDATE analysis_reason_episodes SET last_evaluated_at=?,last_confirmed_at=?,
                certainty=?,confirmed_json=? WHERE episode_id=?""",
                (now, now if trusted else episode["last_confirmed_at"], certainty, _json(confirmed), episode["episode_id"]))
            last_hold = None
            if not trusted and episode["certainty"] == "UNCONFIRMED":
                last = db.execute("""SELECT after_json FROM analysis_reason_events WHERE episode_id=? AND sensor_id=?
                    ORDER BY evaluated_at DESC,event_id DESC LIMIT 1""", (episode["episode_id"],sensor)).fetchone()
                if last and last[0]:
                    last_hold = json.loads(last[0]).get("unconfirmed_reason")
                if not ble_ok and last_hold == LEGACY_SOURCE_UNIDENTIFIED:
                    hold_reason = last_hold
            if (certainty != episode["certainty"] or (trusted and current != old)
                    or (not trusted and hold_reason != last_hold)):
                unconfirmed = {"certainty": certainty}
                if hold_reason is not None:
                    unconfirmed["unconfirmed_reason"] = hold_reason
                _event(db, episode["episode_id"], sensor, now,
                       "RECONFIRMED" if trusted else "UNCONFIRMED", old,
                       confirmed if trusted else unconfirmed, assessment)
    for key, reason in reasons.items():
        trusted = _trusted(reason, direct, proof, quality, sensor, ble_ok)
        # During a failed refresh a source may expose a stale/fallback reason.
        # It is not a new confirmed observation; keep existing episodes only.
        if reason["mode"] == "ble" and not ble_ok:
            continue
        payload = _json(reason)
        certainty = "CONFIRMED" if trusted else "UNCONFIRMED"
        id_ = db.execute("""INSERT INTO analysis_reason_episodes
            (sensor_id,reason_key,code,mode,metric,first_detected_at,last_confirmed_at,last_evaluated_at,
             certainty,initial_json,confirmed_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (sensor,key,reason["code"],reason["mode"],reason["metric"],now,now if trusted else None,
             now,certainty,payload,payload)).lastrowid
        _event(db,id_,sensor,now,"ACTIVATED" if trusted else "IMPORTED_UNCONFIRMED",None,reason,assessment)


def record_reason_history(db, *, as_of, sensors=SENSORS, max_sync_lag=_CONFIGURED_LAG,
                          ble_refresh_ok=True, expected_snapshot=None, publish_states=None):
    """Write episodes/events from one consistent shared evaluation.

    Caller holds BEGIN IMMEDIATE and owns commit/rollback. An optional expected
    worker snapshot prevents mixing an earlier read with newer source data.
    No backdating/replaying older evaluations into current history.
    """
    if not db.in_transaction:
        raise ValueError("Reason history requires a caller-owned write transaction.")
    as_of = utc(as_of)
    ids = managed_sensors(sensors)
    lag = configured_max_sync_lag() if max_sync_lag is _CONFIGURED_LAG else max_sync_lag
    if lag is not None and lag <= timedelta(0):
        raise ValueError("Sync lag must be positive.")
    now = iso(as_of)
    config = _config(lag)
    direct, fields, quality = read_analysis_inputs(db, as_of=as_of, sensors=ids, max_sync_lag=lag)
    known_issues = active_issue_scopes(db, as_of=as_of)
    rows = {s: export_sensor(s, direct[s], fields[s], quality,
                            evaluate_sensor(s, direct[s], fields[s], quality),
                            known_issues=known_issues.get(s, ())) for s in ids}
    if expected_snapshot is not None and rows != expected_snapshot["sensors"]:
        raise ReasonHistorySnapshotChanged("Analysis source changed before history publication; retry evaluation.")
    _prepare(db)
    for sensor, row in rows.items():
        prior = db.execute("SELECT evaluated_at,store_version FROM analysis_reason_evaluations WHERE sensor_id=?",
                           (sensor,)).fetchone()
        if prior is not None and prior[1] != STORE_VERSION:
            raise RuntimeError("Reason history version mismatch; migration required.")
        if prior is not None and prior[0] >= now:
            continue
        _record_sensor(db, sensor, now, row, _direct_proof(db,sensor,direct[sensor],as_of),
                       fields[sensor], quality,
                       ble_refresh_ok and fields[sensor].ble_checkpoint_error is None, config)
        db.execute("""INSERT INTO analysis_reason_evaluations(sensor_id,evaluated_at,store_version)
            VALUES(?,?,?) ON CONFLICT(sensor_id) DO UPDATE SET evaluated_at=excluded.evaluated_at""",
            (sensor,now,STORE_VERSION))
    if publish_states is not None and ble_refresh_ok:
        # Do not drop an active recheck campaign on an unreliable BLE refresh.
        publish_states(db, as_of, direct, fields, quality)
    return rows


def publish_reason_history(db, snapshot, *, ble_refresh_ok, ble_refresh_error, publish_states=None):
    """Optional callback for run_analysis_cycle(..., publish=...).

    Comparison and writes occur in the worker's acknowledgement transaction.
    Backend operation/history publisher integration is intentionally separate.
    """
    seconds = snapshot["direct_max_sync_lag_seconds"]
    record_reason_history(db, as_of=_stamp(snapshot["evaluated_at"]),
                          sensors=tuple(snapshot["sensors"]),
                          max_sync_lag=timedelta(seconds=seconds) if seconds is not None else None,
                          ble_refresh_ok=ble_refresh_ok and ble_refresh_error is None,
                          expected_snapshot=snapshot, publish_states=publish_states)


def _read_reason_history(db, sensor, *, as_of, since=None, limit=200):
    """Protected internal read; default 7 days of events, all open episodes.

    Not an as-of reconstruction of past state: current episodes are returned
    only for the latest evaluation, historical events are date-filtered.
    """
    sensor, = managed_sensors((sensor,))
    as_of = utc(as_of)
    since = as_of-timedelta(days=7) if since is None else utc(since)
    if since > as_of or type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Invalid history range or limit.")
    if not has_table(db, "analysis_reason_episodes"):
        return {"last_evaluated_at": None, "open_episodes": [], "closed_episodes": [], "events": [], "has_more": False, "has_more_closed": False}
    mark = db.execute("SELECT evaluated_at FROM analysis_reason_evaluations WHERE sensor_id=?", (sensor,)).fetchone()
    episodes = _dicts(db.execute("""SELECT * FROM analysis_reason_episodes
        WHERE sensor_id=? AND cleared_at IS NULL AND first_detected_at<=? ORDER BY reason_key""",
        (sensor,iso(as_of)))) if mark and mark[0] <= iso(as_of) else []
    closed = _dicts(db.execute("""SELECT * FROM analysis_reason_episodes
        WHERE sensor_id=? AND cleared_at>=? AND cleared_at<=?
        ORDER BY cleared_at DESC,episode_id DESC LIMIT ?""",
        (sensor,iso(since),iso(as_of),limit+1)))
    events = _dicts(db.execute("""SELECT * FROM analysis_reason_events
        WHERE sensor_id=? AND evaluated_at>=? AND evaluated_at<=?
        ORDER BY evaluated_at DESC,event_id DESC LIMIT ?""", (sensor,iso(since),iso(as_of),limit+1)))
    for item in episodes + closed + events:
        for key in tuple(item):
            if key.endswith("_json"):
                item[key[:-5]] = json.loads(item.pop(key)) if item[key] is not None else item.pop(key)
    return {"last_evaluated_at": mark[0] if mark and mark[0] <= iso(as_of) else None,
            "open_episodes": episodes, "closed_episodes": closed[:limit], "events": events[:limit],
            "has_more": len(events)>limit, "has_more_closed": len(closed)>limit}

def read_reason_history(db, sensor, *, as_of, since=None, limit=200):
    """Internal read-only history with a consistent SQLite snapshot."""
    owns_read = not db.in_transaction
    if owns_read:
        db.execute("BEGIN")
    try:
        return _read_reason_history(db, sensor, as_of=as_of, since=since, limit=limit)
    finally:
        if owns_read:
            db.rollback()
