package com.senseloop.core.ble;

import java.util.Arrays;

/**
 * 구조 파싱 결과. 값의 유효성은 아직 검사하지 않은 상태다.
 * 구조 파싱이 실패해도(packetParsed=false) 원본 바이트와 실제 길이는 남긴다 (F3 FR-36·40·41).
 */
public final class RawPacket {
    private final PacketType packetType;
    private final byte[] rawServiceData;
    private final int actualLength;
    private final boolean packetParsed;
    private final String parseErrorCode;

    // 구조 파싱 성공 시에만 의미가 있다.
    private final int temperatureX100;   // int16, 부호 유지
    private final int humidityX100;      // uint16 (OPENSRC)
    private final int aqi;               // uint8 (OPENSRC)
    private final int tvocPpb;           // uint16 (OPENSRC)
    private final int co2Ppm;            // uint16. GENERAL은 CO₂, OPENSRC는 eCO₂
    private final long timestampUnsigned; // 4바이트를 unsigned로 읽은 값
    private final boolean timestampSignAmbiguous; // GENERAL에서 최상위 비트가 1

    private RawPacket(PacketType packetType, byte[] rawServiceData, boolean packetParsed, String parseErrorCode,
                      int temperatureX100, int humidityX100, int aqi, int tvocPpb, int co2Ppm,
                      long timestampUnsigned, boolean timestampSignAmbiguous) {
        this.packetType = packetType;
        this.rawServiceData = rawServiceData == null ? null : rawServiceData.clone();
        this.actualLength = rawServiceData == null ? 0 : rawServiceData.length;
        this.packetParsed = packetParsed;
        this.parseErrorCode = parseErrorCode;
        this.temperatureX100 = temperatureX100;
        this.humidityX100 = humidityX100;
        this.aqi = aqi;
        this.tvocPpb = tvocPpb;
        this.co2Ppm = co2Ppm;
        this.timestampUnsigned = timestampUnsigned;
        this.timestampSignAmbiguous = timestampSignAmbiguous;
    }

    static RawPacket failure(PacketType type, byte[] raw, String errorCode) {
        return new RawPacket(type, raw, false, errorCode, 0, 0, 0, 0, 0, 0L, false);
    }

    static RawPacket general(byte[] raw, int co2Ppm, int temperatureX100, long timestampUnsigned,
                             boolean signAmbiguous) {
        return new RawPacket(PacketType.GENERAL, raw, true, null,
                temperatureX100, 0, 0, 0, co2Ppm, timestampUnsigned, signAmbiguous);
    }

    static RawPacket opensrc(byte[] raw, int temperatureX100, int humidityX100, int aqi, int tvocPpb,
                             int eco2Ppm, long timestampUnsigned) {
        return new RawPacket(PacketType.OPENSRC, raw, true, null,
                temperatureX100, humidityX100, aqi, tvocPpb, eco2Ppm, timestampUnsigned, false);
    }

    public PacketType getPacketType() { return packetType; }
    public byte[] getRawServiceData() { return rawServiceData == null ? null : rawServiceData.clone(); }
    public int getActualLength() { return actualLength; }
    public boolean isPacketParsed() { return packetParsed; }
    public String getParseErrorCode() { return parseErrorCode; }
    public int getTemperatureX100() { return temperatureX100; }
    public int getHumidityX100() { return humidityX100; }
    public int getAqi() { return aqi; }
    public int getTvocPpb() { return tvocPpb; }
    /** GENERAL은 실제 CO₂, OPENSRC는 eCO₂. 이름을 섞지 않도록 Measurement에서 co2Kind로 구분한다. */
    public int getCo2Ppm() { return co2Ppm; }
    public long getTimestampUnsigned() { return timestampUnsigned; }
    public boolean isTimestampSignAmbiguous() { return timestampSignAmbiguous; }

    /** API v1.2 serviceDataLengthBytes. Service Data가 없으면 null(0으로 바꾸지 않는다). */
    public Integer getServiceDataLengthBytes() {
        return rawServiceData == null ? null : Integer.valueOf(actualLength);
    }

    /**
     * API v1.2 extraBytesPresent. 구조 규칙이 정한 길이 뒤에 바이트가 더 있는가.
     * 값을 확정할 수 없으면 추정하지 않고 null을 돌려준다(v1.2 §5 "불명확한 항목은 null").
     * - GENERAL: 정확히 8바이트로 파싱에 성공하면 false. 길이 오류(7·9바이트 등)는 구조가 없으므로 null
     * - OPENSRC: 13바이트 이상이면 13보다 긴지 여부. 13바이트 미만이면 null
     * - Service Data 없음: null
     */
    public Boolean getExtraBytesPresent() {
        if (rawServiceData == null) return null;
        if (packetType == PacketType.GENERAL) return packetParsed ? Boolean.FALSE : null;
        if (actualLength < PacketParser.OPENSRC_MIN_LENGTH) return null;
        return Boolean.valueOf(actualLength > PacketParser.OPENSRC_MIN_LENGTH);
    }

    @Override
    public String toString() {
        return "RawPacket{" + packetType + ", len=" + actualLength + ", parsed=" + packetParsed
                + (parseErrorCode == null ? "" : ", err=" + parseErrorCode)
                + ", raw=" + Arrays.toString(rawServiceData) + "}";
    }
}
