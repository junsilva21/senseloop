"""FR-08/09/15~17: independent quality assessment of qualified field packets.

Only callers with persisted, server-qualified ACTIVE observations may use this
adapter. Research Mobile and field BLE are separate evidence sources. A
timestamp-invalid packet can warn, but cannot contribute independent samples.
"""

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from known_sensor_issues import apply_registered_zero_rules
from sensor_analysis.ble_timestamp import aware_timestamp, measurement_time_evidence, service_data
from sensor_analysis.history import Field, HistoryRow, SENSORS, check_value
from sensor_analysis.quality import QualityReport, evaluate_measurement_quality

BLE_INPUT_RULE_VERSION = "field-ble-input-2026-11-24"
KNOWN_ZERO_BLE = {"opensrc3": "sensor 31", "opensrc4": "sensor 32"}


def assess_ble_quality(event, binding, session_id, *, zero_rules=None):
    """Decode fields from original bytes, not untrusted extra numeric claims.

    Unparsed/malformed packets retain advertising evidence elsewhere, but do
    not supply field values. A structurally parsed packet with a missing or
    contradictory timestamp remains a timestamp warning, not a normal sample.
    """
    if not isinstance(event, dict) or not isinstance(binding, dict):
        return None
    sensor = event.get("sensorId")
    if sensor not in SENSORS or binding.get("labId") != sensor:
        return None
    if (event.get("phase") != "ACTIVE" or event.get("targetObserved") is not True
            or event.get("packetParsed") is not True):
        return None
    event_id = event.get("eventId")
    observed = aware_timestamp(event.get("observedAt"))
    advertisement = event.get("advertisement")
    if (not isinstance(event_id, str) or not event_id or observed is None
            or not isinstance(advertisement, dict) or not binding.get("bleName")
            or advertisement.get("bleName") != binding["bleName"]):
        return None
    packet_type = binding.get("packetType")
    raw_bytes = service_data(advertisement)
    if raw_bytes is None:
        return None
    humidity = None
    known_zero = packet_type == "OPENSRC" and KNOWN_ZERO_BLE.get(binding["bleName"]) == sensor
    if packet_type == "GENERAL" and len(raw_bytes) == 8:
        temp = int.from_bytes(raw_bytes[2:4], "little", signed=True)
        gas = int.from_bytes(raw_bytes[0:2], "little")
        kind = "CO2"
    elif packet_type == "OPENSRC" and len(raw_bytes) >= 13:
        temp = int.from_bytes(raw_bytes[0:2], "little", signed=True)
        gas = int.from_bytes(raw_bytes[7:9], "little")
        humidity_value = Decimal(int.from_bytes(raw_bytes[2:4], "little")) / 100
        humidity = Field(humidity_value, "%", "KNOWN_ZERO" if known_zero and humidity_value == 0 else "NOT_CHECKED")
        kind = "ECO2"
    else:
        return None
    # Match the already-approved stricter BLE timestamp gate (no future time).
    time_proof = measurement_time_evidence(event, binding, session_id)
    measured = time_proof.measured_at if time_proof is not None else None
    claimed = aware_timestamp(event.get("measuredAt"))
    errors = () if measured is not None else ("INVALID_TIMESTAMP",)
    if claimed is not None and claimed > observed:
        errors = ("FUTURE_TIMESTAMP",)
    temperature = check_value(Decimal(temp) / 100, "°C", -40, 85, -50)
    if temperature.value == 0 and known_zero:
        temperature = Field(temperature.value, temperature.unit, "KNOWN_ZERO")
    gas_field = check_value(gas, "ppm", 400, 64999, 0, 65000)
    # Keep a deterministic link back to the immutable source record.
    raw = {"source": "field-ble", "sensor": sensor, "sessionId": session_id,
           "eventId": event_id, "packetType": packet_type,
           "observedAt": observed.isoformat(),
           "measuredAt": event.get("measuredAt") if isinstance(event.get("measuredAt"), str) else None,
           "serviceData": raw_bytes.hex()}
    row = HistoryRow(raw, sensor, "ble", measured, observed, errors,
                     temperature, gas_field, kind, BLE_INPUT_RULE_VERSION, humidity=humidity)
    return apply_registered_zero_rules(row, zero_rules) if zero_rules else row


@dataclass(frozen=True)
class BleQualityReplay:
    report: QualityReport
    references: dict[str, tuple[str, str]]


def ble_frame_fingerprint(raw):
    if "serviceDataHash" in raw:
        return raw["serviceDataHash"]
    return sha256(raw["serviceData"].encode("ascii")).hexdigest()


def _identity(row):
    # Same actual sample, irrespective of which device/session advertised it.
    # Keep contradictory data at the same timestamp for ambiguity evaluation.
    if row.measured_at is None:
        return (row.sensor, row.gas_kind, ble_frame_fingerprint(row.raw),
                row.raw["measuredAt"], row.input_errors)
    return (row.sensor, row.gas_kind, row.measured_at,
            row.temperature, row.gas)


def replay_ble_quality(rows, *, as_of):
    """Rebuild state in actual observation order from the stored source rows.

    Repeated identical advertisements cannot refresh the apparent assessment
    time, and distinct measured timestamps retain identical numeric values.
    Transition times are observation times, not server receipt or read time.
    """
    ordered = sorted(
        (row for row in rows if row is not None and row.evaluated_at <= as_of),
        key=lambda row: (row.evaluated_at, row.raw["sessionId"], row.raw["eventId"]),
    )
    unique = {}
    for row in ordered:
        unique.setdefault(_identity(row), row)
    if not unique:
        return None
    accepted = tuple(unique.values())
    report = evaluate_measurement_quality(
        accepted, as_of=max(row.evaluated_at for row in accepted),
    )
    references = {row.fingerprint: (row.raw["sessionId"], row.raw["eventId"])
                  for row in accepted}
    return BleQualityReplay(report, references)
