"""FR-19: audited, explicitly scoped known-problem register.

Registration is auditable. Confirmed temperature and BLE humidity zero
rules apply to new assessments while open.
"""
import argparse
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from sensor_analysis.history import KNOWN_ZERO_HISTORY_PATHS, OPENSRC, RULE_VERSION, canonical_sensor

REGISTER_VERSION = "known-sensor-issues-1"
MODES = ("direct", "mobile", "ble", "unconfirmed")
METRICS = ("TEMP", "HUMIDITY", "CO2", "ECO2", "TIMESTAMP")
TABLE = "known_sensor_issues"
COLUMNS = (
    "issue_id", "sensor_id", "mode", "metric", "issue_code", "evidence",
    "registered_by", "registered_at", "registration_rule_version",
    "resolved_by", "resolved_at", "resolution_evidence", "resolution_rule_version",
)


class KnownIssueConflict(ValueError):
    """An immutable identity, active scope, or resolution conflicts."""


def _sensor(value):
    sensor = canonical_sensor(value)
    if sensor is None:
        raise ValueError("Unknown sensor.")
    return sensor


def _stamp(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An aware datetime is required.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label} must be a nonempty string (up to {limit} characters).")
    return value.strip()


def _scope(mode, metric):
    if mode not in MODES or metric not in METRICS:
        raise ValueError("Select one explicit mode (or unconfirmed) and metric.")
    return mode, metric


def _prepare(db):
    # Do not use executescript here: it can implicitly commit a caller's work.
    if not db.in_transaction:
        raise ValueError("Known issue changes require a caller-owned write transaction.")
    db.execute("""CREATE TABLE IF NOT EXISTS known_sensor_issues (
        issue_id TEXT PRIMARY KEY,
        sensor_id TEXT NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('direct','mobile','ble','unconfirmed')),
        metric TEXT NOT NULL CHECK(metric IN ('TEMP','HUMIDITY','CO2','ECO2','TIMESTAMP')),
        issue_code TEXT NOT NULL, evidence TEXT NOT NULL,
        registered_by TEXT NOT NULL, registered_at TEXT NOT NULL,
        registration_rule_version TEXT NOT NULL,
        resolved_by TEXT, resolved_at TEXT, resolution_evidence TEXT, resolution_rule_version TEXT,
        CHECK((resolved_at IS NULL AND resolved_by IS NULL AND resolution_evidence IS NULL
               AND resolution_rule_version IS NULL) OR
              (resolved_at IS NOT NULL AND resolved_by IS NOT NULL AND resolution_evidence IS NOT NULL
               AND resolution_rule_version IS NOT NULL))
    )""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS known_issue_one_active
        ON known_sensor_issues(sensor_id,mode,metric,issue_code) WHERE resolved_at IS NULL""")
    db.execute("""CREATE INDEX IF NOT EXISTS known_issue_sensor_time
        ON known_sensor_issues(sensor_id,registered_at,issue_id)""")


def _row(db, issue_id):
    record = db.execute(f"SELECT {','.join(COLUMNS)} FROM {TABLE} WHERE issue_id=?", (issue_id,)).fetchone()
    return dict(zip(COLUMNS, record)) if record is not None else None


def _export(record, at=None):
    result = dict(record)
    if at is not None and result["resolved_at"] is not None and result["resolved_at"] > at:
        for field in COLUMNS[9:]:
            result[field] = None
    result.update(status="RESOLVED" if result["resolved_at"] is not None else "OPEN",
                  scope_status="UNCONFIRMED" if result["mode"] == "unconfirmed" else "DECLARED",
                  effect=_effect(result["mode"], result["metric"], result["issue_code"]),
                  source="REGISTERED")
    return result


