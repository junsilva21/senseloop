"""FR-18: timestamp-only analysis of persisted, qualified BLE observations.

This is not a session validator or a game measurement-success check. Server
qualification gates the input; independently decode the timestamp from the
bound packet type, without requiring valid temperature or gas fields.
"""

from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from analysis_policy import SETTINGS

BLE_STALE_AFTER = timedelta(seconds=SETTINGS.ble_stale_seconds)


def aware_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def service_data(advertisement):
    """Same 0x181A AD field and length rules as the backend observation parser."""
    if not isinstance(advertisement, dict):
        return None
    raw = advertisement.get("rawData")
    if advertisement.get("rawEncoding") != "BASE64" or not isinstance(raw, str):
        return None
    try:
        data = b64decode(raw, validate=True)
    except (Base64Error, ValueError):
        return None
    found = None
    offset = 0
    while offset < len(data):
        length = data[offset]
        end = offset + 1 + length
        if length == 0:
            return found if not any(data[offset + 1:]) else None
        if end > len(data):
            return None
        field = data[offset + 1:end]
        if field.startswith(b"\x16\x1a\x18"):
            if found is not None:
                return None
            found = field[3:]
        offset = end
    return found


@dataclass(frozen=True)
class BleMeasurementTime:
    session_id: str
    event_id: str
    packet_type: str
    observed_at: datetime
    measured_at: datetime

    @property
    def age(self):
        return self.observed_at - self.measured_at

    @property
    def reason(self):
        return "BLE_DATA_STALE" if self.age >= BLE_STALE_AFTER else None


def measurement_time_evidence(event, binding, session_id):
    """Return valid timestamp evidence, or None (never fabricate a timestamp).

    Caller admits only server-verified, stored ACTIVE target observations.
    Use the original observation time, not the current admin query or receipt.
    """
    if not isinstance(event, dict) or not isinstance(binding, dict):
        return None
    if binding.get("labId") != event.get("sensorId"):
        return None
    if event.get("packetParsed") is not True:
        return None
    event_id = event.get("eventId")
    if not isinstance(event_id, str) or not event_id:
        return None
    advertisement = event.get("advertisement")
    if not isinstance(advertisement, dict) or not binding.get("bleName"):
        return None
    if advertisement.get("bleName") != binding["bleName"]:
        return None
    packet_type = binding.get("packetType")
    raw = service_data(advertisement)
    if raw is None:
        return None
    if packet_type == "GENERAL" and len(raw) == 8:
        # The GENERAL sign bit is ambiguous under the approved packet contract.
        epoch = int.from_bytes(raw[4:8], "little", signed=True)
    elif packet_type == "OPENSRC" and len(raw) >= 13:
        epoch = int.from_bytes(raw[9:13], "little")
    else:
        return None
    if epoch < 0:
        return None
    observed = aware_timestamp(event.get("observedAt"))
    measured = aware_timestamp(event.get("measuredAt"))
    if observed is None or measured is None:
        return None
    if measured != datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=epoch):
        return None
    # Existing backend admits no measuredAt after observedAt; keep this
    # stricter upstream gate rather than relaxing it to the +30s input policy.
    if measured > observed:
        return None
    return BleMeasurementTime(session_id, event_id, packet_type, observed, measured)


def latest_evidence(previous, candidate):
    if candidate is None:
        return previous
    if previous is None or candidate.observed_at > previous.observed_at:
        return candidate
    if candidate.observed_at < previous.observed_at:
        return previous
    # Simultaneous observations cannot demonstrate a subsequent recovery.
    # Keep the older measurement (conservative on freshness); stable ID tie.
    return min((previous, candidate),
               key=lambda evidence: (evidence.measured_at, evidence.session_id, evidence.event_id))
