package com.senseloop.core.ble.api;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.ErrorCodes;
import com.senseloop.core.ble.Measurement;
import com.senseloop.core.ble.MeasurementField;
import com.senseloop.core.ble.RawPacket;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Core 내부 결과(BleObservation)를 Backend API v1.2 §5의 관측 A 필드로 바꾼다.
 * Core 내부 이름은 그대로 두고, 이름·단위·형식은 여기서만 바꾼다 (인수인계 10.3 방침).
 *
 * 이름·단위 대응 (temp/C, co2/ppm은 v1.2 예시. 나머지는 Core 결정이며 연동 때 Backend에 목록을 알린다)
 *   temperature °C → temp C      co2 ppm → co2 ppm      eco2 ppm → eco2 ppm
 *   humidity %     → humidity %  aqi     → aqi (단위 null) tvoc ppb → tvoc ppb
 *
 * 시각 처리
 *   - Core 내부의 timestamp 항목은 fields[]에 넣지 않는다. 대신 measuredAt과 timestampErrorCode로 옮긴다.
 *   - 부호 모호(최상위 비트 1)이면 measuredAt=null, timestampErrorCode=TIMESTAMP_SIGN_AMBIGUOUS (v1.2 §5).
 *   - 미래 시각·기준점 없음은 서버가 자기 검증 시각으로 판정한다. 그래서 measuredAt을 그대로 보내고
 *     timestampErrorCode=null로 둔다. Core의 미래 판정은 Research 큐 자격에만 쓴다 (인수인계 10.3).
 */
public final class ObservationDtoMapper {
    static final String NAME_TEMP = "temp";
    static final String UNIT_TEMP = "C";

    private ObservationDtoMapper() {}

    /**
     * @param observation 대상 관측(targetObserved=true)만 받는다. 대상이 아닌 광고는 관측 A로 보내지 않는다
     */
    public static ObservationBleDto toDto(BleObservation observation) {
        if (observation == null || !observation.isTargetObserved()) {
            throw new IllegalArgumentException("대상이 아닌 광고는 관측 A로 보내지 않는다");
        }
        RawPacket raw = observation.getRawPacket();
        Measurement m = observation.getMeasurement();

        String measuredAt = null;
        String timestampErrorCode = null;
        MeasurementDto measurementDto = null;
        if (observation.isPacketParsed() && m != null) {
            if (raw.isTimestampSignAmbiguous()) {
                timestampErrorCode = ErrorCodes.TIMESTAMP_SIGN_AMBIGUOUS;
            } else {
                measuredAt = ApiFormats.rfc3339UtcSeconds(m.getTimestampUnsigned());
            }
            measurementDto = toMeasurementDto(m);
        }

        AdvertisementInput in = observation.getInput();
        byte[] adBytes = in.getRawAdvertisementBytes();
        AdvertisementDto ad = new AdvertisementDto(
                in.getLocalName(),
                shortUuids(in.getServiceUuids()),
                in.getMac(),
                in.getRssiDbm(),
                adBytes == null ? null : AdvertisementDto.RAW_ENCODING_BASE64,
                adBytes == null ? null : ApiFormats.base64(adBytes),
                null);

        return new ObservationBleDto(
                true,
                observation.isPacketParsed(),
                measuredAt,
                measurementDto,
                ad,
                observation.getParseErrorCode(),
                adBytes == null ? ErrorCodes.RAW_AD_BYTES_UNAVAILABLE : null,
                observation.getParserVersion(),
                raw.getServiceDataLengthBytes(),
                raw.getExtraBytesPresent(),
                timestampErrorCode);
    }

    static MeasurementDto toMeasurementDto(Measurement m) {
        List<MeasurementFieldDto> fields = new ArrayList<MeasurementFieldDto>();
        for (MeasurementField f : m.getFields()) {
            if (MeasurementField.TIMESTAMP.equals(f.getName())) continue; // measuredAt으로 옮긴다
            fields.add(toFieldDto(f));
        }
        return new MeasurementDto(m.getMeasurementId(), m.getCo2Kind(), fields);
    }

    static MeasurementFieldDto toFieldDto(MeasurementField f) {
        String name = f.getName();
        String unit = f.getUnit();
        Number value;
        if (MeasurementField.TEMPERATURE.equals(name)) {
            name = NAME_TEMP;
            unit = UNIT_TEMP;
            value = Double.valueOf(f.getValue());
        } else if (MeasurementField.HUMIDITY.equals(name)) {
            value = Double.valueOf(f.getValue());
        } else {
            value = Integer.valueOf((int) f.getRawValue()); // co2·eco2·aqi·tvoc는 uint8·uint16 정수
        }
        // VALID만 true. NOT_CHECKED(검사 규칙 없음)도 false로 보내고 errorCode에 이유를 남긴다 (인수인계 10.4 #2).
        return new MeasurementFieldDto(name, value, unit, f.isValid(), f.getErrorCode());
    }

    static List<String> shortUuids(List<String> uuids128) {
        Set<String> out = new LinkedHashSet<String>();
        for (String u : uuids128) {
            if (u != null) out.add(ApiFormats.shortUuid(u));
        }
        return new ArrayList<String>(out);
    }
}
