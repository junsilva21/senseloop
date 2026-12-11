"""Provide one KST day's valid Direct temperatures to the game backend."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path

from direct_history_pipeline import KST, utc
from sensor_analysis.history import SENSORS, canonical_sensor, history_row_fingerprint
from sensor_read_model import has_table, managed_sensors

DATASET_RULE_VERSION = "direct-temperature-input-2026-12-11"

# The two stored history input versions differ in timestamp normalization,
# not in the admitted temperature range or read-failure sentinel. Keep the
# validation keyed by the *stored* version, so a future producer version
# cannot silently certify its values against an older policy.
_TEMPERATURE_RULES = {
    "history-input-2026-11-24": (Decimal("-40"), Decimal("85"), Decimal("-50")),
    "history-input-2026-12-10": (Decimal("-40"), Decimal("85"), Decimal("-50")),
}


@dataclass(frozen=True)
class TemperatureRecord:
    sensor_id: str
    measurement_id: str
    measured_at: datetime
    temperature_c: Decimal
    raw_refs: tuple[str, ...]
    preprocessing_versions: tuple[str, ...]


@dataclass(frozen=True)
class IncompleteRange:
    sensor_id: str
    start: datetime
    end: datetime
    reason: str


@dataclass(frozen=True)
class TemperatureDataset:
    day: date
    start: datetime
    end: datetime
    evaluated_at: datetime
    last_checked_at: datetime | None
    complete: bool
    incomplete: tuple[IncompleteRange, ...]
    counts_by_sensor: dict[str, int]
    valid_sensor_count: int
    independent_count: int
    conflicting_timestamp_count: int
    rule_version: str
    dataset_version: str
    records: tuple[TemperatureRecord, ...]


def uncovered_ranges(start, end, completed):
    covered_until = start
    for first, last in sorted(completed):
        if first > covered_until:
            yield covered_until, first
        covered_until = max(covered_until, last)
    if covered_until < end:
        yield covered_until, end


def _assessed_temperature(row, cutoff):
    """Return a stored valid candidate, or None for an intentionally excluded row.

    Invalid/missing *assessment structure* is not the same as an assessment
    recording an invalid measurement. Never reclassify the raw measurement here.
    """
    sensor, mode, stamp, assessed, version, errors_json, temperature_json = row
    if utc(datetime.fromisoformat(assessed)) > cutoff:
        raise ValueError("Assessment not available at the requested cutoff.")
    errors = json.loads(errors_json)
    temperature = json.loads(temperature_json)
    if (not isinstance(version, str) or not version.strip()
            or not isinstance(errors, list) or any(not isinstance(e, str) for e in errors)
            or not isinstance(temperature, dict) or "value" not in temperature or "error" not in temperature
            or not (temperature["error"] is None or isinstance(temperature["error"], str))):
        raise ValueError("Invalid stored assessment.")
    if errors:
        return None
    # Structurally valid assessments with input_errors=[] have a usable identity
    # and timestamp, even when the temperature field itself was rejected.
    if canonical_sensor(sensor) != sensor or sensor is None or mode not in ("direct", "mobile"):
        raise ValueError("Missing assessed identity.")
    measured = utc(datetime.fromisoformat(stamp))
    if temperature["error"] is not None:
        return None
    value = temperature["value"]
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError("Missing assessed temperature.")
    temp = Decimal(str(value))
    if not temp.is_finite():
        raise ValueError("Non-finite assessed temperature.")
    # A missing error marker is not proof of validity: check whether this
    # value could have been accepted by its documented assessment version.
    # This is an integrity check only; never repair/re-assess stored fields.
    limits = _TEMPERATURE_RULES.get(version)
    if limits is None:
        raise ValueError("Unknown stored temperature validation rule.")
    minimum, maximum, read_failure = limits
    if temp == read_failure or not minimum <= temp <= maximum:
        raise ValueError("Stored temperature contradicts its valid assessment.")
    if mode == "mobile" and sensor in {"sensor 31", "sensor 32"} and temp == 0:
        raise ValueError("Known zero contradicts its valid mobile assessment.")
    if mode != "direct" or (sensor in {"sensor 31", "sensor 32"} and temp == 0):
        return None
    return sensor, measured, temp, version


def _scan_window(db, key, *, sensor, left, right, cutoff, has_pages,
                 has_assessments, grouped):
    """Inspect every stored page and its assessment links once, without writes.

    Keep confirmed partial measurements for diagnostics; only a complete,
    coherent cursor chain with an available assessment for each raw row may
    contribute to coverage. Repeated raw fingerprints can reference their
    original assessment from another window.
    """
    if not has_pages:
        return ("HISTORY_PAGES_UNAVAILABLE",)
    chain_ok = True
    assessments_ok = True
    cursors = set()
    count = 0
    final_seen = False
    for number, payload, cursor in db.execute(
        """SELECT page_number,rows_json,next_cursor FROM history_sync_pages
           WHERE window_key=? ORDER BY page_number""", (key,),
    ):
        count += 1
        if number != count or final_seen:
            chain_ok = False
        if cursor is None:
            final_seen = True
        elif not isinstance(cursor, str) or not cursor.strip() or cursor in cursors:
            chain_ok = False
        else:
            cursors.add(cursor)
        try:
            rows = json.loads(payload)
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("Expected a JSON object array.")
            refs = sorted({history_row_fingerprint(row) for row in rows})
        except (ValueError, TypeError, RecursionError, OverflowError):
            chain_ok = False
            continue
        if refs and not has_assessments:
            assessments_ok = False
            continue
        for offset in range(0, len(refs), 400):
            chunk = refs[offset:offset+400]
            marks = ",".join("?" for _ in chunk)
            found = set()
            for ref, *assessment in db.execute(
                f"""SELECT fingerprint,sensor,mode,measured_at,evaluated_at,
                           rule_version,input_errors,temperature
                    FROM direct_history_assessments WHERE fingerprint IN ({marks})""", chunk,
            ):
                found.add(ref)
                try:
                    candidate = _assessed_temperature(assessment, cutoff)
                except (InvalidOperation, ValueError, TypeError, OverflowError, RecursionError):
                    assessments_ok = False
                    continue
                if candidate is not None:
                    owner, stamp, temp, version = candidate
                    if owner == sensor and left <= stamp < right:
                        grouped[(sensor, stamp)][ref] = (temp, version)
            if found != set(chunk):
                assessments_ok = False
    problems = []
    if not count or not final_seen or not chain_ok:
        problems.append("HISTORY_PAGES_UNAVAILABLE")
    if not assessments_ok:
        problems.append("HISTORY_ASSESSMENTS_UNAVAILABLE")
    return tuple(problems)


def read_temperature_dataset(
    db: sqlite3.Connection,
    day: date,
    *,
    evaluated_at: datetime,
    sensors=SENSORS,
) -> TemperatureDataset:
    """Read coverage, raw pages and assessments from one SQLite snapshot."""
    owns = not db.in_transaction
    if owns:
        db.execute("BEGIN")
    try:
        return _read_temperature_dataset(db, day, evaluated_at=evaluated_at, sensors=sensors)
    finally:
        if owns:
            db.rollback()


def _read_temperature_dataset(db, day, *, evaluated_at, sensors):
    ids = managed_sensors(sensors)
    evaluated_at = utc(evaluated_at)
    start = datetime.combine(day, time.min, KST)
    end = start + timedelta(days=1)
    if end > evaluated_at:
        raise ValueError("Use a KST calendar day that has ended.")
    first, last = utc(start), utc(end)
    coverage = defaultdict(list)
    unfinished = defaultdict(list)
    damaged = defaultdict(list)
    grouped = defaultdict(dict)
    checked_times = []
    failures = {}
    has_pages = has_table(db, "history_sync_pages")
    has_assessments = has_table(db, "direct_history_assessments")
    if has_table(db, "direct_history_failures"):
        failures = {
            key: error for key, error in db.execute(
                "SELECT window_key, error FROM direct_history_failures WHERE failed_at<=?",
                (evaluated_at.isoformat(),),
            )
        }
    if has_table(db, "direct_history_windows"):
        for key, sensor, end_at, checked_at in db.execute(
            """SELECT window_key, sensor, end_at, checked_at FROM direct_history_windows
               WHERE end_at > ? AND json_extract(window_key, '$[2]') < ?""",
            (first.isoformat(), last.isoformat()),
        ):
            namespace, _, start_at, _ = json.loads(key)
            if namespace != "direct-analysis-v1" or sensor not in ids:
                continue
            left = max(first, datetime.fromisoformat(start_at))
            right = min(last, datetime.fromisoformat(end_at))
            checked = utc(datetime.fromisoformat(checked_at)) if checked_at is not None else None
            if checked is not None and checked > evaluated_at:
                continue
            problems = _scan_window(
                db, key, sensor=sensor, left=left, right=right,
                cutoff=checked if checked is not None else evaluated_at,
                has_pages=has_pages, has_assessments=has_assessments, grouped=grouped,
            )
            if checked is None:
                unfinished[sensor].append((left, right, failures.get(key, "HISTORY_INCOMPLETE")))
            elif problems:
                # A second completed request covering the same time does not
                # prove that missing raw rows/assessments in this one were
                # identical. Preserve the integrity failure even on overlap.
                damaged[sensor].extend((left, right, reason) for reason in problems)
            else:
                coverage[sensor].append((left, right))
                checked_times.append(checked)

    issues = []
    for sensor in ids:
        gaps = list(uncovered_ranges(first, last, coverage[sensor]))
        broken = damaged[sensor]
        # Normal partial requests may be superseded by a completed overlapping
        # request, but damaged *completed* evidence is always reported.
        points = sorted({t for a, b in gaps for t in (a, b)}
                        | {t for a, b, _ in broken for t in (a, b)}
                        | {t for a, b, _ in unfinished[sensor] for t in (a, b)})
        for a, b in zip(points, points[1:]):
            uncovered = any(x <= a and b <= y for x, y in gaps)
            reasons = {reason for x, y, reason in broken if x <= a and b <= y}
            if uncovered:
                reasons.update(reason for x, y, reason in unfinished[sensor] if x <= a and b <= y)
                if not reasons:
                    reasons.add("HISTORY_NOT_CHECKED")
            if reasons:
                issues.append(IncompleteRange(
                    sensor, a.astimezone(KST), b.astimezone(KST), ",".join(sorted(reasons)),
                ))

    records = []
    conflicts = 0
    for (sensor, stamp), sources in sorted(grouped.items()):
        reference_ids = tuple(sorted(sources))
        values = {temp for temp, _ in sources.values()}
        if len(values) != 1:
            conflicts += 1
            continue
        records.append(TemperatureRecord(
            sensor, f"{sensor}/{stamp.isoformat()}", stamp.astimezone(KST), values.pop(),
            reference_ids, tuple(sorted({version for _, version in sources.values()})),
        ))
    counts = Counter(record.sensor_id for record in records)
    version_input = (DATASET_RULE_VERSION, day, sorted(ids), sorted(checked_times), issues, conflicts, records)
    digest = sha256(repr(version_input).encode("utf-8")).hexdigest()
    return TemperatureDataset(
        day, start, end, evaluated_at, max(checked_times, default=None), not issues,
        tuple(issues), {sensor: counts[sensor] for sensor in ids}, len(counts), len(records),
        conflicts, DATASET_RULE_VERSION, digest, tuple(records),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--day", type=date.fromisoformat, help="KST calendar day; defaults to yesterday")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    day = args.day or (now.astimezone(KST).date() - timedelta(days=1))
    if not args.db.is_file():
        parser.error("The history database does not exist.")
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        dataset = read_temperature_dataset(db, day, evaluated_at=now)
    print(json.dumps(asdict(dataset), ensure_ascii=False, default=str))
    return int(not dataset.complete)


if __name__ == "__main__":
    raise SystemExit(main())
