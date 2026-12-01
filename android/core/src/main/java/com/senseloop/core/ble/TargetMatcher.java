package com.senseloop.core.ble;

import java.util.Collection;
import java.util.Locale;

/**
 * 광고가 세션 대상인지 판정한다 (F3 FR-33, 통합 FR-F08).
 * 조건은 두 가지다. Local Name이 정확히 일치하고, Service UUID 0x181A가 있어야 한다.
 * MAC 주소는 판정에 쓰지 않는다. 그래서 MAC만 같은 광고는 대상이 아니다.
 */
public final class TargetMatcher {
    /** 16비트 0x181A(Environmental Sensing)를 Bluetooth Base UUID로 늘린 표현. */
    public static final String ENVIRONMENTAL_SENSING_UUID = "0000181a-0000-1000-8000-00805f9b34fb";

    private TargetMatcher() {}

    /**
     * @param target       세션 대상 등록 정보
     * @param localName    광고의 Local Name (없으면 null)
     * @param serviceUuids 광고에 실린 Service UUID와 Service Data 키를 합친 목록 (128비트 문자열)
     */
    public static boolean isTarget(SensorTarget target, String localName, Collection<String> serviceUuids) {
        if (target == null || localName == null || serviceUuids == null) return false;
        // 접두·공백 유사 매칭을 하지 않는다. 표기 차이는 등록 정보로 확인한다.
        if (!target.getBleName().equals(localName)) return false;
        return hasEnvironmentalSensingUuid(serviceUuids);
    }

    static boolean hasEnvironmentalSensingUuid(Collection<String> serviceUuids) {
        for (String uuid : serviceUuids) {
            if (uuid != null && ENVIRONMENTAL_SENSING_UUID.equals(uuid.toLowerCase(Locale.ROOT))) {
                return true;
            }
        }
        return false;
    }
}
