package com.senseloop.core.ble.api;

/**
 * Backend API v1.2 §5 Observation 중에서 BLE 광고 한 건만으로 정해지는 필드.
 *
 * 나머지 필드(eventId, sensorId, ruleVersion, observedAt, phase, offsetMs, distanceMeters, accuracyMeters,
 * fixAgeMs, gpsFix, deviceEvent, phaseAnchorAt)는 세션·GPS를 아는 계층(4~5단계)이 채운다.
 * 예를 들어 observedAt은 단말 벽시계가 아니라 phaseAnchorAt + offsetMs로 맞춰야 서버 대조를 통과한다.
 * 그래서 이 클래스에 넣지 않았다. 세션 계층의 Observation DTO는 아래 필드를 같은 이름으로 복사한다.
 */
public final class ObservationBleDto {
    public final boolean targetObserved;
    public final boolean packetParsed;
    /** RFC 3339 UTC. 부호가 모호하거나 파싱에 실패하면 null. */
    public final String measuredAt;
    public final MeasurementDto measurement;
    public final AdvertisementDto advertisement;
    public final String parseErrorCode;
    public final String rawUnavailableReason;
    public final String parserVersion;
    public final Integer serviceDataLengthBytes;
    public final Boolean extraBytesPresent;
    public final String timestampErrorCode;

    ObservationBleDto(boolean targetObserved, boolean packetParsed, String measuredAt, MeasurementDto measurement,
                      AdvertisementDto advertisement, String parseErrorCode, String rawUnavailableReason,
                      String parserVersion, Integer serviceDataLengthBytes, Boolean extraBytesPresent,
                      String timestampErrorCode) {
        this.targetObserved = targetObserved;
        this.packetParsed = packetParsed;
        this.measuredAt = measuredAt;
        this.measurement = measurement;
        this.advertisement = advertisement;
        this.parseErrorCode = parseErrorCode;
        this.rawUnavailableReason = rawUnavailableReason;
        this.parserVersion = parserVersion;
        this.serviceDataLengthBytes = serviceDataLengthBytes;
        this.extraBytesPresent = extraBytesPresent;
        this.timestampErrorCode = timestampErrorCode;
    }
}
