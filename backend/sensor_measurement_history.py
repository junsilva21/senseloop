"""Read the last 24 hours of Direct history and its persisted query coverage."""

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from analysis_policy import SETTINGS, require_policy
from direct_history_pipeline import utc
from history_page_payload import page_members
from sensor_analysis.history import (
    Field, HistoryRow, canonical_sensor, nearest_direct, number,
)
from sensor_read_model import has_table


@dataclass(frozen=True)
class MeasurementHistory:
    start: datetime
    end: datetime
    confirmed: tuple[tuple[datetime, datetime], ...]
    measurements: tuple[HistoryRow, ...]
    mode: str = "direct"
    checked_at: datetime | None = None

    @property
    def missing_ranges(self) -> tuple[tuple[datetime, datetime], ...]:
        ranges = []
        cursor = self.start
        for start, end in self.confirmed:
            if cursor < start:
                ranges.append((cursor, start))
            cursor = end
        if cursor < self.end:
            ranges.append((cursor, self.end))
        return tuple(ranges)


def merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def stored_field(payload: str) -> Field:
    field = json.loads(payload)
    return Field(number(field["value"]), field["unit"], field["error"])


def read_measurement_history(
    db: sqlite3.Connection, sensor: str, *, mode: str, as_of: datetime,
    start: datetime | None = None, end: datetime | None = None,
) -> MeasurementHistory:
    require_policy(db)
    sensor = canonical_sensor(sensor)
    if sensor is None:
        raise ValueError("Unmanaged sensor.")
    table = {"direct": "direct_history_windows", "mobile": "mobile_history_windows"}.get(mode)
    if table is None:
        raise ValueError("Invalid history mode.")
    as_of = utc(as_of)
    end = utc(end) if end is not None else as_of
    start = utc(start) if start is not None else end - timedelta(days=1)
    if not all(has_table(db, table) for table in (
        table, "history_sync_pages", "direct_history_assessments",
    )):
        return MeasurementHistory(start, end, (), (), mode)

    candidates = {}
    for fingerprint, measured, checked, temp, gas, kind, errors, version in db.execute(
        """SELECT fingerprint, measured_at, evaluated_at, temperature, gas, gas_kind, input_errors, rule_version
           FROM direct_history_assessments
           WHERE sensor=? AND mode=? AND evaluated_at<=?
             AND ((measured_at>=? AND measured_at<?)
                  OR (input_errors<>'[]' AND evaluated_at>=?))""",
        (sensor, mode, as_of.isoformat(), start.isoformat(), end.isoformat(), start.isoformat()),
    ):
        candidates[fingerprint] = HistoryRow(
            {}, sensor, mode,
            datetime.fromisoformat(measured) if measured else None,
            datetime.fromisoformat(checked), tuple(json.loads(errors)),
            stored_field(temp), stored_field(gas), kind, version, source_fingerprint=fingerprint,
        )

    covered = []
    checked_times = []
    selected = {}
    for key, window_end, checked_at in db.execute(
        f"""SELECT window_key, end_at, checked_at FROM {table}
           WHERE sensor=? AND end_at>?""",
        (sensor, start.isoformat()),
    ):
        namespace, _, window_start, _ = json.loads(key)
        if namespace != f"{mode}-analysis-v1":
            continue
        left = max(start, datetime.fromisoformat(window_start))
        right = min(end, datetime.fromisoformat(window_end))
        if left >= right:
            continue
        page_count = 0
        complete_pages = True
        final_page = None
        for page, payload, cursor in db.execute(
            """SELECT page_number, rows_json, next_cursor FROM history_sync_pages
               WHERE window_key=? ORDER BY page_number""",
            (key,),
        ):
            page_count += 1
            complete_pages = complete_pages and page_count == page and final_page is None
            if cursor is None:
                final_page = page
            try:
                _, members = page_members(payload)
            except (ValueError, TypeError, RecursionError):
                complete_pages = False
                continue
            for fingerprint, raw in members.items():
                item = candidates.get(fingerprint)
                if item is None:
                    continue
                in_window = item.measured_at is not None and left <= item.measured_at < right
                time_error = (
                    bool(item.input_errors) and start <= item.evaluated_at <= end
                    and (item.measured_at is None or "FUTURE_TIMESTAMP" in item.input_errors)
                )
                if (in_window or time_error) and (raw is not None or fingerprint not in selected):
                    selected[fingerprint] = replace(item, raw=raw or {})
        if (
            checked_at is not None and datetime.fromisoformat(checked_at) <= as_of
            and complete_pages and page_count > 0 and final_page == page_count
        ):
            covered.append((left, right))
            checked_times.append(datetime.fromisoformat(checked_at))

    # Repeated raw records have a single fingerprint. Do not join or synthesize measurements.
    rows = tuple(sorted(
        selected.values(), key=lambda item: (
            item.evaluated_at if item.input_errors else item.measured_at or item.evaluated_at,
            item.evaluated_at,
        ),
    ))
    return MeasurementHistory(start, end, merge_ranges(covered), rows, mode, max(checked_times, default=None))


