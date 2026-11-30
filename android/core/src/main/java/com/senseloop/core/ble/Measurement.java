package com.senseloop.core.ble;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 구조 파싱에 성공한 광고 한 건에서 만든 측정 기록과 항목별 검사 결과.
 * 한 기록의 모든 항목은 같은 측정 시각과 measurementId에 속한다 (Backend API v1.2 §5).
 */
public final class Measurement {
    public static final String CO2_KIND_CO2 = "CO2";
    public static final String CO2_KIND_ECO2 = "ECO2";

    private final String labId;
    private final PacketType packetType;
    private final String co2Kind;
    private final long timestampUnsigned;
    private final Map<String, MeasurementField> fields;

    Measurement(String labId, PacketType packetType, String co2Kind, long timestampUnsigned,
                Map<String, MeasurementField> fields) {
        this.labId = labId;
        this.packetType = packetType;
        this.co2Kind = co2Kind;
        this.timestampUnsigned = timestampUnsigned;
        this.fields = Collections.unmodifiableMap(new LinkedHashMap<String, MeasurementField>(fields));
    }

    /**
     * 독립 측정 식별자. 같은 센서·같은 원 timestamp는 같은 측정으로 본다 (F3 FR-49).
     * 값이 다른 경우는 MeasurementDeduplicator가 충돌로 따로 가른다.
     */
    public String getMeasurementId() { return labId + "@" + timestampUnsigned; }

    public String getLabId() { return labId; }
    public PacketType getPacketType() { return packetType; }

    /** GENERAL은 CO2, OPENSRC는 ECO2. eCO₂를 실제 CO₂로 표시하지 않기 위한 구분이다 (F3 FR-39). */
    public String getCo2Kind() { return co2Kind; }

    public long getTimestampUnsigned() { return timestampUnsigned; }

    public MeasurementField getField(String name) { return fields.get(name); }

    public List<MeasurementField> getFields() { return new ArrayList<MeasurementField>(fields.values()); }

    public MeasurementField getTemperature() { return fields.get(MeasurementField.TEMPERATURE); }

    /** CO₂ 계열 항목. GENERAL은 co2, OPENSRC는 eco2. */
    public MeasurementField getCo2Family() {
        return fields.get(CO2_KIND_CO2.equals(co2Kind) ? MeasurementField.CO2 : MeasurementField.ECO2);
    }

    public MeasurementField getTimestamp() { return fields.get(MeasurementField.TIMESTAMP); }

    /**
     * 이 한 기록에서 온도, CO₂ 또는 eCO₂, 측정 시각이 모두 VALID인가.
     * 수집 성공 +50 근거(F3 FR-48)와 Research 업로드 대상(F3 FR-75)의 공통 조건이다.
     * 다른 기록의 항목을 골라 합치지 않도록 반드시 한 기록 안에서만 본다.
     */
    public boolean hasAllRequiredFieldsValid() {
        return getTemperature().getValidity() == Validity.VALID
                && getCo2Family().getValidity() == Validity.VALID
                && getTimestamp().getValidity() == Validity.VALID;
    }

    /** 중복·충돌 판정에 쓰는 값 서명. RSSI·수신 시각은 넣지 않는다. */
    String valueSignature() {
        StringBuilder sb = new StringBuilder();
        for (MeasurementField f : fields.values()) {
            sb.append(f.getName()).append('=').append(f.getRawValue()).append(';');
        }
        return sb.toString();
    }

    @Override
    public String toString() {
        return "Measurement{" + getMeasurementId() + ", " + co2Kind + ", " + fields.values() + "}";
    }
}
