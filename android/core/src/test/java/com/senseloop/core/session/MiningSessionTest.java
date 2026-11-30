package com.senseloop.core.session;

import com.senseloop.core.ble.BleObservation;

import org.junit.Test;

import java.util.Arrays;
import java.util.List;

import static com.senseloop.core.session.Timelines.BOOT;
import static com.senseloop.core.session.Timelines.fix;
import static com.senseloop.core.session.Timelines.generalOnlyFix;
import static com.senseloop.core.session.Timelines.ns;
import static com.senseloop.core.session.Timelines.poorFix;
import static com.senseloop.core.session.Timelines.state;
import static com.senseloop.core.session.Timelines.strictFix;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * 5단계: HP·기본 피해·추가 타격과 완료 조건 (F3 FR-51~59·96, TC-26·27·31·54~64·108, API v1.3 §6 예시 s1·s2).
 * 시간은 모두 ACTIVE 기준점부터의 ms다.
 */
public class MiningSessionTest {

    private static final DeviceState LOCATION_OFF = state(true, true, true, true, false, true);
    private static final DeviceState BLUETOOTH_OFF = state(true, true, false, true, true, true);

    private static MiningSession session(int pickaxeLevel) {
        return new MiningSession(Timelines.active(), MiningRules.defaults(pickaxeLevel));
    }

    private static ObservationOutcome see(MiningSession s, String eventId, BleObservation obs, long atMs) {
        return s.onAdvertisement(eventId, obs, ns(atMs), BOOT);
    }

    /** 정상 파싱 광고를 atMs에 받는다. eventId는 "e" + atMs. */
    private static ObservationOutcome.HitDecision hit(MiningSession s, long atMs) {
        return see(s, "e" + atMs, Ads.parsed(), atMs).getHitDecision();
    }

    private static void device(MiningSession s, DeviceState st, long atMs) {
        s.getTimeline().applyDeviceState(st, ns(atMs), BOOT);
    }

    private static void strictFixesEvery(PhaseTimeline t, long fromMs, long toMs, long stepMs) {
        for (long at = fromMs; at <= toMs; at += stepMs) strictFix(t, at);
    }

