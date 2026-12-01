package com.senseloop.core.ble;

/**
 * 한 측정 항목의 검사 결과.
 * NOT_CHECKED는 검사 규칙이 자료에 없거나(습도·AQI·TVOC 범위) 기준 시각이 없어 판정하지 못한 경우다.
 * NOT_CHECKED를 정상으로 간주해 Research 업로드나 성공 보너스 근거로 쓰면 안 된다.
 */
public enum Validity {
    VALID,
    INVALID,
    NOT_CHECKED
}
