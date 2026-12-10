"""Provide one KST day's valid Direct temperatures to the game backend."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from direct_history_pipeline import KST, utc
from sensor_analysis.history import SENSORS, history_row_fingerprint
from sensor_read_model import has_table, managed_sensors

DATASET_RULE_VERSION = "direct-temperature-input-2026-11-24"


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


def read_temperature_dataset(
    db: sqlite3.Connection,
    day: date,
    *,
    evaluated_at: datetime,
    sensors=SENSORS,
) -> TemperatureDataset:
    """Read existing coverage and preprocessed records in a consistent DB snapshot."""
    ids = managed_sensors(sensors)
    evaluated_at = utc(evaluated_at)
    start = datetime.combine(day, time.min, KST)
    end = start + timedelta(days=1)
    if end > evaluated_at:
        raise ValueError("Use a KST calendar day that has ended.")
    first, last = utc(start), utc(end)
    coverage = defaultdict(list)
    unfinished = defaultdict(list)
    eligible_windows = {}
    checked_times = []
    failures = {}
    has_pages = has_table(db, "history_sync_pages")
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
            if checked_at is not None and datetime.fromisoformat(checked_at) > evaluated_at:
                continue
            eligible_windows[key] = (sensor, left, right)
            if checked_at is None:
                unfinished[sensor].append((left, right, failures.get(key, "HISTORY_INCOMPLETE")))
            else:
                pages = db.execute(
                    """SELECT COUNT(*), MAX(page_number),
                              MAX(CASE WHEN next_cursor IS NULL THEN page_number END)
                       FROM history_sync_pages WHERE window_key=?""",
                    (key,),
                ).fetchone() if has_pages else (0, None, None)
                if pages[0] != pages[1] or pages[1] != pages[2]:
                    unfinished[sensor].append((left, right, "HISTORY_PAGES_UNAVAILABLE"))
                else:
                    coverage[sensor].append((left, right))
                    checked_times.append(datetime.fromisoformat(checked_at))

    issues = []
    for sensor in ids:
        for left, right in uncovered_ranges(first, last, coverage[sensor]):
            # Split at partially queried boundaries so each missing segment has its own reason.
            segments = [
                (max(left, a), min(right, b), reason)
                for a, b, reason in unfinished[sensor] if left < b and a < right
            ]
            points = sorted({left, right, *(t for a, b, _ in segments for t in (a, b))})
            for a, b in zip(points, points[1:]):
                reasons = sorted({reason for x, y, reason in segments if x <= a and b <= y})
                issues.append(IncompleteRange(
                    sensor, a.astimezone(KST), b.astimezone(KST),
                    ",".join(reasons) if reasons else "HISTORY_NOT_CHECKED",
                ))

    grouped = defaultdict(dict)
    if eligible_windows and has_pages and has_table(db, "direct_history_assessments"):
        candidates = {}
        for ref, sensor, stamp, value, version in db.execute(
            """SELECT fingerprint, sensor, measured_at, json_extract(temperature, '$.value'), rule_version
               FROM direct_history_assessments
               WHERE mode='direct' AND input_errors='[]'
                 AND json_extract(temperature, '$.error') IS NULL
                 AND measured_at>=? AND measured_at<? AND evaluated_at<=?""",
            (first.isoformat(), last.isoformat(), evaluated_at.isoformat()),
        ):
            temp = Decimal(value)
            if sensor in ids and not (sensor in {"sensor 31", "sensor 32"} and temp == 0):
                candidates[ref] = (sensor, datetime.fromisoformat(stamp), temp, version)

        # Link every sample to a page returned for its own sensor and covered time range.
        for window, (sensor, left, right) in eligible_windows.items():
            for (payload,) in db.execute(
                "SELECT rows_json FROM history_sync_pages WHERE window_key=?", (window,),
            ):
                for row in json.loads(payload):
                    ref = history_row_fingerprint(row)
                    candidate = candidates.get(ref)
                    if candidate is not None:
                        source_sensor, stamp, temp, version = candidate
                        if source_sensor == sensor and left <= stamp < right:
                            grouped[(sensor, stamp)][ref] = (temp, version)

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
