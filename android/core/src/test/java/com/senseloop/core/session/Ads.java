package com.senseloop.core.session;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.AdvertisementProcessor;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.ble.TargetMatcher;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/** 5단계 테스트용 광고 도우미. 3단계 처리(AdvertisementProcessor)를 그대로 거친 결과를 만든다. */
final class Ads {
    private Ads() {}

    static final SensorTarget TARGET = new SensorTarget("sensor 01", "sensor 01", PacketType.GENERAL);
    static final List<String> UUIDS = Collections.singletonList(TargetMatcher.ENVIRONMENTAL_SENSING_UUID);
    /** 2026-11-22T06:00:29Z (API v1.3 관측 A 예시의 measuredAt). */
    static final long TS = 1_795_327_229L;

    static byte[] general(int co2, int tempX100, long ts) {
        return ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) co2).putShort((short) tempX100).putInt((int) ts).array();
    }

    private static BleObservation process(String name, byte[] data) {
        AdvertisementInput in = new AdvertisementInput(name, UUIDS, data, "D8:3A:DD:00:00:01", -61, 0L, 0L);
        return AdvertisementProcessor.process(TARGET, in, TS * 1000L + 60_000L);
    }

    /** 구조 정상, 온도 tempX100/100℃, CO₂ 560ppm, 측정 시각 ts. */
    static BleObservation parsed(int tempX100, long ts) {
        return process("sensor 01", general(560, tempX100, ts));
    }

    /** 구조 정상, 온도 19.5℃ (API v1.3 예시 값). */
    static BleObservation parsed() {
        return parsed(1950, TS);
    }

    /** 구조 정상이지만 온도가 읽기 실패(−50℃). 파싱 성공이므로 타격은 가능해야 한다(FR-52). */
    static BleObservation parsedWithInvalidTemperature() {
        return parsed(-5000, TS);
    }

    /** 이름·UUID는 맞지만 Service Data가 7바이트라 구조 파싱 실패. */
    static BleObservation lengthError() {
        return process("sensor 01", Arrays.copyOf(general(560, 1950, TS), 7));
    }

    /** 다른 센서 광고(이름 불일치). 대상 관측이 아니다. */
    static BleObservation otherSensor() {
        return process("sensor 02", general(560, 1950, TS));
    }
}