    /** API v1.3 §6 일반 관측 예시 s2: d35·acc10·age1000 표본을 15초마다, ACTIVE 30초에 첫 파싱 ev-1. */
    private static MiningSession apiS2() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 35, 10, 1000);
        fix(t, 15_000, 35, 10, 1000);
        fix(t, 30_000, 35, 10, 1000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, see(s, "ev-1", Ads.parsed(), 30_000).getHitDecision());
        fix(t, 45_000, 35, 10, 1000);
        return s;
    }

    /** API v1.3 §6 GHOST 예시 s1: d20·acc10·age1000 표본을 15초마다 0~60초, 관측 없음. */
    private static MiningSession apiS1() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        for (long at = 0; at <= 60_000; at += 15_000) fix(t, at, 20, 10, 1000);
        return s;
    }

    private static List<String> intervals(CompletionSnapshot snap) {
        String[] out = new String[snap.getGpsIntervals().size()];
        for (int i = 0; i < out.length; i++) out[i] = snap.getGpsIntervals().get(i).toString();
        return Arrays.asList(out);
    }

    // ---------------------------------------------------------------- API v1.3 예시 재현

    @Test
    public void apiV13_observedExampleS2_reproducesSubmissionValues() {
        MiningSession s = apiS2();

        MiningEvaluation before = s.evaluate(57_999);
        assertEquals(MiningEvaluation.State.MINING, before.getState());
        assertEquals(1L, before.getHp().getHpMilli()); // 60 − 57.999 − 2 = 0.001HP
        assertEquals(1, before.getHp().getDisplayHp());

        MiningEvaluation e = s.evaluate(58_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(58_000), e.getConditionMetOffsetMs());

        CompletionSnapshot snap = s.completionSnapshot(59_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, snap.getClaim());
        assertEquals(58_000, snap.getConditionMetOffsetMs());
        assertEquals(58_000, snap.getTotalValidScanMs());
        assertEquals(0, snap.getQualifiedNegativeScanMs()); // d+acc = 45 > 40, 엄격 아님
        assertEquals(58_000, snap.getMiningActiveMs());
        assertEquals(0, snap.getFinalHp());
        assertTrue(snap.isTargetObserved());
        assertFalse(snap.isPreActiveTargetObserved());
        assertTrue(snap.isActiveQualifiedTargetObserved());
        assertEquals(Arrays.asList("ev-1"), snap.getActiveObservedEventIds());
        assertEquals(1, snap.getBonusHits().size());
        assertEquals("ev-1", snap.getBonusHits().get(0).getEventId());
        assertEquals(30_000, snap.getBonusHits().get(0).getOffsetMs());
        assertEquals(Arrays.asList("[0,15000)f0", "[15000,30000)f1", "[30000,45000)f2", "[45000,58000)f3"),
                intervals(snap));
        assertEquals(Double.valueOf(19.5), snap.getLastValidTemperatureCelsius());
        assertEquals(Timelines.ANCHOR_AT_MS, snap.getActiveAnchorAtEpochMs());
    }

    @Test
    public void apiV13_ghostExampleS1_reproducesSubmissionValues() {
        MiningSession s = apiS1();

        assertEquals(Long.valueOf(60_000), s.hpZeroOffsetMs());
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, s.evaluate(74_999).getState());

        MiningEvaluation e = s.evaluate(75_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());

        CompletionSnapshot snap = s.completionSnapshot(76_000);
        assertEquals(75_000, snap.getConditionMetOffsetMs());
        assertEquals(75_000, snap.getTotalValidScanMs());
        assertEquals(75_000, snap.getQualifiedNegativeScanMs());
        assertEquals(60_000, snap.getMiningActiveMs());
        assertEquals(0, snap.getFinalHp());
        assertFalse(snap.isTargetObserved());
        assertFalse(snap.isActiveQualifiedTargetObserved());
        assertTrue(snap.getActiveObservedEventIds().isEmpty());
        assertTrue(snap.getBonusHits().isEmpty());
        assertEquals(Arrays.asList("[0,15000)f0", "[15000,30000)f1", "[30000,45000)f2", "[45000,60000)f3",
                "[60000,75000)f4"), intervals(snap));
        assertNull(snap.getLastValidTemperatureCelsius());
    }

    // ---------------------------------------------------------------- 추가 타격 (FR-52~54)

    @Test
    public void tc54_firstParsedHitIsImmediate_observedOnlyGivesNoDamage() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);

        ObservationOutcome onlyObserved = see(s, "a", Ads.lengthError(), 1_000);
        assertEquals(ObservationOutcome.HitDecision.NOT_PARSED, onlyObserved.getHitDecision());
        assertNull(onlyObserved.getBonusHit());
        assertEquals(59_000, s.hpAt(1_000).getHpMilli());

        // 온도는 읽기 실패지만 구조 파싱은 성공했으므로 타격이다. 항목 valid를 기다리지 않는다.
        ObservationOutcome first = see(s, "b", Ads.parsedWithInvalidTemperature(), 2_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, first.getHitDecision());
        assertEquals(56_000, s.hpAt(2_000).getHpMilli()); // 60 − 2 − 2
        assertEquals(1, s.hpAt(2_000).getBonusHitCount());
    }

    @Test
    public void tc55_intervalBoundary_4999RejectedAnd5000Accepted() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 0));
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 4_999));
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 5_000));
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 9_999)); // 간격은 직전 '인정' 타격에서 잰다
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000));
        assertEquals(44_000, s.hpAt(10_000).getHpMilli()); // 60 − 10 − 3×2
    }

    @Test
    public void intervalUsesNanosecondsNotTruncatedOffsets() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        assertTrue(s.onAdvertisement("a", Ads.parsed(), ns(0) + 900_000L, BOOT).isHitAccepted()); // 0.9ms → offset 0
        // 5000.5ms → offset 5000이지만 실제 간격은 4999.6ms다.
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON,
                s.onAdvertisement("b", Ads.parsed(), ns(5_000) + 500_000L, BOOT).getHitDecision());
        // 5000.9ms → 실제 간격 정확히 5000.000ms
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED,
                s.onAdvertisement("c", Ads.parsed(), ns(5_000) + 900_000L, BOOT).getHitDecision());
    }

    @Test
    public void pickaxeDamageIsFixedPerLevel() {
        MiningSession lv2 = session(2);
        strictFix(lv2.getTimeline(), 0);
        hit(lv2, 0);
        assertEquals(56_000, lv2.hpAt(0).getHpMilli());

        MiningSession lv3 = session(3);
        strictFix(lv3.getTimeline(), 0);
        hit(lv3, 0);
        assertEquals(55_000, lv3.hpAt(0).getHpMilli());
        assertEquals(5, lv3.getBonusHits().get(0).getDamage());
    }

    @Test
    public void tc56_noHitInInvalidInterval_andNoRetroactiveHitAfterRecovery() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        poorFix(t, 2_000); // 품질 정지
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 3_000));
        assertEquals(58_000, s.hpAt(9_999).getHpMilli()); // 정지 중에는 기본 피해도 없다

        strictFix(t, 10_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000)); // 회복 뒤 첫 유효 파싱이 첫 타격
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 14_999));
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 15_000));
        assertEquals(49_000, s.hpAt(15_000).getHpMilli()); // 60 − (2 + 5) − 2×2
        assertEquals(10_000, s.getBonusHits().get(0).getOffsetMs());
    }

    @Test
    public void tc57_fragmentedValidIntervalsStillAllowRealFiveSecondHits() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 10, 10, 29_000);     // [0, 1000)만 신선
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 0));
        fix(t, 5_000, 10, 10, 29_000); // [5000, 6000)만 신선
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 5_000));
        assertEquals(2_000, t.totalsAt(6_000).getTotalValidScanMs()); // V=2초여도 실제 타격 2회
        assertEquals(54_000, s.hpAt(6_000).getHpMilli());
    }

    @Test
    public void tc59_hpFormulaWithFixedLevel1_andNoDamageWhilePaused() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        for (long at = 0; at <= 10_000; at += 5_000) assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, at));
        strictFix(t, 15_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 15_000));
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 20_000));
        device(s, LOCATION_OFF, 20_000); // 유효시간 20초에서 멈춘다(위치 서비스 OFF는 정지가 아니라 품질 정지)

        assertEquals(30_000, s.hpAt(20_000).getHpMilli()); // 60 − 20 − 5×2
        assertEquals(30_000, s.hpAt(40_000).getHpMilli());
        assertEquals(30, s.evaluate(40_000).getHp().getDisplayHp());
        assertEquals(MiningEvaluation.State.MINING, s.evaluate(40_000).getState());
    }

    @Test
    public void hpNeverBelowZero_andNoHitAfterHpZero() {
        MiningSession s = session(3);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        for (long at = 0; at <= 25_000; at += 5_000) {
            if (at == 15_000) strictFix(t, 15_000);
            assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, at));
        }
        strictFix(t, 30_000);
        // 30초: 기본 30 + 추가 6×5 = 60 → 이 순간 HP 0. 그래서 이 광고는 타격이 아니다(FR-54).
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO, hit(s, 30_000));
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO, hit(s, 35_000));
        assertEquals(Long.valueOf(30_000), s.hpZeroOffsetMs());
        assertEquals(0L, s.hpAt(50_000).getHpMilli());
        assertEquals(6, s.hpAt(50_000).getBonusHitCount());
        assertEquals(1L, s.hpAt(29_999).getHpMilli()); // 60 − 29.999 − 30 = 0.001HP
    }

    @Test
    public void outOfOrderScanIsNotAHit() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000));
        assertEquals(ObservationOutcome.HitDecision.OUT_OF_ORDER, hit(s, 7_000)); // 늦게 처리된 7초 광고
        assertEquals(1, s.getBonusHits().size());
    }

    // ---------------------------------------------------------------- 완료 조건 (FR-56~59)

    @Test
    public void tc26_observedCompletion_totalBoundary29999vs30000() {
        // HP를 먼저 0으로 만들고 total만 30초에 모자라게 한다. Lv.3, 위치 서비스 OFF로 25.5~100초 품질 정지.
        MiningSession s = session(3);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        hit(s, 0);
        hit(s, 5_000);
        hit(s, 10_000);
        strictFix(t, 15_000);
        hit(s, 15_000);
        hit(s, 20_000);
        hit(s, 25_000);
        device(s, LOCATION_OFF, 25_500);
        device(s, DeviceState.allOk(), 100_000);
        strictFix(t, 100_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 100_000)); // 남은 4.5HP에 5HP 타격

        assertEquals(Long.valueOf(100_000), s.hpZeroOffsetMs());
        MiningEvaluation before = s.evaluate(104_499);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, before.getState());
        assertEquals(29_999, before.getTotals().getTotalValidScanMs());

        MiningEvaluation e = s.evaluate(104_500);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(104_500), e.getConditionMetOffsetMs());
        assertEquals(25_500, s.completionSnapshot(104_500).getMiningActiveMs()); // HP 0 전까지의 유효시간
    }

    @Test
    public void tc27_negativeCompletion_boundary74999vs75000() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        generalOnlyFix(t, 0);                       // 처음 10초는 일반만
        strictFixesEvery(t, 10_000, 90_000, 10_000); // 그 뒤 엄격

        MiningEvaluation before = s.evaluate(84_999);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, before.getState());
        assertNull(before.getClaim());

        MiningEvaluation e = s.evaluate(85_000);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(85_000), e.getConditionMetOffsetMs());
        CompletionSnapshot snap = s.completionSnapshot(85_000);
        assertEquals(85_000, snap.getTotalValidScanMs());
        assertEquals(75_000, snap.getQualifiedNegativeScanMs());
        assertEquals(60_000, snap.getMiningActiveMs());
    }

    @Test
    public void tc61_tc63_parseFailureObservationCompletesObservedPath_andExcludesGhost() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 100_000, 10_000);
        // 엄격 표본이 100초 계속돼도, 20초의 길이 오류 관측 한 번이 GHOST를 영구 제외한다.
        ObservationOutcome o = see(s, "len-err", Ads.lengthError(), 20_000);
        assertTrue(o.getContext().isActiveQualifiedCandidate());

        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(60_000), e.getConditionMetOffsetMs()); // max(관측 20, total 30, HP0 60)
        assertEquals(60_000, e.getPointOffsetMs());
        assertEquals(60_000, e.getTotals().getTotalValidScanMs()); // 100초에 물어도 조건 성립 시각 값으로 고정

        CompletionSnapshot snap = s.completionSnapshot(100_000);
        assertEquals(20_000, snap.getQualifiedNegativeScanMs()); // 관측 시각에서 멈춘 기록용 값
        assertNull(snap.getLastValidTemperatureCelsius());        // 온도 없음 → 기능2가 EARTH
        assertTrue(snap.getBonusHits().isEmpty());
        assertEquals(Arrays.asList("len-err"), snap.getActiveObservedEventIds());
    }

    @Test
    public void tc62_tc64_otherSensorAdsDoNotExcludeGhost() {
        MiningSession s = apiS1();
        assertNull(see(s, "x1", Ads.otherSensor(), 10_000));
        assertNull(see(s, "x2", Ads.otherSensor(), 20_000));
        assertFalse(s.getTimeline().isSessionTargetObserved());
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, s.evaluate(75_000).getClaim());
    }

    @Test
    public void tc108_pendingOnlyObservation_noGhostAndNoObservedCompletion() {
        MiningSession s = new MiningSession(Timelines.activeAfterPendingObservation(), MiningRules.defaults(1));
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 280_000, 20_000);

        MiningEvaluation late = s.evaluate(299_999);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, late.getState());
        assertNull(late.getClaim());
        assertEquals(0, late.getTotals().getQualifiedNegativeScanMs());
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, s.evaluate(300_000).getState());
        assertEquals(MiningEvaluation.State.TIME_LIMIT_REACHED, s.evaluate(300_001).getState());
        assertNull(s.completionSnapshot(300_001));
    }

    @Test
    public void tc108_pendingObservation_thenNewActiveQualifiedObservationCompletes() {
        MiningSession s = new MiningSession(Timelines.activeAfterPendingObservation(), MiningRules.defaults(1));
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 100_000, 20_000);
        see(s, "act-1", Ads.lengthError(), 100_000);

        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(100_000), e.getConditionMetOffsetMs());
        CompletionSnapshot snap = s.completionSnapshot(100_000);
        assertTrue(snap.isPreActiveTargetObserved());
        assertTrue(snap.isTargetObserved());
        assertTrue(snap.isActiveQualifiedTargetObserved());
        assertEquals(0, snap.getQualifiedNegativeScanMs());
    }

    @Test
    public void unqualifiedActiveObservation_excludesGhostButIsNotObservedCompletion() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        poorFix(t, 20_000);
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 25_000));
        strictFixesEvery(t, 30_000, 120_000, 10_000);

        MiningEvaluation e = s.evaluate(119_999);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, e.getState());
        assertNull(e.getClaim());
        assertEquals(20_000, e.getTotals().getQualifiedNegativeScanMs());
    }

    @Test
    public void lateProcessedObservationRemovesGhostCandidate() {
        MiningSession s = apiS1();
        see(s, "late", Ads.parsed(), 74_000); // 스캔 시각 74초, 처리는 마지막
        MiningEvaluation e = s.evaluate(75_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim()); // 74초 관측은 적격이므로 일반 완료 경로
        assertEquals(Long.valueOf(74_000), e.getConditionMetOffsetMs());
        assertEquals(74_000, s.completionSnapshot(75_000).getQualifiedNegativeScanMs());
    }

    @Test
    public void observationAfterNegativeConditionStillExcludesGhost_conservative() {
        // 엄격 75초가 찬 뒤(90초)에 비적격 관측이 기록되면, 세션 관측 사실이 생겼으므로 GHOST 주장을 하지 않는다(FR-59).
        // 서버도 그 관측 A를 보면 GHOST를 거절한다. 그래서 6단계는 조건 성립 즉시 근거를 동결하고 관측 입력을 멈춰야 한다.
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 80_000, 10_000);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, s.evaluate(80_000).getClaim());
        poorFix(t, 85_000);
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 90_000));
        assertNull(s.evaluate(95_000).getClaim());
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, s.evaluate(95_000).getState());
    }

    @Test
    public void ghostAlsoNeedsHpZero_whenServerHpIsLarger() {
        // 기본값(HP 60)에서는 엄격 75초가 차기 전에 HP가 0이 된다. HP를 100으로 고정한 세션에서 HP 0도 조건인지 따로 본다.
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.fromSettings(100, 1, 5_000, 1, 2));
        strictFixesEvery(s.getTimeline(), 0, 110_000, 10_000);
        MiningEvaluation before = s.evaluate(99_999);
        assertEquals(MiningEvaluation.State.MINING, before.getState());
        assertTrue(before.getTotals().meetsMinNegativeScan());
        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(100_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void baseDamagePerSecondFromSettingsIsApplied() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.fromSettings(60, 2, 5_000, 1, 2));
        strictFix(s.getTimeline(), 0);
        assertEquals(40_000, s.hpAt(10_000).getHpMilli()); // 60 − 10초 × 2HP
        assertEquals(Long.valueOf(30_000), s.hpZeroOffsetMs());
    }

    @Test
    public void tc31_conditionAtExactly300000IsIncluded() {
        MiningSession s = session(3);
        strictFix(s.getTimeline(), 270_000);
        for (long at = 270_000; at <= 295_000; at += 5_000) {
            assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, at));
        }
        MiningEvaluation e = s.evaluate(300_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(Long.valueOf(300_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void tc31_conditionAt300001IsNotReached() {
        MiningSession s = session(3);
        strictFix(s.getTimeline(), 270_001);
        for (long at = 270_001; at <= 295_001; at += 5_000) hit(s, at);

        assertEquals(1L, s.hpAt(300_000).getHpMilli());
        assertNull(s.hpZeroOffsetMs());
        MiningEvaluation e = s.evaluate(300_001);
        assertEquals(MiningEvaluation.State.TIME_LIMIT_REACHED, e.getState());
        assertEquals(1, e.getHp().getDisplayHp());
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 300_001)); // 300초 뒤 새 활동 없음
    }

    @Test
    public void stopBeforeCondition_isStoppedAndFreezesHp() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 35, 10, 1000);
        fix(t, 15_000, 35, 10, 1000);
        fix(t, 30_000, 35, 10, 1000);
        hit(s, 30_000);
        device(s, BLUETOOTH_OFF, 40_000);

        MiningEvaluation e = s.evaluate(50_000);
        assertEquals(MiningEvaluation.State.STOPPED, e.getState());
        assertEquals(StopReason.BLUETOOTH_OFF, e.getStopReason());
        assertEquals(18_000, e.getHp().getHpMilli()); // 60 − 40 − 2
        assertEquals(MiningEvaluation.State.STOPPED, s.evaluate(300_001).getState());
        assertNull(s.completionSnapshot(300_001));
    }

    @Test
    public void stopAtExactConditionOffsetIsStopped_oneMsLaterIsConditionMet() {
        MiningSession same = apiS2();
        device(same, BLUETOOTH_OFF, 58_000);
        assertEquals(MiningEvaluation.State.STOPPED, same.evaluate(58_000).getState());

        MiningSession later = apiS2();
        device(later, BLUETOOTH_OFF, 58_001);
        MiningEvaluation e = later.evaluate(58_001);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(Long.valueOf(58_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void tc49_lastValidTemperatureUsesQualifiedObservationsUpToCondition() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        generalOnlyFix(t, 0);
        assertTrue(see(s, "A", Ads.parsed(2000, Ads.TS + 1), 1_000).isHitAccepted()); // 20℃, 적격
        poorFix(t, 2_000);
        see(s, "B", Ads.parsed(2500, Ads.TS + 3), 3_000);                              // 25℃, 비적격
        generalOnlyFix(t, 4_000);
        assertTrue(see(s, "C", Ads.parsed(-5000, Ads.TS + 6), 6_000).isHitAccepted()); // 온도 오류, 타격은 인정
        generalOnlyFix(t, 34_000);
        generalOnlyFix(t, 64_000);
        // 조건 성립: total 2 + (t − 4) + 추가 4 = 60 → t = 58초
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO,
                see(s, "D", Ads.parsed(3000, Ads.TS + 70), 70_000).getHitDecision());

        CompletionSnapshot snap = s.completionSnapshot(80_000);
        assertEquals(58_000, snap.getConditionMetOffsetMs());
        assertEquals(Double.valueOf(20.0), snap.getLastValidTemperatureCelsius());
        assertEquals("sensor 01@" + (Ads.TS + 1), snap.getLastValidTemperatureMeasurementId());
        assertEquals(Arrays.asList("A", "B", "C"), snap.getActiveObservedEventIds()); // D는 조건 성립 뒤
        assertEquals(2, snap.getBonusHits().size());
    }

    @Test
    public void hpZeroNeverReached_returnsNullAndMining() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0); // 30초만 신선
        assertNull(s.hpZeroOffsetMs());
        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(MiningEvaluation.State.MINING, e.getState());
        assertEquals(30, e.getHp().getDisplayHp());
        assertEquals(60, s.evaluate(0).getHp().getDisplayHp());
    }

    // ---------------------------------------------------------------- 입력 검사

    @Test
    public void otherBootObservationIsNotRecorded() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        ObservationOutcome o = s.onAdvertisement("x", Ads.parsed(), ns(1_000), "boot-2");
        assertEquals(ObservationOutcome.HitDecision.TIME_UNAVAILABLE, o.getHitDecision());
        assertNull(o.getContext());
        assertFalse(s.getTimeline().isSessionTargetObserved());
    }

    @Test
    public void duplicateEventIdIsRejected() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        see(s, "dup", Ads.parsed(), 0);
        try {
            see(s, "dup", Ads.parsed(), 6_000);
            fail("같은 eventId를 두 번 쓰면 안 된다");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    @Test(expected = IllegalArgumentException.class)
    public void pendingTimelineIsRejected() {
        new MiningSession(Timelines.pending(), MiningRules.defaults(1));
    }

    @Test
    public void miningRules_levelTableAndServerSnapshot() {
        assertEquals(2, MiningRules.defaults(1).getBonusHitDamage());
        assertEquals(4, MiningRules.defaults(2).getBonusHitDamage());
        assertEquals(5, MiningRules.defaults(3).getBonusHitDamage());
        // 서버가 고정한 스냅샷 값은 등급표로 다시 계산하지 않는다.
        assertEquals(7, MiningRules.fromSettings(60, 1, 5_000, 1, 7).getBonusHitDamage());
        for (int bad : new int[]{0, 4}) {
            try {
                MiningRules.defaults(bad);
                fail("곡괭이 등급 " + bad);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
    }
}
