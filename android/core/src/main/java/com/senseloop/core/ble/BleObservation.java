package com.senseloop.core.ble;

/**
 * 광고 한 건의 3단계 판정 결과 (F3 FR-34·40, 통합 FR-C04).
 * ① TARGET_OBSERVED: 대상 광고를 관측했는가
 * ② PACKET_PARSED: 구조 해석에 성공했는가
 * ③ MEASUREMENT_VALID: 항목별 검사 결과 (measurement의 각 필드)
 *
 * 관측 단계(pre_active / active_qualified)는 이 객체가 정하지 않는다.
 * 세션 상태와 GPS 유효 구간을 아는 세션 계층이 관측 시각으로 붙인다.
 */
public final class BleObservation {
    private final boolean targetObserved;
    private final boolean packetParsed;
    private final String parseErrorCode;
    private final RawPacket rawPacket;
    private final Measurement measurement;
    private final AdvertisementInput input;

    private BleObservation(boolean targetObserved, boolean packetParsed, String parseErrorCode,
                           RawPacket rawPacket, Measurement measurement, AdvertisementInput input) {
        this.targetObserved = targetObserved;
        this.packetParsed = packetParsed;
        this.parseErrorCode = parseErrorCode;
        this.rawPacket = rawPacket;
        this.measurement = measurement;
        this.input = input;
    }

    static BleObservation notTarget(AdvertisementInput input) {
        return new BleObservation(false, false, null, null, null, input);
    }

    static BleObservation observedButNotParsed(AdvertisementInput input, RawPacket raw) {
        return new BleObservation(true, false, raw.getParseErrorCode(), raw, null, input);
    }

    static BleObservation parsed(AdvertisementInput input, RawPacket raw, Measurement measurement) {
        return new BleObservation(true, true, null, raw, measurement, input);
    }

    public boolean isTargetObserved() { return targetObserved; }
    public boolean isPacketParsed() { return packetParsed; }

    /** 구조 파싱 실패 사유. 파싱 성공이거나 대상이 아니면 null. */
    public String getParseErrorCode() { return parseErrorCode; }

    /** 0x181A Service Data의 원본 바이트와 실제 길이. 대상이 아니면 null. */
    public RawPacket getRawPacket() { return rawPacket; }

    /** 구조 파싱에 성공했을 때만 있다. */
    public Measurement getMeasurement() { return measurement; }

    public AdvertisementInput getInput() { return input; }

    public String getParserVersion() { return PacketParser.PARSER_VERSION; }
}