def register_known_issue(db, *, issue_id, sensor_id, mode, metric, issue_code,
                         evidence, actor, at, rule_version):
    """Register one scoped issue in the caller's existing write transaction.

    A stable issue_id is an idempotency key. An identical replay returns the
    current lifecycle (even when resolved); differing payload is a conflict.
    The authenticated caller, not a player request, supplies actor/evidence/time.
    """
    issue_id = _text(issue_id, "issue_id", 128)
    sensor_id = _sensor(sensor_id)
    mode, metric = _scope(mode, metric)
    issue_code = _text(issue_code, "issue_code", 64)
    if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", issue_code) is None:
        raise ValueError("issue_code must be a stable uppercase identifier.")
    values = (issue_id, sensor_id, mode, metric, issue_code, _text(evidence, "evidence", 2000),
              _text(actor, "actor", 128), _stamp(at), _text(rule_version, "rule_version", 256))
    _prepare(db)
    previous = _row(db, issue_id)
    if previous is not None:
        if tuple(previous[k] for k in COLUMNS[:9]) != values:
            raise KnownIssueConflict("Issue ID already belongs to a different registration.")
        return _export(previous)
    # A distinct recurrence must start after a previous resolved episode.
    # Reject overlapping/backdated episodes rather than rewrite past history.
    latest_resolution, open_count = db.execute("""SELECT MAX(resolved_at),
        COALESCE(SUM(resolved_at IS NULL),0) FROM known_sensor_issues
        WHERE sensor_id=? AND mode=? AND metric=? AND issue_code=?""", values[1:5]).fetchone()
    if open_count or (latest_resolution is not None and values[7] < latest_resolution):
        raise KnownIssueConflict("Scope already open or registration overlaps older history.")
    try:
        db.execute("""INSERT INTO known_sensor_issues
            (issue_id,sensor_id,mode,metric,issue_code,evidence,registered_by,registered_at,registration_rule_version)
            VALUES(?,?,?,?,?,?,?,?,?)""", values)
    except sqlite3.IntegrityError as exc:
        raise KnownIssueConflict("Conflicting known issue registration.") from exc
    return _export(_row(db, issue_id))


def resolve_known_issue(db, *, issue_id, evidence, actor, at, rule_version):
    """Record explicit confirmed-fix evidence; never infer recovery from a sample."""
    issue_id = _text(issue_id, "issue_id", 128)
    values = (_text(actor, "actor", 128), _stamp(at),
              _text(evidence, "resolution evidence", 2000), _text(rule_version, "rule_version", 256))
    # Resolution of an unknown issue must not create the registry.
    if not db.in_transaction:
        raise ValueError("Known issue changes require a caller-owned write transaction.")
    if not _exists(db) or (previous := _row(db, issue_id)) is None:
        raise KnownIssueConflict("Unknown registered issue ID.")
    if previous["resolved_at"] is not None:
        if tuple(previous[k] for k in COLUMNS[9:]) != values:
            raise KnownIssueConflict("Resolution already recorded with different evidence.")
        return _export(previous)
    if values[1] < previous["registered_at"]:
        raise ValueError("Resolution precedes registration.")
    if db.execute("""UPDATE known_sensor_issues SET resolved_by=?,resolved_at=?,
        resolution_evidence=?,resolution_rule_version=? WHERE issue_id=? AND resolved_at IS NULL""",
        (*values, issue_id)).rowcount != 1:
        raise KnownIssueConflict("Issue changed before resolution.")
    return _export(_row(db, issue_id))


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None


def _effect(mode, metric, code):
    if mode in ("direct", "mobile", "ble") and metric == "TEMP" and code == "KNOWN_ZERO":
        return "TEMPERATURE_ZERO_EXCLUSION"
    if mode == "ble" and metric == "HUMIDITY" and code == "KNOWN_ZERO":
        return "HUMIDITY_ZERO_EXCLUSION"
    return "REGISTER_ONLY"


def read_registered_zero_rules(db, *modes):
    """Snapshot the effective intervals for the selected collection paths."""
    rules = {}
    if _exists(db):
        marks = ",".join("?" for _ in modes)
        for sensor, mode, metric, start, end in db.execute(f"""SELECT sensor_id,mode,metric,registered_at,resolved_at
            FROM known_sensor_issues WHERE mode IN ({marks}) AND issue_code='KNOWN_ZERO'
              AND (metric='TEMP' OR (mode='ble' AND metric='HUMIDITY'))""", modes):
            rules.setdefault((sensor, mode, metric), []).append((start, end))
    return rules


def apply_registered_zero_rules(row, rules):
    for metric, name in (("TEMP", "temperature"), ("HUMIDITY", "humidity")):
        field = getattr(row, name)
        intervals = rules.get((row.sensor, row.mode, metric), ())
        if field is None or field.error not in (None, "NOT_CHECKED") or field.value != 0 or not intervals:
            continue
        at = _stamp(row.evaluated_at)
        if any(start <= at and (end is None or at < end) for start, end in intervals):
            row = replace(row, **{name: replace(field, error="KNOWN_ZERO")})
    return row


def active_issue_scopes(db, *, as_of):
    """Return the active settings, omitting actor and free-text evidence."""
    scopes = {}
    if _exists(db):
        at = _stamp(as_of)
        for issue, sensor, mode, metric, code, version in db.execute("""SELECT
            issue_id,sensor_id,mode,metric,issue_code,registration_rule_version
            FROM known_sensor_issues WHERE registered_at<=? AND (resolved_at IS NULL OR resolved_at>?)
            ORDER BY issue_id""", (at, at)):
            scopes.setdefault(sensor, []).append({
                "issue_id": issue, "mode": mode, "metric": metric, "issue_code": code,
                "rule_version": version, "effect": _effect(mode, metric, code),
            })
    return scopes


