"""NFR-05: process-wide, validated analysis settings and DB policy binding.

Opt-in non-default decision settings are only supported on an explicitly
initialized, empty existing DB. Never reinterpret a live historical database
or silently migrate a checkpoint/mission. Operational knobs are independent.
"""
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing

APPROVED_INITIAL_VERSION = "v2026-11-22"
APPROVED_INITIAL_DATE = "2026-11-22"
SETTINGS_ENV = "SENSELOOP_ANALYSIS_SETTINGS"


@dataclass(frozen=True)
class AnalysisSettings:
    direct_delayed_seconds: int = 300
    direct_stale_seconds: int = 3600
    ble_stale_seconds: int = 3600
    quality_error_window_seconds: int = 600
    quality_required_samples: int = 3
    negative_window_seconds: int = 86400
    negative_independent_seconds: int = 21600
    comparison_tolerance_seconds: int = 60
    direct_max_sync_lag_seconds: int | None = None
    history_interval_seconds: int = 3600
    map_interval_seconds: int = 60
    reevaluation_interval_seconds: int = 60
    raw_retention_days: int = 7

    def __post_init__(self):
        ranges = {
            "direct_delayed_seconds": (1, 86400),
            "direct_stale_seconds": (1, 604800),
            "ble_stale_seconds": (1, 604800),
            "quality_error_window_seconds": (1, 86400),
            "quality_required_samples": (2, 20),
            "negative_window_seconds": (1, 604800),
            "negative_independent_seconds": (1, 604800),
            "comparison_tolerance_seconds": (1, 3600),
            "direct_max_sync_lag_seconds": (1, 604800),
            "history_interval_seconds": (1, 86400),
            "map_interval_seconds": (60, 86400),
            "reevaluation_interval_seconds": (1, 86400),
            "raw_retention_days": (1, 365),
        }
        for field, (lower, upper) in ranges.items():
            value = getattr(self, field)
            if field == "direct_max_sync_lag_seconds" and value is None:
                continue
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"Invalid analysis setting {field}: expected integer {lower}..{upper}.")
        if self.direct_delayed_seconds >= self.direct_stale_seconds:
            raise ValueError("Direct delayed threshold must be less than stale threshold.")
        if self.negative_independent_seconds >= self.negative_window_seconds:
            raise ValueError("Negative independence interval must be less than the window.")

    def decisions(self):
        # Only values used by the shared analysis rules, not worker scheduling,
        # retention inspection or game-owned/session-frozen requirements.
        keys = ("direct_delayed_seconds", "direct_stale_seconds", "ble_stale_seconds",
                "quality_error_window_seconds", "quality_required_samples",
                "negative_window_seconds", "negative_independent_seconds",
                "comparison_tolerance_seconds")
        return {key: getattr(self, key) for key in keys}

    @property
    def decision_version(self):
        return "analysis-policy-1:" + digest(self.decisions())

    @property
    def settings_version(self):
        return "analysis-settings-1:" + digest(asdict(self))

    @property
    def default_decisions(self):
        return self.decisions() == AnalysisSettings().decisions()

    def rule_version(self, base):
        # Keep deployed default checkpoint versions readable byte-for-byte.
        return base if self.default_decisions else f"{base}:cfg-{digest(self.decisions())}"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate analysis setting: {key}")
        result[key] = value
    return result


def load_settings(path=None):
    if path is None:
        return AnalysisSettings()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Cannot read analysis settings JSON; check the file and encoding.") from exc
    if not isinstance(raw, dict):
        raise ValueError("Analysis settings must be a JSON object.")
    allowed = {field.name for field in fields(AnalysisSettings)}
    if set(raw) - allowed:
        raise ValueError("Unknown analysis setting; use the documented field names.")
    return AnalysisSettings(**raw)


# One immutable configuration per server/worker process. Explicit restart to change.
SETTINGS = load_settings(os.environ.get(SETTINGS_ENV))


class AnalysisPolicyMismatch(RuntimeError):
    """Do not perform analysis against a DB belonging to another decision policy."""


def _binding(db):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_policy_binding'").fetchone()
    if exists is None:
        return None
    try:
        row = db.execute("""SELECT decision_version,decision_json,bound_at
                          FROM analysis_policy_binding WHERE id=1""").fetchone()
    except sqlite3.Error as exc:
        raise AnalysisPolicyMismatch("Invalid analysis policy binding; migration required.") from exc
    if row is None:
        raise AnalysisPolicyMismatch("Empty analysis policy binding; inspect the DB before continuing.")
    return tuple(row)


def require_policy(db, *, settings=SETTINGS):
    """Read-only compatibility check; unbound legacy DBs use approved defaults.

    Nondefault settings require explicit initialization before any analysis.
    Do not fall back to defaults if a file or existing binding is inconsistent.
    """
    row = _binding(db)
    if row is None:
        if not settings.default_decisions:
            raise AnalysisPolicyMismatch("Nondefault analysis policy requires an explicitly initialized empty DB.")
        return None
    if row[0] != settings.decision_version or row[1] != canonical(settings.decisions()):
        raise AnalysisPolicyMismatch("Analysis policy version differs from database; migration required.")
    try:
        if datetime.fromisoformat(row[2]).utcoffset() is None:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise AnalysisPolicyMismatch("Invalid analysis policy binding time.") from exc
    return row[2]


