package com.senseloop.core.ble;

import org.junit.Test;

import static com.senseloop.core.ble.Packets.*;
import static org.junit.Assert.*;

/** F3 TC-44~48: 항목별 유효성, 알려진 오류, 시각 판정. */
public class MeasurementValidatorTest {

    private static Measurement general(int co2, int tempX100, long ts, Long ref) {
        RawPacket raw = PacketParser.parse(PacketType.GENERAL, Packets.general(co2, tempX100, ts));
        return MeasurementValidator.validate(raw, SENSOR01, ref);
    }

    private static Measurement opensrc(int n, int tempX100, int humX100, int eco2, long ts, Long ref) {
        RawPacket raw = PacketParser.parse(PacketType.OPENSRC, Packets.opensrc(tempX100, humX100, 2, 200, eco2, ts));
        return MeasurementValidator.validate(raw, SensorTarget.opensrc(n), ref);
    }

    // ---- TC-44 온도 범위 ----

    @Test
    public void tc44_temperatureBoundaries_inclusive() {
        assertEquals(Validity.VALID, general(600, -4000, TS, refAt(TS)).getTemperature().getValidity());
        assertEquals(Validity.VALID, general(600, 8500, TS, refAt(TS)).getTemperature().getValidity());

        MeasurementField below = general(600, -4001, TS, refAt(TS)).getTemperature();
        assertEquals(Validity.INVALID, below.getValidity());
        assertEquals(ErrorCodes.OUT_OF_RANGE, below.getErrorCode());

        MeasurementField above = general(600, 8501, TS, refAt(TS)).getTemperature();
        assertEquals(Validity.INVALID, above.getValidity());
        assertEquals(ErrorCodes.OUT_OF_RANGE, above.getErrorCode());
    }

    @Test
    public void tc44_generalSensorRealZeroCelsius_isValid() {
        assertEquals(Validity.VALID, general(600, 0, TS, refAt(TS)).getTemperature().getValidity());
    }

    @Test
    public void tc44_minus50_isReadFailure_andRawIsKept() {
        MeasurementField t = general(600, -5000, TS, refAt(TS)).getTemperature();
        assertEquals(ErrorCodes.READ_FAILURE, t.getErrorCode());
        assertEquals(-5000, t.getRawValue());
        assertEquals(-50.0, t.getValue(), 0.0);
    }

    @Test
    public void tc44_oneFieldErrorDoesNotRemoveOtherFields() {
        Measurement m = general(600, 9000, TS, refAt(TS));
        assertEquals(Validity.INVALID, m.getTemperature().getValidity());
        assertEquals(Validity.VALID, m.getCo2Family().getValidity());
        assertEquals(Validity.VALID, m.getTimestamp().getValidity());
    }

    // ---- TC-45 CO₂·eCO₂ 범위 ----

