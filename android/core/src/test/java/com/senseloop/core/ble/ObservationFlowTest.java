package com.senseloop.core.ble;

import org.junit.Test;

import static com.senseloop.core.ble.Packets.*;
import static org.junit.Assert.*;

/** 3단계 흐름(F3 FR-34·40), 서버 시각 기준점, 중복·충돌, Research 자격, 마지막 유효 온도. */
public class ObservationFlowTest {

    // ---- 3단계: 관측 → 파싱 → 항목 ----

    @Test
    public void tc38_lengthError_keepsTargetObserved_withoutParse() {
        BleObservation obs = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, withLength(general(600, 2000, TS), 9), "M"), refAt(TS));
        assertTrue(obs.isTargetObserved());
        assertFalse(obs.isPacketParsed());
        assertEquals(ErrorCodes.INVALID_LENGTH, obs.getParseErrorCode());
        assertNull(obs.getMeasurement());
        assertEquals(9, obs.getRawPacket().getActualLength());
        assertEquals(PacketParser.PARSER_VERSION, obs.getParserVersion());
    }

    @Test
    public void tc46_parsedWithTemperatureError_observedAndParsedBothTrue() {
        SensorTarget opensrc3 = SensorTarget.opensrc(3);
        BleObservation obs = AdvertisementProcessor.process(opensrc3,
                ad("opensrc3", UUID_181A, opensrc(0, 0, 2, 200, 693, TS), "M"), refAt(TS));
        assertTrue(obs.isTargetObserved());
        assertTrue(obs.isPacketParsed());
        assertEquals(Validity.INVALID, obs.getMeasurement().getTemperature().getValidity());
    }

    @Test
    public void uuidWithoutServiceData_isObservedButNotParsed() {
        BleObservation obs = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, null, "M"), refAt(TS));
        assertTrue(obs.isTargetObserved());
        assertFalse(obs.isPacketParsed());
        assertEquals(ErrorCodes.NO_SERVICE_DATA, obs.getParseErrorCode());
    }

    // ---- 서버 시각 기준점 (TC-48, 통합 FR-F18) ----

    @Test
    public void tc48_serverTimeReference_addsMonotonicElapsed() {
        ServerTimeReference ref = new ServerTimeReference(1_000_000L, 5_000_000_000L, "boot-7");
        assertEquals(Long.valueOf(1_002_500L), ref.estimateServerNowMs(7_500_000_000L, "boot-7"));
    }

    @Test
    public void tc48_serverTimeReference_rebootOrBackwardsClock_isUntrusted() {
        ServerTimeReference ref = new ServerTimeReference(1_000_000L, 5_000_000_000L, "boot-7");
        assertNull(ref.estimateServerNowMs(7_500_000_000L, "boot-8"));
        assertNull(ref.estimateServerNowMs(4_000_000_000L, "boot-7"));
    }

    @Test
    public void tc48_withoutReference_researchIsHeld_notRejected() {
        Measurement m = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "M"), null).getMeasurement();
        assertEquals(ResearchEligibility.Reason.TIMESTAMP_UNVERIFIED,
                ResearchEligibility.evaluate(m, MeasurementDeduplicator.Status.NEW));
    }

    // ---- 중복·충돌 (TC-51~53) ----

    @Test
    public void tc51_sameMeasurementRepeated3Times_isOneIndependentMeasurement() {
        MeasurementDeduplicator dedup = new MeasurementDeduplicator();
        MeasurementDeduplicator.Status[] got = new MeasurementDeduplicator.Status[3];
        for (int i = 0; i < 3; i++) {
            // RSSI·수신 시각만 다른 같은 측정의 반복 광고
            AdvertisementInput in = new AdvertisementInput("sensor 01", UUID_181A, general(600, 2000, TS),
                    "M", -60 - i, 1_000_000_000L * (i + 1), TS * 1000L + i);
            got[i] = dedup.register(AdvertisementProcessor.process(SENSOR01, in, refAt(TS)).getMeasurement());
        }
        assertEquals(MeasurementDeduplicator.Status.NEW, got[0]);
        assertEquals(MeasurementDeduplicator.Status.DUPLICATE, got[1]);
        assertEquals(MeasurementDeduplicator.Status.DUPLICATE, got[2]);
        assertEquals(1, dedup.independentMeasurementCount());
    }

    @Test
    public void tc52_sameValueAtDifferentTimes_isThreeIndependentMeasurements() {
        MeasurementDeduplicator dedup = new MeasurementDeduplicator();
        for (int i = 0; i < 3; i++) {
            Measurement m = AdvertisementProcessor.process(SENSOR01,
                    ad("sensor 01", UUID_181A, general(600, 2000, TS + i * 10), "M"), refAt(TS + 30)).getMeasurement();
            assertEquals(MeasurementDeduplicator.Status.NEW, dedup.register(m));
        }
        assertEquals(3, dedup.independentMeasurementCount());
    }

    @Test
    public void tc53_sameTimestampDifferentValues_isConflict_andHeldFromResearch() {
        MeasurementDeduplicator dedup = new MeasurementDeduplicator();
        Measurement first = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "M"), refAt(TS)).getMeasurement();
        Measurement other = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(650, 2000, TS), "M2"), refAt(TS)).getMeasurement();
        assertEquals(MeasurementDeduplicator.Status.NEW, dedup.register(first));
        MeasurementDeduplicator.Status s = dedup.register(other);
        assertEquals(MeasurementDeduplicator.Status.CONFLICT, s);
        assertEquals(1, dedup.independentMeasurementCount()); // 두 건으로 세지 않는다
        assertEquals(ResearchEligibility.Reason.CONFLICTING_MEASUREMENT, ResearchEligibility.evaluate(other, s));
    }

    // ---- Research 자격 (TC-46·47·75·111·112) ----

    @Test
    public void tc47_onlyFullValidRecordIsResearchEligible() {
        Measurement full = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "M"), refAt(TS)).getMeasurement();
        Measurement badCo2 = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(0, 2000, TS + 10), "M"), refAt(TS + 10)).getMeasurement();
        Measurement badTemp = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 9000, TS + 20), "M"), refAt(TS + 20)).getMeasurement();
        assertEquals(ResearchEligibility.Reason.ELIGIBLE, ResearchEligibility.evaluate(full, MeasurementDeduplicator.Status.NEW));
        assertEquals(ResearchEligibility.Reason.CO2_INVALID, ResearchEligibility.evaluate(badCo2, MeasurementDeduplicator.Status.NEW));
        assertEquals(ResearchEligibility.Reason.TEMPERATURE_INVALID, ResearchEligibility.evaluate(badTemp, MeasurementDeduplicator.Status.NEW));
    }

    @Test
    public void tc111_112_opensrc3ZeroRecordExcluded_laterFullRecordEligible() {
        SensorTarget opensrc3 = SensorTarget.opensrc(3);
        MeasurementDeduplicator dedup = new MeasurementDeduplicator();
        Measurement a = AdvertisementProcessor.process(opensrc3,
                ad("opensrc3", UUID_181A, opensrc(0, 0, 2, 200, 693, TS), "M"), refAt(TS)).getMeasurement();
        Measurement b = AdvertisementProcessor.process(opensrc3,
                ad("opensrc3", UUID_181A, opensrc(2150, 4500, 2, 200, 700, TS + 10), "M"), refAt(TS + 10)).getMeasurement();
        assertEquals(ResearchEligibility.Reason.TEMPERATURE_INVALID, ResearchEligibility.evaluate(a, dedup.register(a)));
        // 센서를 영구 차단하지 않는다. 나중의 별도 전체 유효 기록은 자체 자격으로 판정한다.
        assertEquals(ResearchEligibility.Reason.ELIGIBLE, ResearchEligibility.evaluate(b, dedup.register(b)));
        // 정상 eCO₂·시각은 SenseLoop 관측 기록에 남는다.
        assertEquals(Validity.VALID, a.getCo2Family().getValidity());
    }

    @Test
    public void tc42_ambiguousTimestamp_isNotResearchEligible() {
        Measurement m = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, 0x9000_0000L), "M"), refAt(TS)).getMeasurement();
        assertEquals(ResearchEligibility.Reason.TIMESTAMP_INVALID, ResearchEligibility.evaluate(m, MeasurementDeduplicator.Status.NEW));
    }

    // ---- 마지막 유효 온도 (TC-49) ----

    @Test
    public void tc49_laterErrorsDoNotEraseLastValidTemperature() {
        LastValidTemperatureTracker tracker = new LastValidTemperatureTracker();
        Measurement valid20 = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "M"), refAt(TS)).getMeasurement();
        Measurement tempError = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 9000, TS + 10), "M"), refAt(TS + 10)).getMeasurement();
        tracker.offer(valid20, true);
        tracker.offer(tempError, true);
        tracker.offer(null, true); // 파싱 실패로 측정이 없는 경우
        assertEquals(20.0, tracker.getCelsius(), 0.0);
        assertEquals(valid20.getMeasurementId(), tracker.getMeasurementId());
    }

    @Test
    public void tc49_pendingOnlyTemperature_isNotUsed() {
        LastValidTemperatureTracker tracker = new LastValidTemperatureTracker();
        Measurement m = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "M"), refAt(TS)).getMeasurement();
        tracker.offer(m, false); // GPS_PENDING(pre_active) 관측
        assertNull(tracker.getCelsius());
    }

    @Test
    public void tc49_allInvalid_meansNoTemperature() {
        LastValidTemperatureTracker tracker = new LastValidTemperatureTracker();
        Measurement m = AdvertisementProcessor.process(SensorTarget.opensrc(4),
                ad("opensrc4", UUID_181A, opensrc(0, 0, 2, 200, 693, TS), "M"), refAt(TS)).getMeasurement();
        tracker.offer(m, true);
        assertNull(tracker.getCelsius()); // 기능2가 EARTH를 적용하며 GHOST 자격과는 무관
    }
}
