package com.senseloop.core.ble;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/** 테스트용 패킷·광고 생성 도우미. */
final class Packets {
    private Packets() {}

    static final List<String> UUID_181A = Collections.singletonList(TargetMatcher.ENVIRONMENTAL_SENSING_UUID);

    /** 2026-11-24 무렵의 epoch 초. 최상위 비트가 0이라 signed/unsigned 해석이 같다. */
    static final long TS = 1_795_498_417L;

    static final SensorTarget SENSOR01 = new SensorTarget("sensor 01", "sensor 01", PacketType.GENERAL);

    /** 일반 센서 8바이트: CO₂ uint16, 온도×100 int16, timestamp 4바이트 (Little-Endian). */
    static byte[] general(int co2, int tempX100, long ts) {
        return ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) co2).putShort((short) tempX100).putInt((int) ts).array();
    }

    /** opensrc 13바이트: 온도×100, 습도×100, AQI, TVOC, eCO₂, timestamp. */
    static byte[] opensrc(int tempX100, int humX100, int aqi, int tvoc, int eco2, long ts) {
        return ByteBuffer.allocate(13).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) tempX100).putShort((short) humX100).put((byte) aqi)
                .putShort((short) tvoc).putShort((short) eco2).putInt((int) ts).array();
    }

    static byte[] withLength(byte[] src, int length) {
        return Arrays.copyOf(src, length);
    }

    static AdvertisementInput ad(String name, List<String> uuids, byte[] data, String mac) {
        return new AdvertisementInput(name, uuids, data, mac, -70, 1_000_000_000L, TS * 1000L);
    }

    /** 미래 판정을 통과하는 기준 시각: 측정 시각과 같은 순간. */
    static Long refAt(long tsSeconds) {
        return tsSeconds * 1000L;
    }
}
