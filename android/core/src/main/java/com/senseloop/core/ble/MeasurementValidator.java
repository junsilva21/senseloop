package com.senseloop.core.ble;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 구조 파싱 결과를 항목별로 검사한다 (F1 FR-08~09, F3 FR-42~46, 통합 FR-A04·FR-F09~F11).
 * 한 항목이 오류여도 다른 항목과 관측·파싱 사실은 지우지 않는다.
 */
public final class MeasurementValidator {
    /** 온도 유효 범위 −40.00~85.00℃(양끝 포함)를 ×100 정수로 비교한다. 부동소수 경계 오차를 피하기 위해서다. */
    static final int TEMP_MIN_X100 = -4000;
    static final int TEMP_MAX_X100 = 8500;
    /** 읽기 실패 예시 −50℃ (F1 FR-08). */
    static final int TEMP_READ_FAILURE_X100 = -5000;

    static final int CO2_MIN = 400;
    static final int CO2_MAX = 64_999;
    static final int CO2_SATURATED_FROM = 65_000;

    /** 미래 측정 허용 한계. 측정 시각 > 기준 시각 + 30초이면 무효 (팀 초기 정책, F3 FR-46). */
    static final long FUTURE_TOLERANCE_MS = 30_000L;

    private MeasurementValidator() {}

    /**
     * @param packet         구조 파싱 결과. isPacketParsed()가 false면 측정 기록을 만들지 않는다
     * @param target         세션 대상 (알려진 오류 적용 범위 판단용)
     * @param referenceNowMs 미래 시각 판정 기준(epoch ms). Core는 ServerTimeReference 추정값을 넣는다.
     *                       null이면 시각을 NOT_CHECKED로 두고 Research 업로드를 막는다
     */
    public static Measurement validate(RawPacket packet, SensorTarget target, Long referenceNowMs) {
        if (packet == null || !packet.isPacketParsed()) {
            throw new IllegalArgumentException("구조 파싱에 실패한 패킷은 측정 기록을 만들지 않는다");
        }
        if (packet.getPacketType() != target.getPacketType()) {
            throw new IllegalArgumentException("패킷 종류가 대상 등록 정보와 다르다");
        }
        boolean knownZero = target.hasKnownZeroTemperatureHumidityError();
        Map<String, MeasurementField> fields = new LinkedHashMap<String, MeasurementField>();

        fields.put(MeasurementField.TEMPERATURE, temperature(packet.getTemperatureX100(), knownZero));
        String co2Kind;
        if (packet.getPacketType() == PacketType.GENERAL) {
            co2Kind = Measurement.CO2_KIND_CO2;
            fields.put(MeasurementField.CO2, co2Family(MeasurementField.CO2, packet.getCo2Ppm()));
        } else {
            co2Kind = Measurement.CO2_KIND_ECO2;
            fields.put(MeasurementField.HUMIDITY, humidity(packet.getHumidityX100(), knownZero));
            fields.put(MeasurementField.AQI, notChecked(MeasurementField.AQI, packet.getAqi(), packet.getAqi(), null));
            fields.put(MeasurementField.TVOC, notChecked(MeasurementField.TVOC, packet.getTvocPpb(), packet.getTvocPpb(), "ppb"));
            fields.put(MeasurementField.ECO2, co2Family(MeasurementField.ECO2, packet.getCo2Ppm()));
        }
        fields.put(MeasurementField.TIMESTAMP,
                timestamp(packet.getTimestampUnsigned(), packet.isTimestampSignAmbiguous(), referenceNowMs));

        return new Measurement(target.getLabId(), packet.getPacketType(), co2Kind,
                packet.getTimestampUnsigned(), fields);
    }

    static MeasurementField temperature(int x100, boolean knownZeroSensor) {
        double celsius = x100 / 100.0;
        if (knownZeroSensor && x100 == 0) {
            return invalid(MeasurementField.TEMPERATURE, x100, celsius, "°C", ErrorCodes.KNOWN_ZERO_ERROR);
        }
        if (x100 == TEMP_READ_FAILURE_X100) {
            return invalid(MeasurementField.TEMPERATURE, x100, celsius, "°C", ErrorCodes.READ_FAILURE);
        }
        if (x100 < TEMP_MIN_X100 || x100 > TEMP_MAX_X100) {
            return invalid(MeasurementField.TEMPERATURE, x100, celsius, "°C", ErrorCodes.OUT_OF_RANGE);
        }
        return new MeasurementField(MeasurementField.TEMPERATURE, x100, celsius, "°C", Validity.VALID, null);
    }

    static MeasurementField humidity(int x100, boolean knownZeroSensor) {
        double percent = x100 / 100.0;
        if (knownZeroSensor && x100 == 0) {
            return invalid(MeasurementField.HUMIDITY, x100, percent, "%", ErrorCodes.KNOWN_ZERO_ERROR);
        }
        // 습도의 정상 범위는 자료에 없으므로 검사하지 않는다.
        return notChecked(MeasurementField.HUMIDITY, x100, percent, "%");
    }

    static MeasurementField co2Family(String name, int ppm) {
        if (ppm == 0) return invalid(name, ppm, ppm, "ppm", ErrorCodes.READ_FAILURE);
        if (ppm >= CO2_SATURATED_FROM) return invalid(name, ppm, ppm, "ppm", ErrorCodes.SATURATED);
        if (ppm < CO2_MIN || ppm > CO2_MAX) return invalid(name, ppm, ppm, "ppm", ErrorCodes.OUT_OF_RANGE);
        return new MeasurementField(name, ppm, ppm, "ppm", Validity.VALID, null);
    }

    static MeasurementField timestamp(long unsignedSeconds, boolean signAmbiguous, Long referenceNowMs) {
        String name = MeasurementField.TIMESTAMP;
        if (signAmbiguous) {
            return invalid(name, unsignedSeconds, unsignedSeconds, "s", ErrorCodes.TIMESTAMP_SIGN_AMBIGUOUS);
        }
        if (referenceNowMs == null) {
            return new MeasurementField(name, unsignedSeconds, unsignedSeconds, "s",
                    Validity.NOT_CHECKED, ErrorCodes.NO_TRUSTED_SERVER_TIME);
        }
        // 정확히 +30.000초는 허용, +30.001초부터 무효 (F3 TC-48).
        if (unsignedSeconds * 1000L > referenceNowMs + FUTURE_TOLERANCE_MS) {
            return invalid(name, unsignedSeconds, unsignedSeconds, "s", ErrorCodes.TIMESTAMP_FUTURE);
        }
        return new MeasurementField(name, unsignedSeconds, unsignedSeconds, "s", Validity.VALID, null);
    }

    private static MeasurementField invalid(String name, long raw, double value, String unit, String code) {
        return new MeasurementField(name, raw, value, unit, Validity.INVALID, code);
    }

    private static MeasurementField notChecked(String name, long raw, double value, String unit) {
        return new MeasurementField(name, raw, value, unit, Validity.NOT_CHECKED, ErrorCodes.NO_VALIDATION_RULE);
    }
}
