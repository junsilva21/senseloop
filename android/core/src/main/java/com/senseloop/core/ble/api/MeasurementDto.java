package com.senseloop.core.ble.api;

import java.util.Collections;
import java.util.List;

/** Backend API v1.2 §5 Observation.measurement: measurementId, co2Kind(CO2/ECO2/UNKNOWN|null), fields. */
public final class MeasurementDto {
    public final String measurementId;
    public final String co2Kind;
    public final List<MeasurementFieldDto> fields;

    MeasurementDto(String measurementId, String co2Kind, List<MeasurementFieldDto> fields) {
        this.measurementId = measurementId;
        this.co2Kind = co2Kind;
        this.fields = Collections.unmodifiableList(fields);
    }
}