def _has_any_data(db):
    # The custom policy is deliberately restricted to new isolated databases.
    # Inspect every ordinary user table, not only tables known to this version.
    tables = db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                           AND name NOT LIKE 'sqlite_%' ORDER BY name""").fetchall()
    for (name,) in tables:
        identifier = '"' + name.replace('"', '""') + '"'
        if db.execute(f"SELECT 1 FROM {identifier} LIMIT 1").fetchone() is not None:
            return True
    return False


def bind_policy(db, *, settings=SETTINGS, explicit=False, clock=lambda: datetime.now(timezone.utc)):
    """Caller holds BEGIN IMMEDIATE; no commits or implicit migration.

    Existing default deployments can be bound at their first write. Nondefault
    policies can only be bound explicitly, before *any* domain data exists.
    """
    if not db.in_transaction:
        raise ValueError("Policy binding requires a caller-owned write transaction.")
    row = _binding(db)
    if row is not None:
        bound_at = require_policy(db, settings=settings)
        _record_settings_revision(db, settings, clock)
        return bound_at
    if not settings.default_decisions:
        if not explicit or _has_any_data(db):
            raise AnalysisPolicyMismatch("Nondefault policy may only be initialized on an empty existing DB.")
    when = clock()
    if when.utcoffset() is None:
        raise ValueError("Policy binding requires timezone-aware clock.")
    bound_at = when.astimezone(timezone.utc).isoformat(timespec="microseconds")
    db.execute("""CREATE TABLE analysis_policy_binding (
        id INTEGER PRIMARY KEY CHECK(id=1),
        decision_version TEXT NOT NULL, decision_json TEXT NOT NULL,
        bound_at TEXT NOT NULL, initial_policy_version TEXT NOT NULL,
        initial_policy_approval_date TEXT NOT NULL
    )""")
    db.execute("INSERT INTO analysis_policy_binding VALUES (1,?,?,?,?,?)",
               (settings.decision_version,canonical(settings.decisions()),bound_at,
                APPROVED_INITIAL_VERSION,APPROVED_INITIAL_DATE))
    _record_settings_revision(db, settings, lambda: when)
    return bound_at


def _record_settings_revision(db, settings, clock):
    # Observed configuration, not a claim that every CLI override took effect.
    # Keep one immutable first-use row per loaded settings revision.
    db.execute("""CREATE TABLE IF NOT EXISTS analysis_policy_settings_revisions (
        settings_version TEXT PRIMARY KEY, decision_version TEXT NOT NULL,
        settings_json TEXT NOT NULL, first_used_at TEXT NOT NULL
    )""")
    at = clock()
    if at.utcoffset() is None:
        raise ValueError("Settings revision requires timezone-aware clock.")
    db.execute("""INSERT OR IGNORE INTO analysis_policy_settings_revisions
        VALUES (?,?,?,?)""", (settings.settings_version,settings.decision_version,
        canonical(asdict(settings)),at.astimezone(timezone.utc).isoformat(timespec="microseconds")))


def _settings_first_used(db, settings):
    if db is None or db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
        AND name='analysis_policy_settings_revisions'""").fetchone() is None:
        return None
    row = db.execute("""SELECT first_used_at,settings_json FROM analysis_policy_settings_revisions
        WHERE settings_version=?""", (settings.settings_version,)).fetchone()
    if row is None:
        return None
    if row[1] != canonical(asdict(settings)):
        raise AnalysisPolicyMismatch("Analysis settings history is inconsistent.")
    return row[0]


def describe_policy(db=None, *, settings=SETTINGS):
    return {
        "decision_version": settings.decision_version,
        "settings_version": settings.settings_version,
        "analysis_rule_version": settings.rule_version(APPROVED_INITIAL_VERSION),
        "approved_initial_version": APPROVED_INITIAL_VERSION,
        "approved_initial_date": APPROVED_INITIAL_DATE,
        "uses_approved_decision_defaults": settings.default_decisions,
        "bound_at": require_policy(db, settings=settings) if db is not None else None,
        "settings_first_used_at": _settings_first_used(db,settings),
        "settings": asdict(settings),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check-db", type=Path)
    group.add_argument("--init-db", type=Path)
    args = parser.parse_args(argv)
    path = args.check_db or args.init_db
    try:
        if path is None:
            result = describe_policy()
        else:
            target = path.resolve()
            if not target.is_file():
                raise AnalysisPolicyMismatch("Existing SQLite DB required; check path.")
            mode = "rw" if args.init_db else "ro"
            with closing(sqlite3.connect(target.as_uri()+f"?mode={mode}",uri=True)) as db:
                if args.init_db:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        bind_policy(db,explicit=True)
                db.execute("BEGIN")
                result = describe_policy(db)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0
    except (AnalysisPolicyMismatch, sqlite3.Error, OSError) as exc:
        parser.exit(2, f"Analysis policy check failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
