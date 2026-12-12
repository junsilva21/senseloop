"""Administrator-defined sensor gates and atomic safety cancellations."""

import hashlib
import json
from uuid import uuid4

from sensor_read_model import has_table


def prepare_operations(db):
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_operations (
        sensor_id TEXT PRIMARY KEY, state TEXT NOT NULL, safety INTEGER NOT NULL,
        reason TEXT NOT NULL, version TEXT NOT NULL, changed_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_recheck_campaigns (
        campaign_id TEXT PRIMARY KEY, sensor_id TEXT NOT NULL, reason_key TEXT NOT NULL,
        rule_version TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT
    )""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS current_recheck_campaign
        ON sensor_recheck_campaigns(sensor_id, reason_key) WHERE ended_at IS NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_recheck_completions (
        campaign_id TEXT NOT NULL, session_id TEXT NOT NULL,
        PRIMARY KEY (campaign_id, session_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS admin_operations (
        operation TEXT NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL,
        http_status INTEGER NOT NULL, response TEXT NOT NULL,
        PRIMARY KEY (operation, request_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_state_checkpoints (
        sensor_id TEXT PRIMARY KEY, evaluated_at TEXT NOT NULL, payload TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_operation_history (
        event_id TEXT PRIMARY KEY, sensor_id TEXT NOT NULL, changed_at TEXT NOT NULL,
        actor TEXT NOT NULL, reason TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS sensor_operation_history_sensor_time
        ON sensor_operation_history(sensor_id, changed_at, event_id)""")


def read_operation(db, sensor_id):
    row = None
    if has_table(db, "sensor_operations"):
        row = db.execute("""SELECT state, safety, reason, version, changed_at FROM sensor_operations
            WHERE sensor_id=?""", (sensor_id,)).fetchone()
    return tuple(row) if row else ("GENERAL", 0, None, "0", None)


def state_with_analysis(state, high_reasons, field_recheck_codes):
    if state in ("UNAVAILABLE", "INSPECTION_PENDING"):
        return state
    if high_reasons:
        return "RECHECK" if set(high_reasons).intersection(field_recheck_codes) else "INSPECTION_PENDING"
    return "GENERAL"


def active_campaigns(db, sensor):
    if not has_table(db, "sensor_recheck_campaigns"):
        return {}
    return {row[1]: (row[0], row[2]) for row in db.execute(
        """SELECT campaign_id,reason_key,rule_version FROM sensor_recheck_campaigns
        WHERE sensor_id=? AND ended_at IS NULL""", (sensor,),
    )}


def reconcile_campaigns(db, sensor, reason_keys, rule_version, stamp, *, reset=False):
    current = active_campaigns(db, sensor)
    for reason, (campaign, version) in current.items():
        if reset or reason not in reason_keys or version != rule_version:
            db.execute("UPDATE sensor_recheck_campaigns SET ended_at=? WHERE campaign_id=?", (stamp, campaign))
    for reason in sorted(reason_keys):
        db.execute("""INSERT OR IGNORE INTO sensor_recheck_campaigns
            (campaign_id,sensor_id,reason_key,rule_version,started_at) VALUES (?,?,?,?,?)""",
            (str(uuid4()), sensor, reason, rule_version, stamp))
    return {reason: campaign for reason, (campaign, _) in active_campaigns(db, sensor).items()}


def effective_state(db, sensor, state, high_reasons, field_recheck_codes):
    current = state_with_analysis(state, high_reasons, field_recheck_codes)
    if current != "RECHECK":
        return current
    for reason, (campaign, _) in active_campaigns(db, sensor).items():
        if reason not in field_recheck_codes or reason not in high_reasons:
            continue
        count = db.execute("SELECT COUNT(*) FROM sensor_recheck_completions WHERE campaign_id=?",
                           (campaign,)).fetchone()[0]
        if count >= 2:
            return "INSPECTION_PENDING"
    return current


def operation_version(db, sensor, state, effective, version, high_reasons):
    if state == effective == "GENERAL" or state in ("UNAVAILABLE", "INSPECTION_PENDING"):
        return version
    payload = json.dumps([effective, sorted(high_reasons), active_campaigns(db, sensor)], sort_keys=True)
    return version + "/" + hashlib.sha256(payload.encode()).hexdigest()[:16]


def record_recheck_completion(db, campaigns, qualified_reasons, session_id):
    for reason in sorted(campaigns.keys() & qualified_reasons):
        db.execute("INSERT OR IGNORE INTO sensor_recheck_completions VALUES (?,?)",
                   (campaigns[reason], session_id))


def recorded_state(summary, reasons=None):
    reasons = summary["activeReasons"] if reasons is None else reasons
    active = sorted({(reason["code"], reason.get("mode") or "", reason.get("metric") or "")
                     for reason in reasons})
    evidence = sorted({ref for reason in reasons for ref in reason.get("evidenceRefs", ())})
    return {
        **{key: summary[key] for key in ("sensorState", "needLevel", "needUnavailableReason", "operationState",
                                        "gapClass", "evaluatedAt", "analysisRuleVersion", "operationVersion")},
        "activeReasons": [{"code": code, "mode": mode, "metric": metric} for code, mode, metric in active],
        "evidenceRefs": evidence,
    }


def record_sensor_state(db, summary, *, before=None, actor=None, reason=None, reasons=None):
    sensor, stamp = summary["sensorId"], summary["evaluatedAt"]
    checkpoint = db.execute("""SELECT evaluated_at,payload FROM sensor_state_checkpoints
        WHERE sensor_id=?""", (sensor,)).fetchone()
    if checkpoint is not None and checkpoint[0] > stamp:
        return
    after = recorded_state(summary, reasons)
    previous = recorded_state(before, reasons) if before is not None else (json.loads(checkpoint[1]) if checkpoint else None)
    if previous is not None:
        # Older checkpoints used code-only identities for unscoped reasons.
        previous["activeReasons"] = [{"mode": "", "metric": "", **entry} for entry in previous["activeReasons"]]
    compared_keys = ("sensorState", "needLevel", "needUnavailableReason", "operationState", "activeReasons", "gapClass")
    changed = previous and any(previous[key] != after[key] for key in compared_keys)
    if previous and (changed or actor):
        db.execute("INSERT INTO sensor_operation_history VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (str(uuid4()), sensor, stamp, actor or "", reason or "ANALYSIS_REEVALUATED",
                    json.dumps(previous), json.dumps(after)))
    db.execute("""INSERT INTO sensor_state_checkpoints VALUES (?,?,?)
        ON CONFLICT(sensor_id) DO UPDATE SET evaluated_at=excluded.evaluated_at,payload=excluded.payload""",
        (sensor, stamp, json.dumps(after)))


def stored_observation_refs(db, refs):
    if not has_table(db, "observations"):
        return []
    retained = []
    raw = """AND NOT EXISTS (SELECT 1 FROM observation_raw_retention r
                WHERE r.session_id=o.session_id AND r.event_id=o.event_id)""" if has_table(
        db, "observation_raw_retention",
    ) else ""
    for ref in refs:
        session, separator, event = ref.partition("/")
        if separator and db.execute(f"SELECT 1 FROM observations o WHERE session_id=? AND event_id=? {raw}",
                                    (session, event)).fetchone():
            retained.append(ref)
    return retained


def safety_cancel(db, row, reason, stamp, actor, operation_version=None):
    snapshot = json.loads(row["snapshot"])
    if snapshot.get("completion") or row["status"] in ("COMPLETION_PENDING", "REWARD_PENDING", "COMPLETED"):
        return "COMPLETION_ALREADY_STORED"
    if row["status"] not in ("GPS_PENDING", "ACTIVE", "SUBMISSION_GRACE"):
        return "SESSION_CLOSED"
    snapshot["safetyCancellation"] = {
        "eventId": str(uuid4()), "appliedAt": stamp, "actorPseudonym": actor,
        "reason": reason, "operationVersion": operation_version,
    }
    db.execute("UPDATE attempts SET status='CANCELLED', reason='SAFETY_CANCELLED', snapshot=? WHERE session_id=?",
               (json.dumps(snapshot), row["session_id"]))
    return None


def admin_write(db, operation, request_id, payload, action):
    key = (operation, str(request_id))
    serialized = json.dumps(payload, sort_keys=True)
    previous = db.execute("""SELECT payload, http_status, response FROM admin_operations
        WHERE operation=? AND request_id=?""", key).fetchone()
    if previous:
        if previous[0] != serialized:
            return 409, error_body("IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
        return previous[1], json.loads(previous[2])
    status, result = action()
    db.execute("INSERT INTO admin_operations VALUES (?, ?, ?, ?, ?)",
               (*key, serialized, status, json.dumps(result)))
    return status, result


def error_body(code, message):
    return {"error": {"code": code, "message": message, "details": None}}
