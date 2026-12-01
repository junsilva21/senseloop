package com.senseloop.core.ble.api;

/**
 * Backend API v1.2 §5 MeasurementField: name, value(number|null), unit(string|null), valid, errorCode(string|null).
 * 필드 이름이 JSON 키와 같아서 Gson·Moshi로 그대로 직렬화할 수 있다.
 */
public final class MeasurementFieldDto {
    public final String name;
    /** 정수 항목(co2·eco2·aqi·tvoc)은 Integer, 소수 항목(temp·humidity)은 Double. JSON에서 560이 560.0이 되지 않게 한다. */
    public final Number value;
    public final String unit;
    public final boolean valid;
    public final String errorCode;

    MeasurementFieldDto(String name, Number value, String unit, boolean valid, String errorCode) {
        this.name = name;
        this.value = value;
        this.unit = unit;
        this.valid = valid;
        this.errorCode = errorCode;
    }
}
