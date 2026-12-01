package com.senseloop.core.ble;

/**
 * 세션의 마지막 유효 온도와 그 근거 측정을 보존한다 (F3 FR-47, 통합 FR-F11).
 * ACTIVE 일반 유효 구간(active_qualified)의 측정만 받는다.
 * 따라서 GPS_PENDING에서만 받은 온도는 속성 입력에 들어가지 않는다.
 * 나중의 오류 패킷은 앞서 확보한 유효 온도를 지우지 않는다.
 */
public final class LastValidTemperatureTracker {
    private Double celsius;
    private String measurementId;

    /**
     * @param activeQualified 이 측정이 ACTIVE 일반 유효 구간에서 관측됐는가 (세션 계층이 판정)
     */
    public void offer(Measurement measurement, boolean activeQualified) {
        if (!activeQualified || measurement == null) return;
        MeasurementField t = measurement.getTemperature();
        if (t.getValidity() != Validity.VALID) return;
        celsius = t.getValue();
        measurementId = measurement.getMeasurementId();
    }

    /** 적격 온도가 없으면 null. 이때 기능2는 EARTH를 적용하며 GHOST 자격과는 무관하다. */
    public Double getCelsius() { return celsius; }

    public String getMeasurementId() { return measurementId; }
}
