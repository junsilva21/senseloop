package com.senseloop.core.ble;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/**
 * 0x181A Service Data의 구조 파서 (API v4 §3, F3 FR-36~39, 통합 FR-F09~F10).
 * 이 클래스는 길이와 바이트 해석만 한다. 값의 범위·알려진 오류·미래 시각은 MeasurementValidator가 검사한다.
 * 광고 전체 AD 바이트에서 Service Data를 꺼내는 일은 AdStructureParser가 한다.
 */
public final class PacketParser {
    /** 관측 사건에 함께 보낼 파서 버전 (통합 FR-F15, API v1.2 parserVersion). 표기는 Core가 정한다. */
    public static final String PARSER_VERSION = "core-parser-1";

    static final int GENERAL_LENGTH = 8;
    static final int OPENSRC_MIN_LENGTH = 13;

    private PacketParser() {}

    public static RawPacket parse(PacketType type, byte[] serviceData) {
        if (type == null) throw new IllegalArgumentException("type");
        if (serviceData == null) return RawPacket.failure(type, null, ErrorCodes.NO_SERVICE_DATA);
        return type == PacketType.GENERAL ? parseGeneral(serviceData) : parseOpensrc(serviceData);
    }

    /**
     * 일반 센서: 정확히 8바이트, Little-Endian.
     * offset 0~1 CO₂ uint16(ppm), 2~3 온도×100 int16, 4~7 timestamp 4바이트.
     * 7·9바이트는 0을 채우거나 잘라 쓰지 않고 구조 파싱 실패로 둔다.
     */
    static RawPacket parseGeneral(byte[] raw) {
        if (raw.length != GENERAL_LENGTH) return RawPacket.failure(PacketType.GENERAL, raw, ErrorCodes.INVALID_LENGTH);
        ByteBuffer buf = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
        int co2 = buf.getShort() & 0xFFFF;          // Java short의 부호 확장을 제거한다
        int temperatureX100 = buf.getShort();        // 음수 온도의 부호를 유지한다
        int signed = buf.getInt();
        long unsigned = signed & 0xFFFFFFFFL;
        // API v4는 일반 timestamp의 부호를 적지 않았다. 최상위 비트가 1이면 두 해석이 달라지므로 모호하다(F3 FR-37).
        boolean ambiguous = signed < 0;
        return RawPacket.general(raw, co2, temperatureX100, unsigned, ambiguous);
    }

    /**
     * opensrc1~5: 13바이트 이상이면 앞 13바이트만, Little-Endian.
     * offset 0~1 온도×100 int16, 2~3 습도×100 uint16, 4 AQI uint8, 5~6 TVOC uint16(ppb),
     * 7~8 eCO₂ uint16(ppm), 9~12 timestamp uint32.
     */
    static RawPacket parseOpensrc(byte[] raw) {
        if (raw.length < OPENSRC_MIN_LENGTH) return RawPacket.failure(PacketType.OPENSRC, raw, ErrorCodes.INVALID_LENGTH);
        ByteBuffer buf = ByteBuffer.wrap(raw, 0, OPENSRC_MIN_LENGTH).order(ByteOrder.LITTLE_ENDIAN);
        int temperatureX100 = buf.getShort();
        int humidityX100 = buf.getShort() & 0xFFFF;
        int aqi = buf.get() & 0xFF;
        int tvoc = buf.getShort() & 0xFFFF;
        int eco2 = buf.getShort() & 0xFFFF;
        long timestamp = buf.getInt() & 0xFFFFFFFFL;
        return RawPacket.opensrc(raw, temperatureX100, humidityX100, aqi, tvoc, eco2, timestamp);
    }
}
