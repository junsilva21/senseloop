"""Read verified, durably stored negative field evidence (event A).

The server owns validation and rewards. Analysis does not repeat GPS/scan
validation and does not require final completion (event B) for this evidence.
"""
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sensor_analysis.ble_timestamp import aware_timestamp

# Match the currently agreed migration contract: pre-v2 snapshots use 75s,
# fixed-damage v2 snapshots predating the explicit frozen field use 70s.
# New sessions must consume their actual frozen ghostScanRequiredMs.
LEGACY_STRICT_NEGATIVE_MS = 75_000
V2_STRICT_NEGATIVE_MS = 70_000
VERIFIED_STATES = ("REWARD_PENDING", "COMPLETED")


@dataclass(frozen=True)
class NegativeEvidence:
    sensor_id: str
    session_id: str
    user_id: str
    performed_at: datetime
    stored_at: datetime
    verified_at: datetime
    required_scan_ms: int
    qualified_scan_ms: int


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def required_scan_ms(snapshot):
    """Resolve the original session's rule, never the mutable current setting."""
    if "ghostScanRequiredMs" in snapshot:
        required = snapshot["ghostScanRequiredMs"]
        return required if is_int(required) and required > 0 else None
    settings = snapshot.get("settings", {})
    if not isinstance(settings, dict):
        return None
    if "miningDamageUnitsPerMs" not in settings or settings["miningDamageUnitsPerMs"] is None:
        return LEGACY_STRICT_NEGATIVE_MS
    marker = settings["miningDamageUnitsPerMs"]
    return V2_STRICT_NEGATIVE_MS if is_int(marker) and marker > 0 else None


def parse_verified_negative(sensor, session, user, status, payload, *, as_of):
    if status not in VERIFIED_STATES or not all(isinstance(v, str) and v for v in (sensor, session, user)):
        return None
    try:
        snapshot = json.loads(payload)
        if not isinstance(snapshot, dict):
            return None
        completion = snapshot.get("completion")
        if not isinstance(completion, dict):
            return None
        submission = completion.get("submission")
        if not isinstance(submission, dict) or submission.get("outcomeClaim") != "NEGATIVE_COMPLETE":
            return None
        stored = aware_timestamp(completion.get("storedAt"))
        verified = aware_timestamp(completion.get("verifiedAt"))
        anchor = aware_timestamp(submission.get("activeAnchorAt"))
        offset = submission.get("conditionMetOffsetMs")
        qualified = submission.get("qualifiedNegativeScanMs")
        required = required_scan_ms(snapshot)
        if (stored is None or verified is None or anchor is None
                or not is_int(offset) or offset < 0
                or not is_int(qualified) or required is None or qualified < required):
            return None
        performed = anchor + timedelta(milliseconds=offset)
        # State names alone are insufficient. The original observed/performed
        # time must precede durable receipt/verification; do not invent missing
        # times or substitute the final reward's completedAt.
        if not performed <= stored <= verified <= as_of:
            return None
        return NegativeEvidence(sensor, session, user, performed, stored, verified, required, qualified)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None


def read_negative_retractions(db, *, sensors, as_of):
    """Earliest confirmed conflict per session. Older databases may lack the audit."""
    ids = tuple(sensors)
    if not ids or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_audit'"
    ).fetchone():
        return {}
    marks = ",".join("?" for _ in ids)
    result = {}
    for session, event, conflict, stored, verified in db.execute(
        f"""SELECT a.session_id,a.event_id,a.ghost_conflict,a.stored_at,a.verified_at
            FROM observation_audit a JOIN attempts t ON t.session_id=a.session_id
            WHERE t.sensor_id IN ({marks}) AND a.ghost_conflict IN ('BEFORE_REWARD','AFTER_REWARD')
            ORDER BY a.stored_at,a.event_id""", ids,
    ):
        # A recovery-time audit of a legacy event may have no server timestamp.
        # Never substitute a measurement timestamp for the time the server knew.
        known = max(filter(None, (aware_timestamp(stored), aware_timestamp(verified))), default=None)
        if known is None or known <= as_of:
            result.setdefault(session, {"session_id": session, "event_id": event,
                                        "ghost_conflict": conflict,
                                        "retracted_at": known.isoformat() if known else None})
    return result