    @Test
    public void tc45_co2Boundaries_general() {
        assertCo2(general(399, 2000, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.OUT_OF_RANGE);
        assertCo2(general(400, 2000, TS, refAt(TS)).getCo2Family(), Validity.VALID, null);
        assertCo2(general(64_999, 2000, TS, refAt(TS)).getCo2Family(), Validity.VALID, null);
        assertCo2(general(65_000, 2000, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.SATURATED);
        assertCo2(general(65_535, 2000, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.SATURATED);
        assertCo2(general(0, 2000, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.READ_FAILURE);
    }

    @Test
    public void tc45_eco2Boundaries_opensrc_andKindIsEco2() {
        Measurement m = opensrc(1, 2000, 4500, 400, TS, refAt(TS));
        assertEquals(Measurement.CO2_KIND_ECO2, m.getCo2Kind());
        assertEquals(MeasurementField.ECO2, m.getCo2Family().getName());
        assertNull(m.getField(MeasurementField.CO2)); // eCO₂를 co2 항목으로 넣지 않는다
        assertCo2(m.getCo2Family(), Validity.VALID, null);
        assertCo2(opensrc(1, 2000, 4500, 399, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.OUT_OF_RANGE);
        assertCo2(opensrc(1, 2000, 4500, 64_999, TS, refAt(TS)).getCo2Family(), Validity.VALID, null);
        assertCo2(opensrc(1, 2000, 4500, 65_000, TS, refAt(TS)).getCo2Family(), Validity.INVALID, ErrorCodes.SATURATED);
    }

    private static void assertCo2(MeasurementField f, Validity v, String code) {
        assertEquals(v, f.getValidity());
        assertEquals(code, f.getErrorCode());
    }

    // ---- TC-46 opensrc3·4 알려진 0 오류 ----

    @Test
    public void tc46_opensrc3And4_zeroTempHumidity_areKnownErrors_eco2AndTimeStayValid() {
        for (int n : new int[]{3, 4}) {
            Measurement m = opensrc(n, 0, 0, 693, TS, refAt(TS));
            assertEquals(ErrorCodes.KNOWN_ZERO_ERROR, m.getTemperature().getErrorCode());
            assertEquals(ErrorCodes.KNOWN_ZERO_ERROR, m.getField(MeasurementField.HUMIDITY).getErrorCode());
            assertEquals(Validity.VALID, m.getCo2Family().getValidity());
            assertEquals(Validity.VALID, m.getTimestamp().getValidity());
            assertFalse(m.hasAllRequiredFieldsValid());
        }
    }

    @Test
    public void tc46_otherOpensrcZeroCelsius_isNotKnownError() {
        Measurement m = opensrc(1, 0, 0, 693, TS, refAt(TS));
        assertEquals(Validity.VALID, m.getTemperature().getValidity());
        // 습도 범위는 자료에 없어 검사하지 않는다.
        assertEquals(Validity.NOT_CHECKED, m.getField(MeasurementField.HUMIDITY).getValidity());
    }

    @Test
    public void tc46_opensrc3_nonZeroTemperature_isValid() {
        assertEquals(Validity.VALID, opensrc(3, 2150, 4500, 693, TS, refAt(TS)).getTemperature().getValidity());
    }

    // ---- TC-47 같은 한 기록의 필수 항목 ----

    @Test
    public void tc47_partialRecords_areNotCompleteEvidence_onlyFullRecordIs() {
        Measurement tempOnly = general(0, 2000, TS, refAt(TS));          // CO₂ 읽기 실패
        Measurement co2Only = general(600, 9000, TS + 10, refAt(TS + 10)); // 온도 범위 밖
        Measurement full = general(600, 2000, TS + 20, refAt(TS + 20));
        assertFalse(tempOnly.hasAllRequiredFieldsValid());
        assertFalse(co2Only.hasAllRequiredFieldsValid());
        assertTrue(full.hasAllRequiredFieldsValid());
    }

    // ---- TC-42·48 시각 ----

    @Test
    public void tc42_ambiguousSign_makesTimestampInvalid_otherFieldsKept() {
        Measurement m = general(600, 2000, 0x8000_0000L, refAt(TS));
        assertEquals(ErrorCodes.TIMESTAMP_SIGN_AMBIGUOUS, m.getTimestamp().getErrorCode());
        assertEquals(Validity.VALID, m.getTemperature().getValidity());
        assertEquals(0x8000_0000L, m.getTimestamp().getRawValue());
    }

    @Test
    public void tc48_futureBoundary_29999And30000Pass_30001Fails() {
        long tsMs = TS * 1000L;
        assertEquals(Validity.VALID, general(600, 2000, TS, tsMs - 29_999L).getTimestamp().getValidity());
        assertEquals(Validity.VALID, general(600, 2000, TS, tsMs - 30_000L).getTimestamp().getValidity());
        MeasurementField future = general(600, 2000, TS, tsMs - 30_001L).getTimestamp();
        assertEquals(Validity.INVALID, future.getValidity());
        assertEquals(ErrorCodes.TIMESTAMP_FUTURE, future.getErrorCode());
        assertEquals(TS, future.getRawValue()); // 원시각을 보정하지 않는다
    }

    @Test
    public void tc48_oldTimestamp_isNotInvalidHere() {
        // 1시간 이상 지난 측정의 노후 판정(BLE_DATA_STALE)은 기능1 분석 몫이다. Core는 무효로 바꾸지 않는다.
        assertEquals(Validity.VALID, general(600, 2000, TS - 7200, refAt(TS)).getTimestamp().getValidity());
    }

    @Test
    public void tc48_noTrustedReference_leavesTimestampNotChecked() {
        MeasurementField t = general(600, 2000, TS, null).getTimestamp();
        assertEquals(Validity.NOT_CHECKED, t.getValidity());
        assertEquals(ErrorCodes.NO_TRUSTED_SERVER_TIME, t.getErrorCode());
        assertFalse(t.isValid());
    }

    @Test(expected = IllegalArgumentException.class)
    public void failedParse_cannotBecomeMeasurement() {
        RawPacket raw = PacketParser.parse(PacketType.GENERAL, withLength(Packets.general(600, 2000, TS), 7));
        MeasurementValidator.validate(raw, SENSOR01, refAt(TS));
    }
}
