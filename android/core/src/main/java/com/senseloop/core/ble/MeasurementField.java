package com.senseloop.core.ble;

/**
 * 측정 항목 하나 (Core 내부 표현).
 * 서버로 보낼 때의 이름·단위(예: temperature → temp, °C → C)는 api.ObservationDtoMapper가 바꾼다.
 * 원본 정수값(rawValue)을 함께 보존한다 (F3 FR-41~42).
 */
public final class MeasurementField {
    public static final String TEMPERATURE = "temperature";
    public static final String HUMIDITY = "humidity";
    public static final String AQI = "aqi";
    public static final String TVOC = "tvoc";
    public static final String CO2 = "co2";
    public static final String ECO2 = "eco2";
    public static final String TIMESTAMP = "timestamp";

    private final String name;
    private final long rawValue;
    private final double value;
    private final String unit;
    private final Validity validity;
    private final String errorCode;

    MeasurementField(String name, long rawValue, double value, String unit, Validity validity, String errorCode) {
        this.name = name;
        this.rawValue = rawValue;
        this.value = value;
        this.unit = unit;
        this.validity = validity;
        this.errorCode = errorCode;
    }

    public String getName() { return name; }

    /** 패킷에서 읽은 정수 그대로의 값 (온도·습도는 ×100 상태, timestamp는 unsigned 해석). */
    public long getRawValue() { return rawValue; }

    /** 단위로 변환한 값 (온도·습도는 /100). */
    public double getValue() { return value; }

    public String getUnit() { return unit; }

    public Validity getValidity() { return validity; }

    /** v1.2의 valid(boolean)에 넣을 값. NOT_CHECKED는 false로 보낸다. */
    public boolean isValid() { return validity == Validity.VALID; }

    /** 오류·미판정 사유. VALID이면 null. */
    public String getErrorCode() { return errorCode; }

    @Override
    public String toString() {
        return name + "=" + value + (unit == null ? "" : unit) + " [" + validity
                + (errorCode == null ? "" : ":" + errorCode) + "]";
    }
}
