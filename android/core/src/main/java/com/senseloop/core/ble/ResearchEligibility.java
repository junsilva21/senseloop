package com.senseloop.core.ble;

/**
 * 측정 한 건을 연구실 Research 큐에 넣어도 되는지 판정한다 (F3 FR-75, 통합 FR-F18).
 * 큐 자체(센서별 10초·앱 전체 1초, 영속 중복키, 7일, UNKNOWN)는 7단계에서 따로 만든다.
 */
public final class ResearchEligibility {
    public enum Reason {
        ELIGIBLE,
        /** 같은 측정의 반복 광고. 이미 판정한 측정이다 */
        DUPLICATE_MEASUREMENT,
        /** 같은 timestamp에 다른 값. 보류한다 */
        CONFLICTING_MEASUREMENT,
        /** 온도가 무효 (opensrc3·4의 온도 0 포함) */
        TEMPERATURE_INVALID,
        /** CO₂ 또는 eCO₂가 무효 */
        CO2_INVALID,
        /** 시각이 무효 (부호 모호·미래) */
        TIMESTAMP_INVALID,
        /** 신뢰할 서버 시각 기준점이 없어 미래 시각을 확인하지 못함. 기준점을 다시 얻으면 재판정한다 */
        TIMESTAMP_UNVERIFIED
    }

    private ResearchEligibility() {}

    public static Reason evaluate(Measurement m, MeasurementDeduplicator.Status status) {
        if (status == MeasurementDeduplicator.Status.DUPLICATE) return Reason.DUPLICATE_MEASUREMENT;
        if (status == MeasurementDeduplicator.Status.CONFLICT) return Reason.CONFLICTING_MEASUREMENT;
        if (m.getTemperature().getValidity() != Validity.VALID) return Reason.TEMPERATURE_INVALID;
        if (m.getCo2Family().getValidity() != Validity.VALID) return Reason.CO2_INVALID;
        Validity time = m.getTimestamp().getValidity();
        if (time == Validity.NOT_CHECKED) return Reason.TIMESTAMP_UNVERIFIED;
        if (time != Validity.VALID) return Reason.TIMESTAMP_INVALID;
        return Reason.ELIGIBLE;
    }
}
