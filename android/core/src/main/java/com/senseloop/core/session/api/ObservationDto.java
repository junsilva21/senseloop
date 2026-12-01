package com.senseloop.core.session.api;

import com.senseloop.core.ble.api.AdvertisementDto;
import com.senseloop.core.ble.api.MeasurementDto;

/**
 * Backend API v1.3 §5 Observation 한 건(관측 A의 events[] 원소) 전체.
 * BLE 쪽 필드는 ble.api.ObservationBleDto에서, 세션·GPS·기기 필드는 session.ObservationContext에서 가져온다.
 * Gson으로 보낼 때는 serializeNulls()를 켠다(`| null` 필드를 빼지 않기 위해).
 */
public final class ObservationDto {
    public final String eventId;
    public final String sensorId;
    public final String ruleVersion;
    public final String observedAt;
    public final String measuredAt;
    public final String phase;
    public final long offsetMs;
    public final boolean targetObserved;
    public final boolean packetParsed;
    public final Double distanceMeters;
    public final Double accuracyMeters;
    public final Long fixAgeMs;
    public final MeasurementDto measurement;
    public final AdvertisementDto advertisement;
    public final String parseErrorCode;
    public final String rawUnavailableReason;
    public final String parserVersion;
    public final Integer serviceDataLengthBytes;
    public final Boolean extraBytesPresent;
    public final String timestampErrorCode;
    public final String phaseAnchorAt;
    public final GpsFixDto gpsFix;
    public final DeviceEventDto deviceEvent;

    ObservationDto(String eventId, String sensorId, String ruleVersion, String observedAt, String measuredAt,
                   String phase, long offsetMs, boolean targetObserved, boolean packetParsed,
                   Double distanceMeters, Double accuracyMeters, Long fixAgeMs,
                   MeasurementDto measurement, AdvertisementDto advertisement,
                   String parseErrorCode, String rawUnavailableReason, String parserVersion,
                   Integer serviceDataLengthBytes, Boolean extraBytesPresent, String timestampErrorCode,
                   String phaseAnchorAt, GpsFixDto gpsFix, DeviceEventDto deviceEvent) {
        this.eventId = eventId;
        this.sensorId = sensorId;
        this.ruleVersion = ruleVersion;
        this.observedAt = observedAt;
        this.measuredAt = measuredAt;
        this.phase = phase;
        this.offsetMs = offsetMs;
        this.targetObserved = targetObserved;
        this.packetParsed = packetParsed;
        this.distanceMeters = distanceMeters;
        this.accuracyMeters = accuracyMeters;
        this.fixAgeMs = fixAgeMs;
        this.measurement = measurement;
        this.advertisement = advertisement;
        this.parseErrorCode = parseErrorCode;
        this.rawUnavailableReason = rawUnavailableReason;
        this.parserVersion = parserVersion;
        this.serviceDataLengthBytes = serviceDataLengthBytes;
        this.extraBytesPresent = extraBytesPresent;
        this.timestampErrorCode = timestampErrorCode;
        this.phaseAnchorAt = phaseAnchorAt;
        this.gpsFix = gpsFix;
        this.deviceEvent = deviceEvent;
    }
}
