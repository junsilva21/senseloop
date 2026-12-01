package com.senseloop.core.session;

import org.junit.Test;

import java.util.List;

import static com.senseloop.core.session.Timelines.*;
import static org.junit.Assert.*;

/** F3 TC-18·22~32·108, API v1.3 §6 엄격 미관측 누적 중단: 구간 나누기와 두 누적시간. */
public class PhaseTimelineTest {

    // ---- 구간과 두 누적 ----

    @Test
    public void tc22_qualityPause10s_elapsedKeepsRunning() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        poorFix(t, 10_000);   // 10초 품질 저하
        strictFix(t, 20_000); // 회복
        ScanTotals s = t.totalsAt(40_000);
        assertEquals(40_000, s.getElapsedMs());
        assertEquals(30_000, s.getTotalValidScanMs()); // 정지 10초는 보간하지 않는다
        assertNull(t.getStopReason());                  // 품질 저하는 실패가 아니다
    }

    @Test
    public void tc23_staleGapIsNotFilledLater() {
        PhaseTimeline t = active();
        strictFix(t, 0);       // 30초까지 신선
        strictFix(t, 40_000);  // 다음 표본이 40초에 도착
        assertEquals(40_000, t.totalsAt(50_000).getTotalValidScanMs()); // 0~30, 40~50
    }

    @Test
    public void tc25_strictReentry_continuesSameTotals() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        strictFix(t, 10_000);
        generalOnlyFix(t, 20_000);
        generalOnlyFix(t, 30_000);
        generalOnlyFix(t, 40_000);
        ScanTotals first = t.totalsAt(50_000);
        assertEquals(50_000, first.getTotalValidScanMs());
        assertEquals(20_000, first.getQualifiedNegativeScanMs());

        for (long at = 50_000; at < 105_000; at += 10_000) strictFix(t, at); // 엄격 위치로 이동 후 55초
        ScanTotals s = t.totalsAt(105_000);
        assertEquals(105_000, s.getTotalValidScanMs());
        assertEquals(75_000, s.getQualifiedNegativeScanMs());
        assertTrue(t.totalsAt(100_000).meetsMinNegativeScan()); // 엄격 70초 = 20 + (100 − 50)
        assertFalse(t.totalsAt(99_999).meetsMinNegativeScan());
    }

    @Test
    public void tc26_minScan30sBoundary() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        assertFalse(t.totalsAt(29_999).meetsMinScan());
        assertTrue(t.totalsAt(30_000).meetsMinScan());
    }

    @Test
    public void tc27_minNegative70sBoundary() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 80_000; at += 20_000) strictFix(t, at);
        assertEquals(69_999, t.totalsAt(69_999).getQualifiedNegativeScanMs());
        assertFalse(t.totalsAt(69_999).meetsMinNegativeScan());
        assertTrue(t.totalsAt(70_000).meetsMinNegativeScan());
    }

    @Test
    public void tc28_specExample_total50_negative30_andIntervals() {
        // F3 표3F: 일반 [0,20)·[30,60), 엄격 [5,15)·[35,55)
        PhaseTimeline t = active();
        generalOnlyFix(t, 0);
        strictFix(t, 5_000);
        generalOnlyFix(t, 15_000);
        poorFix(t, 20_000);
        generalOnlyFix(t, 30_000);
        strictFix(t, 35_000);
        generalOnlyFix(t, 55_000);
        ScanTotals s = t.totalsAt(60_000);
        assertEquals(60_000, s.getElapsedMs());
        assertEquals(50_000, s.getTotalValidScanMs());
        assertEquals(30_000, s.getQualifiedNegativeScanMs());

        List<GpsInterval> iv = t.gpsIntervalsUntil(60_000);
        assertEquals("[[0,5000)f0, [5000,15000)f1, [15000,20000)f2, [30000,35000)f4, "
                + "[35000,55000)f5, [55000,60000)f6]", iv.toString());
        long sum = 0;
        for (GpsInterval i : iv) sum += i.lengthMs();
        assertEquals(s.getTotalValidScanMs(), sum); // 구간 합 = 보고 누적(NFR-03)
    }

    @Test
    public void tc28_observationAt60s_negativeStaysAsRecord() {
        PhaseTimeline t = active();
        generalOnlyFix(t, 0);
        strictFix(t, 5_000);
        generalOnlyFix(t, 15_000);
        poorFix(t, 20_000);
        generalOnlyFix(t, 30_000);
        strictFix(t, 35_000);
        generalOnlyFix(t, 55_000);
        t.recordTargetObservation(ns(60_000), BOOT);
        strictFix(t, 60_000);
        ScanTotals s = t.totalsAt(80_000);
        assertEquals(70_000, s.getTotalValidScanMs());     // total은 계속 쌓인다
        assertEquals(30_000, s.getQualifiedNegativeScanMs()); // 관측 뒤 증가분 없음
    }

    @Test
    public void negativeInvariant_neverExceedsTotal() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        generalOnlyFix(t, 7_000);
        poorFix(t, 13_000);
        strictFix(t, 21_000);
        for (long q = 0; q <= 60_000; q += 500) {
            ScanTotals s = t.totalsAt(q);
            assertTrue(s.getQualifiedNegativeScanMs() >= 0);
            assertTrue(s.getQualifiedNegativeScanMs() <= s.getTotalValidScanMs());
            assertTrue(s.getTotalValidScanMs() <= s.getElapsedMs());
        }
    }

    // ---- API v1.3 §6: 최초 대상 관측에서 negative 영구 중단 ----

    @Test
    public void v13_activeObservation_stopsNegativeAtObservation() {
        PhaseTimeline t = active();
        for (long at = 0; at < 100_000; at += 20_000) strictFix(t, at);
        t.recordTargetObservation(ns(40_000), BOOT);
        ScanTotals s = t.totalsAt(100_000);
        assertEquals(100_000, s.getTotalValidScanMs());
        assertEquals(40_000, s.getQualifiedNegativeScanMs());
        assertTrue(t.isSessionTargetObserved());
    }

    @Test
    public void v13_lateReportedObservation_cutsNegativeAtItsOwnTime() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 60_000; at += 20_000) strictFix(t, at);
        assertEquals(60_000, t.totalsAt(60_000).getQualifiedNegativeScanMs());
        // 스캔 시각이 40초인 관측을 60초에 처리했다. 40~60초 negative는 인정하지 않는다.
        t.recordTargetObservation(ns(40_000), BOOT);
        assertEquals(40_000, t.totalsAt(60_000).getQualifiedNegativeScanMs());
        assertEquals(Long.valueOf(40_000), t.getFirstTargetObservationOffsetMs());
    }

    @Test
    public void v13_observationReportedOutOfOrder_earliestTimeWins() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 80_000; at += 20_000) strictFix(t, at);
        t.recordTargetObservation(ns(60_000), BOOT);
        t.recordTargetObservation(ns(40_000), BOOT); // 더 이른 관측이 나중에 처리됨
        assertEquals(40_000, t.totalsAt(80_000).getQualifiedNegativeScanMs());
        t.recordTargetObservation(ns(70_000), BOOT); // 더 늦은 관측은 기준을 바꾸지 않는다
        assertEquals(40_000, t.totalsAt(80_000).getQualifiedNegativeScanMs());
    }

    @Test
    public void afterStop_restoredDeviceDoesNotResume() {
        PhaseTimeline t = active();
        strictFix(t, 0); // 30초까지 신선
        t.applyDeviceState(state(true, true, true, false, true, true), ns(20_000), BOOT); // 권한 철회
        t.applyDeviceState(DeviceState.allOk(), ns(22_000), BOOT);                     // 다시 허용
        assertEquals(StopReason.PERMISSION_REVOKED, t.getStopReason());
        assertEquals(20_000, t.totalsAt(30_000).getTotalValidScanMs());   // 정지 뒤 누적 없음
        assertFalse(t.contextAt(25_000).isActiveQualifiedCandidate());    // 정지 뒤 관측은 적격 후보 아님
        assertEquals(PhaseTimeline.FixResult.IGNORED_AFTER_STOP, fix(t, 25_000, 10, 10));
    }

    @Test
    public void tc108_pendingObservation_negativeZero_totalStillCounts() {
        PhaseTimeline t = activeAfterPendingObservation();
        for (long at = 0; at < 80_000; at += 20_000) strictFix(t, at);
        ScanTotals s = t.totalsAt(80_000);
        assertEquals(80_000, s.getTotalValidScanMs());
        assertEquals(0, s.getQualifiedNegativeScanMs());
        assertFalse(s.meetsMinNegativeScan());
        assertTrue(t.isSessionTargetObserved());
    }

    // ---- 300초 기한 ----

    @Test
    public void tc31_activeLimitInclusiveAt300000() {
        PhaseTimeline t = active();
        assertTrue(t.isWithinActiveLimit(299_999));
        assertTrue(t.isWithinActiveLimit(300_000));
        assertFalse(t.isWithinActiveLimit(300_001));
    }

    @Test
    public void tc32_nothingAccumulatesAfter300s() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 320_000; at += 20_000) strictFix(t, at);
        ScanTotals at300 = t.totalsAt(300_000);
        ScanTotals at310 = t.totalsAt(310_000);
        assertEquals(300_000, at300.getTotalValidScanMs());
        assertEquals(300_000, at310.getTotalValidScanMs());
        assertEquals(300_000, at310.getElapsedMs());
    }

    @Test
    public void tc32_qualityPauseNear290s_clockStillRunsTo300() {
        PhaseTimeline t = active();
        for (long at = 0; at < 290_000; at += 20_000) strictFix(t, at);
        poorFix(t, 290_000);
        ScanTotals s = t.totalsAt(310_000);
        assertEquals(300_000, s.getElapsedMs());
        assertEquals(290_000, s.getTotalValidScanMs());
    }

    // ---- 정지(이탈·기기) ----

    @Test
    public void tc24_actualExitStopsAccumulation_poorAccuracyDoesNot() {
        PhaseTimeline a = active();
        strictFix(a, 0);
        fix(a, 30_000, 50.001, 20);
        assertEquals(StopReason.OUT_OF_RANGE, a.getStopReason());
        assertEquals(Long.valueOf(30_000), a.getStopOffsetMs());
        assertEquals(30_000, a.totalsAt(60_000).getTotalValidScanMs());
        assertEquals(PhaseTimeline.FixResult.IGNORED_AFTER_STOP, fix(a, 40_000, 10, 10));

        PhaseTimeline b = active();
        strictFix(b, 0);
        fix(b, 30_000, 50.001, 40); // 정확도 부족
        assertNull(b.getStopReason());
        strictFix(b, 40_000);
        assertEquals(50_000, b.totalsAt(60_000).getTotalValidScanMs());
    }

    @Test
    public void tc33_deviceLossStopsWithReason() {
        Object[][] cases = {
                {state(true, true, true, false, true, true), StopReason.PERMISSION_REVOKED},
                {state(true, true, false, true, true, true), StopReason.BLUETOOTH_OFF},
                {state(true, true, true, true, true, false), StopReason.SCAN_INTERRUPTED},
                {state(false, true, true, true, true, true), StopReason.FOREGROUND_EXIT},
                {state(true, false, true, true, true, true), StopReason.FOREGROUND_EXIT},
        };
        for (Object[] c : cases) {
            PhaseTimeline t = active();
            strictFix(t, 0);
            assertTrue(t.applyDeviceState((DeviceState) c[0], ns(20_000), BOOT));
            assertEquals(c[1], t.getStopReason());
            assertEquals(20_000, t.totalsAt(60_000).getTotalValidScanMs());
        }
    }

    @Test
    public void locationServiceOff_isPauseNotStop() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        t.applyDeviceState(state(true, true, true, true, false, true), ns(10_000), BOOT);
        t.applyDeviceState(DeviceState.allOk(), ns(20_000), BOOT);
        strictFix(t, 20_000);
        assertNull(t.getStopReason());
        assertEquals(30_000, t.totalsAt(40_000).getTotalValidScanMs());
        assertEquals(3, t.getDeviceEvents().size()); // 오프셋 0 초기 상태 + 변화 2건
    }

    @Test
    public void sameDeviceState_isNotRecordedAgain() {
        PhaseTimeline t = active();
        assertFalse(t.applyDeviceState(DeviceState.allOk(), ns(5_000), BOOT));
        assertEquals(1, t.getDeviceEvents().size());
    }

    @Test
    public void initialDeviceStateNotOk_stopsAtZero() {
        PhaseTimeline t = new PhaseTimeline(clock(Phase.ACTIVE), RULES, 0, 0, LAT_AS_DISTANCE,
                state(true, true, false, true, true, true), false);
        assertEquals(StopReason.BLUETOOTH_OFF, t.getStopReason());
        assertEquals(Long.valueOf(0), t.getStopOffsetMs());
    }

    @Test
    public void pauseSplitsIntervals_sameFixAppearsTwice() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        t.applyDeviceState(state(true, true, true, true, false, true), ns(10_000), BOOT);
        t.applyDeviceState(DeviceState.allOk(), ns(15_000), BOOT);
        assertEquals("[[0,10000)f0, [15000,25000)f0]", t.gpsIntervalsUntil(25_000).toString());
    }

    // ---- 표본 거르기 (TC-18) ----

    @Test
    public void tc18_invalidSamplesAreRejected() {
        PhaseTimeline t = active();
        assertEquals(PhaseTimeline.FixResult.REJECTED_INVALID,
                t.applyLocation(new LocationSample(10, 0, Double.NaN, ns(0), null), ns(0), BOOT));
        assertEquals(PhaseTimeline.FixResult.REJECTED_INVALID,
                t.applyLocation(new LocationSample(10, 0, -1, ns(0), null), ns(0), BOOT));
        assertEquals(PhaseTimeline.FixResult.REJECTED_INVALID,
                t.applyLocation(new LocationSample(Double.NaN, 0, 10, ns(0), null), ns(0), BOOT));
        assertEquals(PhaseTimeline.FixResult.REJECTED_FUTURE_SAMPLE,
                t.applyLocation(new LocationSample(10, 0, 10, ns(1_000), null), ns(0), BOOT));
        assertTrue(t.getFixes().isEmpty());
        assertEquals(0, t.totalsAt(10_000).getTotalValidScanMs());
    }

    @Test
    public void tc18_olderOrRepeatedSample_andBackwardsApplyTime_areRejected() {
        PhaseTimeline t = active();
        assertEquals(PhaseTimeline.FixResult.APPLIED, fix(t, 10_000, 10, 10, 0));
        assertEquals(PhaseTimeline.FixResult.REJECTED_OUT_OF_ORDER, fix(t, 12_000, 10, 10, 2_000)); // 같은 표본
        assertEquals(PhaseTimeline.FixResult.REJECTED_OUT_OF_ORDER, fix(t, 5_000, 10, 10, 0));      // 시각 역행
    }

    @Test
    public void fixAgeIsRoundedUp_conservatively() {
        PhaseTimeline t = active();
        // 표본 나이 29,999.5ms → 30,000ms로 올림. 그 순간까지만 신선하다.
        t.applyLocation(new LocationSample(10, 0, 10, ns(0) - 29_999_500_000L, null), ns(0), BOOT);
        assertEquals(30_000, t.getFixes().get(0).getFixAgeMs());
        assertEquals(0, t.totalsAt(10_000).getTotalValidScanMs());
    }

    // ---- 단조 시계·부팅 (TC-30) ----

    @Test
    public void tc30_otherBoot_isNotJoined() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        LocationSample s = new LocationSample(10, 0, 10, ns(5_000), null);
        assertEquals(PhaseTimeline.FixResult.REJECTED_TIME, t.applyLocation(s, ns(5_000), "boot-2"));
        assertNull(t.recordTargetObservation(ns(5_000), "boot-2"));
        assertNull(t.totalsAtElapsed(ns(5_000), "boot-2"));
        assertFalse(t.applyDeviceState(state(true, true, false, true, true, true), ns(5_000), "boot-2"));
        assertNull(t.getStopReason());
    }

    @Test
    public void tc11_pendingTimeline_neverAccumulatesOrStops() {
        PhaseTimeline p = pending();
        assertEquals(PhaseTimeline.FixResult.APPLIED, fix(p, 0, 80, 10)); // 센서로 걸어가는 중: 반경 밖은 정상
        strictFix(p, 10_000);
        assertNull(p.getStopReason());
        assertEquals(0, p.totalsAt(60_000).getTotalValidScanMs());
        assertEquals("p0", p.getFixes().get(0).getFixId());
        assertFalse(p.recordTargetObservation(ns(20_000), BOOT).isActiveQualifiedCandidate());
    }

    @Test(expected = IllegalArgumentException.class)
    public void preActiveFlag_onlyForActiveTimeline() {
        new PhaseTimeline(clock(Phase.GPS_PENDING), RULES, 0, 0, LAT_AS_DISTANCE, DeviceState.allOk(), true);
    }
}