def read_direct_measurement_history(
    db: sqlite3.Connection, sensor: str, *, as_of: datetime,
) -> MeasurementHistory:
    return read_measurement_history(db, sensor, mode="direct", as_of=as_of)


@dataclass(frozen=True)
class MeasurementComparison:
    metric: str
    mobile: HistoryRow | None
    direct: HistoryRow | None
    unavailable_reason: str | None = None
    nearby_direct: HistoryRow | None = None


def valid_gas(row: HistoryRow) -> bool:
    return (
        row.measured_at is not None and not row.input_errors
        and row.gas.error is None and row.gas.value is not None
    )


def nearest_gas_reference(mobile: HistoryRow, direct: MeasurementHistory) -> HistoryRow | None:
    candidates = (
        row for row in direct.measurements
        if row.sensor == mobile.sensor and row.mode == "direct" and valid_gas(row)
        and abs(row.measured_at - mobile.measured_at) <= timedelta(seconds=SETTINGS.comparison_tolerance_seconds)
    )
    return min(
        candidates, key=lambda row: (abs(row.measured_at - mobile.measured_at), row.measured_at),
        default=None,
    )


def compare_latest_measurements(
    direct: MeasurementHistory, mobile: MeasurementHistory,
) -> tuple[MeasurementComparison, ...]:
    """Compare each Mobile metric independently against the closest eligible Direct record."""
    comparisons = []
    gas_metrics = [metric for metric in ("CO2", "ECO2")
                   if any(row.gas_kind == metric for row in mobile.measurements)]
    metrics = ["TEMP", *gas_metrics]
    for metric in metrics:
        mobiles = [row for row in mobile.measurements if row.usable_value(metric) is not None]
        latest = max(mobiles, key=lambda row: row.measured_at, default=None)
        if latest is None:
            comparisons.append(MeasurementComparison(metric, None, None, "MOBILE_VALUE_UNAVAILABLE"))
            continue
        if len({row.usable_value(metric) for row in mobiles if row.measured_at == latest.measured_at}) > 1:
            comparisons.append(MeasurementComparison(metric, latest, None, "MOBILE_VALUE_CONFLICT"))
            continue
        closest = nearest_direct(latest, direct.measurements, metric)
        if closest is None:
            reference = nearest_gas_reference(latest, direct) if metric != "TEMP" else None
            reason = ("NO_VALID_DIRECT_WITHIN_60_SECONDS" if SETTINGS.comparison_tolerance_seconds == 60
                      else "NO_VALID_DIRECT_WITHIN_CONFIGURED_WINDOW")
            if reference is not None:
                reason = (
                    "DIRECT_GAS_KIND_UNCONFIRMED" if reference.gas_kind == "UNKNOWN"
                    else "GAS_KIND_MISMATCH"
                )
            comparisons.append(MeasurementComparison(metric, latest, None, reason, reference))
            continue
        same_stamp_values = {
            row.usable_value(metric) for row in direct.measurements
            if row.sensor == latest.sensor and row.measured_at == closest.measured_at
            and row.usable_value(metric) is not None
        }
        if len(same_stamp_values) > 1:
            comparisons.append(MeasurementComparison(metric, latest, None, "DIRECT_VALUE_CONFLICT"))
            continue
        comparisons.append(MeasurementComparison(metric, latest, closest))
    unknown_mobile = max(
        (row for row in mobile.measurements if row.gas_kind == "UNKNOWN" and valid_gas(row)),
        key=lambda row: row.measured_at, default=None,
    )
    if unknown_mobile is not None:
        comparisons.append(MeasurementComparison(
            "UNKNOWN", unknown_mobile, None, "MOBILE_GAS_KIND_UNCONFIRMED",
            nearest_gas_reference(unknown_mobile, direct),
        ))
    elif not gas_metrics:
        comparisons.append(MeasurementComparison("UNKNOWN", None, None, "MOBILE_VALUE_UNAVAILABLE"))
    return tuple(comparisons)
