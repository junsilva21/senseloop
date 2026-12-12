"""연구실 history 행의 최초 분석. 네트워크, DB, 미션 상태에 의존하지 않는다."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, localcontext
from hashlib import sha256
import json
import re
from typing import Iterable, Mapping

from analysis_policy import SETTINGS

SENSORS = tuple(f"sensor {number:02d}" for number in range(1, 35))
OPENSRC = dict(zip(("opensrc1", "opensrc2", "opensrc3", "opensrc4", "opensrc5"),
                   ("sensor 07", "sensor 15", "sensor 31", "sensor 32", "sensor 33")))
RULE_VERSION = "history-input-2026-12-10"
KNOWN_ZERO_HISTORY_PATHS = frozenset({("sensor 31", "mobile"), ("sensor 32", "mobile")})
UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def history_row_fingerprint(row: dict) -> str:
    payload = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(payload.encode("utf-8")).hexdigest()


def canonical_sensor(name: object) -> str | None:
    if not isinstance(name, str):
        return None
    name = name.strip().lower()
    if name in OPENSRC:
        return OPENSRC[name]
    match = re.fullmatch(r"sensor\s*([0-9]{1,2})", name)
    if match and 1 <= int(match[1]) <= len(SENSORS):
        return SENSORS[int(match[1]) - 1]
    return None


def number(value: object) -> Decimal | None:
    if not isinstance(value, (int, float, str, Decimal)) or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


@dataclass(frozen=True)
class Field:
    value: Decimal | None
    unit: str
    error: str | None


def check_value(raw: object, unit: str, lower: int, upper: int,
                read_failure: int, saturation: int | None = None) -> Field:
    value = number(raw)
    if raw is None:
        error = "MISSING"
    elif value is None:
        error = "INVALID_NUMBER"
    elif value == read_failure:
        error = "READ_FAILURE"
    elif saturation is not None and value == saturation:
        error = "SATURATED"
    elif not lower <= value <= upper:
        error = "OUT_OF_RANGE"
    else:
        error = None
    return Field(value, unit, error)


def measurement_time(raw: object, evaluated_at: datetime) -> tuple[datetime | None, str | None]:
    seconds = number(raw)
    if seconds is None:
        return None, "INVALID_TIMESTAMP"
    # Research API의 Unix 초는 마이크로초보다 정밀할 수 있다. 원본은 그대로
    # 저장하고 datetime 표현만 마이크로초 단위로 내림한다 (초 경계 초과 방지).
    if not -62135596800 <= seconds < 253402300800:
        return None, "INVALID_TIMESTAMP"
    # 미래 30초 경계는 정규화 *전* 원본 Decimal로 비교한다.
    delta = evaluated_at.astimezone(UTC) - EPOCH
    with localcontext() as ctx:
        ctx.prec = 40
        future_limit = (Decimal(delta.days * 86400 + delta.seconds + 30)
                        + Decimal(delta.microseconds).scaleb(-6))
        normalized = seconds.quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
        at = EPOCH + timedelta(microseconds=int(normalized * 1_000_000))
    return at, "FUTURE_TIMESTAMP" if seconds > future_limit else None


@dataclass(frozen=True)
class HistoryRow:
    raw: dict
    sensor: str | None
    mode: str | None
    measured_at: datetime | None
    evaluated_at: datetime
    input_errors: tuple[str, ...]
    temperature: Field
    gas: Field
    gas_kind: str
    rule_version: str = RULE_VERSION
    humidity: Field | None = None
    source_fingerprint: str | None = None

    @property
    def fingerprint(self) -> str:
        return self.source_fingerprint or history_row_fingerprint(self.raw)

    def usable_value(self, metric: str) -> Decimal | None:
        if metric == "TEMP":
            field = self.temperature
        elif metric in ("CO2", "ECO2") and metric == self.gas_kind:
            field = self.gas
        else:
            return None
        return field.value if not self.input_errors and field.error is None else None


def assess_history(row: Mapping, evaluated_at: datetime, *,
                   gas_kind: str | None = None,
                   known_zero_paths: frozenset[tuple[str, str]] = KNOWN_ZERO_HISTORY_PATHS) -> HistoryRow:
    """최초 판정 시각과 원본을 함께 보관한다. 재전송 시 저장된 판정을 재사용한다.

    gas_kind는 센서·경로 등록 정보에서 제공한다. 공용 co2 열 이름만으로 추정하지 않는다.
    known_zero_paths에는 해당 온도 오류가 확인된 센서·경로만 넣는다.
    """
    if evaluated_at.utcoffset() is None:
        raise ValueError("evaluated_at must have a timezone")
    if gas_kind not in {None, "CO2", "ECO2", "UNKNOWN"}:
        raise ValueError("unknown gas kind")
    evaluated_at = evaluated_at.astimezone(UTC)
    sensor = canonical_sensor(row.get("sensor"))
    raw_mode = row.get("mode")
    mode = raw_mode.strip().lower() if isinstance(raw_mode, str) else None
    if gas_kind is None:
        gas_kind = "ECO2" if mode == "mobile" and sensor in OPENSRC.values() else "UNKNOWN"
    at, time_error = measurement_time(row.get("timestamp"), evaluated_at)
    errors = []
    if sensor is None:
        errors.append("UNMANAGED_SENSOR")
    if mode not in ("direct", "mobile"):
        errors.append("UNKNOWN_MODE")
        mode = None
    if time_error:
        errors.append(time_error)
    temp = check_value(row.get("temp"), "°C", -40, 85, -50)
    if temp.value == 0 and (sensor, mode) in known_zero_paths:
        temp = Field(temp.value, temp.unit, "KNOWN_ZERO")
    gas = check_value(row.get("co2"), "ppm", 400, 64999, 0, 65000)
    return HistoryRow(deepcopy(dict(row)), sensor, mode, at, evaluated_at,
                      tuple(errors), temp, gas, gas_kind)


def nearest_direct(mobile: HistoryRow, direct_rows: Iterable[HistoryRow], metric: str) -> HistoryRow | None:
    """같은 센서·항목의 유효 Direct 후보 중 ±60초 이내 최근접. 동률이면 이전 시각."""
    if mobile.mode != "mobile" or mobile.usable_value(metric) is None:
        return None
    candidates = (entry for entry in direct_rows
                  if entry.sensor == mobile.sensor and entry.mode == "direct"
                  and entry.usable_value(metric) is not None
                  and abs(entry.measured_at - mobile.measured_at) <= timedelta(seconds=SETTINGS.comparison_tolerance_seconds))
    return min(candidates, default=None,
               key=lambda entry: (abs(entry.measured_at - mobile.measured_at), entry.measured_at))