def read_verified_negatives(db: sqlite3.Connection, *, sensors, as_of: datetime):
    """Read one immutable negative event per server session, through the cutoff.

    Includes REWARD_PENDING only after the server's storedAt and verifiedAt
    exist and are consistent. The caller must use a consistent read snapshot
    and the same observation/negative cutoff.
    """
    if as_of.utcoffset() is None:
        raise ValueError("A timezone is required.")
    as_of = as_of.astimezone(timezone.utc)
    ids = tuple(dict.fromkeys(sensors))
    if not ids:
        return ()
    marks = ",".join("?" for _ in ids)
    records = {}
    conflicts = set(read_negative_retractions(db, sensors=ids, as_of=as_of))
    for sensor, session, user, state, raw in db.execute(
        f"""SELECT sensor_id,session_id,user_id,status,snapshot
            FROM attempts WHERE sensor_id IN ({marks})
              AND status IN ('REWARD_PENDING','COMPLETED')
              AND CASE WHEN json_valid(snapshot)
                       THEN json_extract(snapshot,'$.completion.submission.outcomeClaim')='NEGATIVE_COMPLETE'
                       ELSE 0 END""", ids,
    ):
        event = parse_verified_negative(sensor, session, user, state, raw, as_of=as_of)
        if event is None:
            continue
        # Actual attempts has a session_id primary key. Retain conservative
        # handling for copied legacy schemas without the constraint.
        if session in records and records[session] != event:
            conflicts.add(session)
        records[session] = event
    return tuple(sorted((event for key,event in records.items() if key not in conflicts),
                        key=lambda event:(event.verified_at, event.session_id)))


def match_legacy_negative_sources(db, *, sensor, code, summary, evaluated_at, retractions):
    """Conservatively link a legacy SUMMARY_ONLY episode to retained evidence.

    Only prove a single one-event summary or a two-event independent pair.
    Compare exact historical source times/count and the frozen threshold.
    More events, missing records, ambiguous matches, or unknown audit time
    are deliberately not reconstructed. No server identity is guessed.
    """
    count = summary.get("negative_count")
    expected = {"BLE_NO_OBSERVATION_SINGLE": 1,
                "BLE_NO_OBSERVATION_REPEATED": 2}.get(code)
    if type(count) is not int or count != expected:
        return None
    verified = aware_timestamp(summary.get("last_negative_confirmed_at"))
    performed = aware_timestamp(summary.get("last_negative_performed_at"))
    observed = aware_timestamp(summary.get("observed_at"))
    if (verified is None or performed is None or evaluated_at is None
            or not performed <= verified <= evaluated_at
            or (summary.get("observed_at") is not None and observed is None)):
        return None
    rows = db.execute("""SELECT sensor_id,session_id,user_id,status,snapshot,reason
        FROM attempts WHERE sensor_id=? AND (CASE WHEN json_valid(snapshot)
        THEN json_extract(snapshot,'$.completion.submission.outcomeClaim')='NEGATIVE_COMPLETE'
        ELSE 0 END OR EXISTS (SELECT 1 FROM observation_audit a WHERE a.session_id=attempts.session_id
            AND a.ghost_conflict IN ('BEFORE_REWARD','AFTER_REWARD')))""", (sensor,))
    records = []
    for owner, session, user, state, payload, reason in rows:
        audit = retractions.get(session)
        known = aware_timestamp(audit.get("retracted_at")) if audit else None
        # A complete verified snapshot is a possible old source even if its
        # current session state has changed. Validate identity before excluding it.
        event = parse_verified_negative(owner, session, user, "REWARD_PENDING", payload, as_of=verified)
        if event is None:
            if audit and (known is None or known > evaluated_at):
                later = parse_verified_negative(owner, session, user, "REWARD_PENDING", payload,
                                                as_of=datetime.max.replace(tzinfo=timezone.utc))
                if later is None:
                    return None  # an audited source is missing/unreadable, not known unrelated
            continue
        if observed is not None and event.performed_at <= observed:
            continue
        # A revoked pending reward may now be FAILED, although its evidence
        # was verified at the old evaluation. Require the exact audit, reason,
        # and known later time before interpreting the verified snapshot.
        if state not in VERIFIED_STATES and not (
                state == "FAILED" and reason == "COMPLETION_EVIDENCE_INVALID" and audit
                and audit.get("ghost_conflict") == "BEFORE_REWARD"
                and known is not None and known > evaluated_at):
            return None
        if audit:
            if known is None:
                return None  # cannot establish when this proof was withdrawn
            if known <= evaluated_at:
                return None  # cannot reproduce which older evidence was admitted
        records.append(event)
        if len(records) > count:
            return None
    if (len(records) != count or len({e.session_id for e in records}) != count
            or max(e.performed_at for e in records) != performed
            or max(e.verified_at for e in records) != verified):
        return None
    if count == 2:
        threshold = summary.get("threshold")
        if not isinstance(threshold, dict) or threshold.get("events") != 2:
            return None
        window, interval = threshold.get("window_seconds"), threshold.get("same_user_interval_seconds")
        if not (is_int(window) and window > 0 and is_int(interval) and interval > 0):
            return None
        a, b = sorted(records, key=lambda e: (e.verified_at, e.session_id))
        # Match the original admission (strict lower cutoff), then independence.
        try:
            cutoff = b.verified_at - timedelta(seconds=window)
            independent = a.user_id != b.user_id or abs(a.performed_at-b.performed_at) >= timedelta(seconds=interval)
            if not (a.performed_at > a.verified_at-timedelta(seconds=window)
                    and a.performed_at > cutoff and b.performed_at > cutoff and independent):
                return None
        except OverflowError:
            return None
    return tuple(sorted(records, key=lambda e:(e.verified_at,e.session_id)))
