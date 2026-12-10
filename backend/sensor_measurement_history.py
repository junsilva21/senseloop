"""Read the last 24 hours of Direct history and its persisted query coverage."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from direct_history_pipeline import utc
from sensor_analysis.history import Field, canonical_sensor, history_row_fingerprint, number
from sensor_read_model import has_table


@dataclass(frozen=True)
class Measurement:
    measured_at: datetime | None
    checked_at: datetime
    temperature: Field
    gas: Field
    gas_kind: str
    errors: tuple[str, ...]

    def valid_value(self, metric: str) -> Decimal | None:
        if metric == "TEMP":
            field = self.temperature
        elif metric == self.gas_kind:
            field = self.gas
        else:
            return None
        return None if self.errors or field.error else field.value


@dataclass(frozen=True)
class MeasurementHistory:
    start: datetime
    end: datetime
    confirmed: tuple[tuple[datetime, datetime], ...]
    measurements: tuple[Measurement, ...]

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


def read_direct_measurement_history(
    db: sqlite3.Connection, sensor: str, *, as_of: datetime,
) -> MeasurementHistory:
    sensor = canonical_sensor(sensor)
    if sensor is None:
        raise ValueError("Unmanaged sensor.")
    end = utc(as_of)
    start = end - timedelta(days=1)
    if not all(has_table(db, table) for table in (
        "direct_history_windows", "history_sync_pages", "direct_history_assessments",
    )):
        return MeasurementHistory(start, end, (), ())

    candidates = {}
    for fingerprint, measured, checked, temp, gas, kind, errors in db.execute(
        """SELECT fingerprint, measured_at, evaluated_at, temperature, gas, gas_kind, input_errors
           FROM direct_history_assessments
           WHERE sensor=? AND mode='direct' AND evaluated_at<=?
             AND ((measured_at>=? AND measured_at<?)
                  OR (input_errors<>'[]' AND evaluated_at>=?))""",
        (sensor, end.isoformat(), start.isoformat(), end.isoformat(), start.isoformat()),
    ):
        candidates[fingerprint] = Measurement(
            datetime.fromisoformat(measured) if measured else None,
            datetime.fromisoformat(checked), stored_field(temp), stored_field(gas),
            kind, tuple(json.loads(errors)),
        )

    covered = []
    selected = {}
    for key, window_end, checked_at in db.execute(
        """SELECT window_key, end_at, checked_at FROM direct_history_windows
           WHERE sensor=? AND end_at>?""",
        (sensor, start.isoformat()),
    ):
        namespace, _, window_start, _ = json.loads(key)
        if namespace != "direct-analysis-v1":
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
            for raw in json.loads(payload):
                fingerprint = history_row_fingerprint(raw)
                item = candidates.get(fingerprint)
                if item is None:
                    continue
                in_window = item.measured_at is not None and left <= item.measured_at < right
                time_error = (
                    bool(item.errors) and start <= item.checked_at <= end
                    and (item.measured_at is None or "FUTURE_TIMESTAMP" in item.errors)
                )
                if in_window or time_error:
                    selected[fingerprint] = item
        if (
            checked_at is not None and datetime.fromisoformat(checked_at) <= end
            and complete_pages and page_count > 0 and final_page == page_count
        ):
            covered.append((left, right))

    # Repeated raw records have a single fingerprint. Do not join or synthesize measurements.
    rows = tuple(sorted(
        selected.values(), key=lambda item: (
            item.checked_at if item.errors else item.measured_at or item.checked_at,
            item.checked_at,
        ),
    ))
    return MeasurementHistory(start, end, merge_ranges(covered), rows)