def builtin_issue_references():
    """Describe active code-level filters, not fabricated registration events."""
    from direct_temperature_dataset import DATASET_RULE_VERSION
    from sensor_analysis.ble_quality import BLE_INPUT_RULE_VERSION, KNOWN_ZERO_BLE

    def item(sensor, mode, application, version, **extra):
        return {"sensor_id": sensor, "mode": mode, "metric": "TEMP",
                "issue_code": "KNOWN_ZERO", "condition": "VALUE_EQUALS_ZERO",
                "application": application, "rule_version": version,
                "effect": "BUILTIN_TEMPERATURE_EXCLUSION", "source": "BUILTIN_POLICY",
                "can_resolve_in_register": False, **extra}
    refs = [item(sensor, mode, "HISTORY_INPUT", RULE_VERSION)
            for sensor, mode in sorted(KNOWN_ZERO_HISTORY_PATHS)]
    refs.extend(item(sensor, "ble", "BLE_INPUT", BLE_INPUT_RULE_VERSION,
                     packet_type="OPENSRC", ble_name=name)
                for name, sensor in sorted(KNOWN_ZERO_BLE.items()))
    refs.extend(item(sensor, "ble", "BLE_INPUT", BLE_INPUT_RULE_VERSION,
                     packet_type="OPENSRC", ble_name=name, metric="HUMIDITY",
                     effect="BUILTIN_HUMIDITY_EXCLUSION")
                for name, sensor in sorted(KNOWN_ZERO_BLE.items()))
    # FR-56 explicitly excludes these two zero values from the Direct game
    # dataset; this must not be described as a blanket Direct input filter.
    refs.extend(item(OPENSRC[name], "direct", "DIRECT_TEMPERATURE_DATASET", DATASET_RULE_VERSION)
                for name in ("opensrc3", "opensrc4"))
    return sorted(refs, key=lambda ref: (ref["sensor_id"], ref["mode"]))


def read_known_issues(db, *, as_of, sensor_id=None, mode=None, metric=None, active_only=False):
    """Protected read-only snapshot; an uninitialized registry is not an empty approval."""
    at = _stamp(as_of)
    sensor_id = _sensor(sensor_id) if sensor_id is not None else None
    if (mode is not None and mode not in MODES) or (metric is not None and metric not in METRICS):
        raise ValueError("Invalid registry filter.")
    def matches(item):
        return ((sensor_id is None or item["sensor_id"] == sensor_id)
                and (mode is None or item["mode"] == mode)
                and (metric is None or item["metric"] == metric))
    owns = not db.in_transaction
    if owns:
        db.execute("BEGIN")
    try:
        initialized = _exists(db)
        registered = []
        if initialized:
            terms, args = ["registered_at<=?"], [at]
            for column, value in (("sensor_id", sensor_id), ("mode", mode), ("metric", metric)):
                if value is not None:
                    terms.append(f"{column}=?")
                    args.append(value)
            if active_only:
                terms.append("(resolved_at IS NULL OR resolved_at>?)")
                args.append(at)
            for row in db.execute(f"""SELECT {','.join(COLUMNS)} FROM {TABLE}
                WHERE {' AND '.join(terms)} ORDER BY registered_at,issue_id""", args):
                registered.append(_export(dict(zip(COLUMNS, row)), at))
        return {"version": REGISTER_VERSION, "as_of": at,
                "registry_status": "AVAILABLE" if initialized else "NOT_INITIALIZED",
                "runtime_policy_changed": any(
                    item["status"] == "OPEN" and item["effect"] != "REGISTER_ONLY"
                    for item in registered
                ), "builtin_policy_references": [
                    item for item in builtin_issue_references() if matches(item)],
                "registered_issues": registered}
    finally:
        if owns:
            db.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--sensor")
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--metric", choices=METRICS)
    parser.add_argument("--active-only", action="store_true")
    args = parser.parse_args()
    try:
        with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            report = read_known_issues(db, as_of=datetime.now(timezone.utc),
                                       sensor_id=args.sensor, mode=args.mode, metric=args.metric,
                                       active_only=args.active_only)
    except (sqlite3.Error, OSError, ValueError):
        parser.exit(2, "Cannot inspect existing SQLite database or invalid filter.\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
