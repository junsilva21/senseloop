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
 * 5단계: HP·타격 연출과 완료 조건 (2026-12-01 확정 계약, Backend API v1.3 §6 예시 s1·s2, 통합시험 BT-03·04).
 * 규칙: 시작 HP 75, DPS Lv.1/2/3 = 10/12/14 HP단위/ms(1 HP = 10,000단위), 엄격 미관측 70초, BLE 추가 피해 없음.
 * 시간은 모두 ACTIVE 기준점부터의 ms다.
 */
public class MiningSessionTest {

    private static final DeviceState LOCATION_OFF = state(true, true, true, true, false, true);
    private static final DeviceState BLUETOOTH_OFF = state(true, true, false, true, true, true);
    private static final long HP = MiningRules.UNITS_PER_HP;

    private static MiningSession session(int pickaxeLevel) {
        return new MiningSession(Timelines.active(), MiningRules.defaults(pickaxeLevel));
    }

    private static ObservationOutcome see(MiningSession s, String eventId, BleObservation obs, long atMs) {
        return s.onAdvertisement(eventId, obs, ns(atMs), BOOT);
    }

    /** 정상 파싱 광고를 atMs에 받는다. eventId는 "e" + atMs. 결과는 타격 연출 판정이다. */
    private static ObservationOutcome.HitDecision hit(MiningSession s, long atMs) {
        return see(s, "e" + atMs, Ads.parsed(), atMs).getHitDecision();
    }

    private static void device(MiningSession s, DeviceState st, long atMs) {
        s.getTimeline().applyDeviceState(st, ns(atMs), BOOT);
    }

    private static void strictFixesEvery(PhaseTimeline t, long fromMs, long toMs, long stepMs) {
        for (long at = fromMs; at <= toMs; at += stepMs) strictFix(t, at);
    }

    /** API §6 일반 관측 예시 s2: Lv.1, d35·acc10·age1000 표본을 15초마다 0~60초, ACTIVE 30초에 첫 파싱 ev-1. */
    private static MiningSession apiS2() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 35, 10, 1000);
        fix(t, 15_000, 35, 10, 1000);
        fix(t, 30_000, 35, 10, 1000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, see(s, "ev-1", Ads.parsed(), 30_000).getHitDecision());
        fix(t, 45_000, 35, 10, 1000);
        fix(t, 60_000, 35, 10, 1000);
        return s;
    }

    /** API §6 GHOST 예시 s1: Lv.3, d20·acc10·age1000 표본을 15초마다 0~60초, 관측 없음. */
    private static MiningSession apiS1() {
        MiningSession s = session(3);
        PhaseTimeline t = s.getTimeline();
        for (long at = 0; at <= 60_000; at += 15_000) fix(t, at, 20, 10, 1000);
        return s;
    }

    private static List<String> intervals(CompletionSnapshot snap) {
        String[] out = new String[snap.getGpsIntervals().size()];
        for (int i = 0; i < out.length; i++) out[i] = snap.getGpsIntervals().get(i).toString();
        return Arrays.asList(out);
    }

    // ---------------------------------------------------------------- API 예시 재현

    @Test
    public void api_observedExampleS2_reproducesSubmissionValues() {
        MiningSession s = apiS2();
        assertEquals(45, s.hpAt(30_000).getDisplayHp()); // 예시: 타격 연출 당시 HP 45

        MiningEvaluation before = s.evaluate(74_999);
        assertEquals(MiningEvaluation.State.MINING, before.getState());
        assertEquals(10L, before.getHp().getHpUnits()); // 750000 − 74999 × 10
        assertEquals(1, before.getHp().getDisplayHp());

        MiningEvaluation e = s.evaluate(75_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(75_000), e.getConditionMetOffsetMs());

        CompletionSnapshot snap = s.completionSnapshot(76_000);
        assertEquals(75_000, snap.getConditionMetOffsetMs());
        assertEquals(75_000, snap.getTotalValidScanMs());
        assertEquals(0, snap.getQualifiedNegativeScanMs()); // d+acc = 45 > 40, 엄격 아님
        assertEquals(75_000, snap.getMiningActiveMs());
        assertEquals(0, snap.getFinalHp());
        assertTrue(snap.isTargetObserved());
        assertFalse(snap.isPreActiveTargetObserved());
        assertTrue(snap.isActiveQualifiedTargetObserved());
        assertEquals(Arrays.asList("ev-1"), snap.getActiveObservedEventIds());
        assertEquals(Arrays.asList("[0,15000)f0", "[15000,30000)f1", "[30000,45000)f2", "[45000,60000)f3",
                "[60000,75000)f4"), intervals(snap));
        assertEquals(Double.valueOf(19.5), snap.getLastValidTemperatureCelsius());
        assertEquals(Timelines.ANCHOR_AT_MS, snap.getActiveAnchorAtEpochMs());
    }

    @Test
    public void api_ghostExampleS1_reproducesSubmissionValues() {
        MiningSession s = apiS1();

        assertEquals(Long.valueOf(53_572), s.hpZeroOffsetMs());
        assertEquals(MiningEvaluation.State.MINING, s.evaluate(53_571).getState());
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, s.evaluate(53_572).getState());
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, s.evaluate(69_999).getState());

        MiningEvaluation e = s.evaluate(70_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());

        CompletionSnapshot snap = s.completionSnapshot(71_000);
        assertEquals(70_000, snap.getConditionMetOffsetMs());
        assertEquals(70_000, snap.getTotalValidScanMs());
        assertEquals(70_000, snap.getQualifiedNegativeScanMs());
        assertEquals(53_572, snap.getMiningActiveMs());
        assertEquals(0, snap.getFinalHp());
        assertFalse(snap.isTargetObserved());
        assertFalse(snap.isActiveQualifiedTargetObserved());
        assertTrue(snap.getActiveObservedEventIds().isEmpty());
        assertEquals(Arrays.asList("[0,15000)f0", "[15000,30000)f1", "[30000,45000)f2", "[45000,60000)f3",
                "[60000,70000)f4"), intervals(snap));
        assertNull(snap.getLastValidTemperatureCelsius());
    }

    // ---------------------------------------------------------------- HP 0 경계 (BT-03)

    /** 레벨별 HP 0 경계: Lv.1 74999/75000, Lv.2 62499/62500, Lv.3 53571/53572ms. */
    @Test
    public void hpZeroBoundaryPerLevel() {
        long[][] table = {{1, 75_000}, {2, 62_500}, {3, 53_572}};
        for (long[] row : table) {
            MiningSession s = session((int) row[0]);
            strictFixesEvery(s.getTimeline(), 0, 90_000, 20_000);
            long zero = row[1];
            assertEquals("Lv." + row[0], Long.valueOf(zero), s.hpZeroOffsetMs());
            assertFalse(s.hpAt(zero - 1).isZero());
            assertEquals(1, s.hpAt(zero - 1).getDisplayHp());
            assertTrue(s.hpAt(zero).isZero());
            assertEquals(zero, s.hpAt(zero).getMiningActiveMs());
            assertEquals(zero, s.hpAt(90_000).getMiningActiveMs()); // HP 0 뒤 채굴시간은 늘지 않는다
        }
        MiningSession lv3 = session(3);
        strictFix(lv3.getTimeline(), 0);
        strictFix(lv3.getTimeline(), 25_000);
        assertEquals(6L, lv3.hpAt(53_571).getHpUnits()); // 750000 − 53571 × 14 = 6단위 → 표시 1
    }

    /** GHOST 최소 완료(엄격 연속 충족): Lv.1 75000(HP 0까지 대기), Lv.2·3 70000. HP 0 뒤 추가 확인 0/7500/16428. */
    @Test
    public void ghostMinimumCompletionPerLevel() {
        long[][] table = {{1, 75_000, 0}, {2, 70_000, 7_500}, {3, 70_000, 16_428}};
        for (long[] row : table) {
            MiningSession s = session((int) row[0]);
            strictFixesEvery(s.getTimeline(), 0, 90_000, 20_000);
            MiningEvaluation e = s.evaluate(100_000);
            assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
            assertEquals("Lv." + row[0], Long.valueOf(row[1]), e.getConditionMetOffsetMs());
            assertEquals(row[2], e.getConditionMetOffsetMs() - s.hpZeroOffsetMs());
        }
    }

    @Test
    public void lv1_ghostWaitsForHpZeroAfterStrict70s() {
        MiningSession s = session(1);
        strictFixesEvery(s.getTimeline(), 0, 90_000, 10_000);
        MiningEvaluation before = s.evaluate(74_999);
        assertEquals(MiningEvaluation.State.MINING, before.getState());
        assertTrue(before.getTotals().meetsMinNegativeScan());
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, s.evaluate(75_000).getClaim());
    }

    // ---------------------------------------------------------------- 타격 연출 (피해 없음)

    @Test
    public void strikeCueNeedsParsing_andGivesNoDamage() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);

        ObservationOutcome onlyObserved = see(s, "a", Ads.lengthError(), 1_000);
        assertEquals(ObservationOutcome.HitDecision.NOT_PARSED, onlyObserved.getHitDecision());
        assertNull(onlyObserved.getStrikeCue());

        // 온도는 읽기 실패지만 구조 파싱은 성공했으므로 연출은 재생한다. HP는 시간으로만 준다.
        ObservationOutcome first = see(s, "b", Ads.parsedWithInvalidTemperature(), 2_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, first.getHitDecision());
        assertEquals("b", first.getStrikeCue().getEventId());
        assertEquals(750_000L - 2_000L * 10, s.hpAt(2_000).getHpUnits());
    }

    @Test
    public void strikeHpIsIdenticalWithAndWithoutAdvertisements() {
        MiningSession withAds = session(2);
        MiningSession without = session(2);
        strictFixesEvery(withAds.getTimeline(), 0, 60_000, 20_000);
        strictFixesEvery(without.getTimeline(), 0, 60_000, 20_000);
        for (long at = 0; at <= 60_000; at += 5_000) hit(withAds, at);
        for (long at = 0; at <= 80_000; at += 1_000) {
            assertEquals(without.hpAt(at).getHpUnits(), withAds.hpAt(at).getHpUnits());
        }
        assertEquals(without.hpZeroOffsetMs(), withAds.hpZeroOffsetMs());
    }

    @Test
    public void strikeIntervalBoundary_4999RejectedAnd5000Accepted() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 0));
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 4_999));
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 5_000));
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 9_999)); // 간격은 직전 '재생한' 연출에서 잰다
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000));
        assertEquals(3, s.getStrikeCues().size());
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
    public void pickaxeDpsIsFixedPerLevel() {
        long[] expected = {750_000L - 100_000L, 750_000L - 120_000L, 750_000L - 140_000L};
        for (int lv = 1; lv <= 3; lv++) {
            MiningSession s = session(lv);
            strictFix(s.getTimeline(), 0);
            assertEquals(expected[lv - 1], s.hpAt(10_000).getHpUnits()); // 10초 × 1.0/1.2/1.4 HP
        }
    }

    @Test
    public void noStrikeInInvalidInterval_andNoDamageWhilePaused() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        poorFix(t, 2_000); // 품질 정지
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 3_000));
        assertEquals(750_000L - 20_000L, s.hpAt(9_999).getHpUnits()); // 정지 중에는 피해가 없다

        strictFix(t, 10_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000)); // 회복 뒤 첫 유효 파싱
        assertEquals(ObservationOutcome.HitDecision.TOO_SOON, hit(s, 14_999));
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 15_000));
        assertEquals(750_000L - 70_000L, s.hpAt(15_000).getHpUnits()); // 유효 7초
        assertEquals(10_000, s.getStrikeCues().get(0).getOffsetMs());
    }

    @Test
    public void fragmentedValidIntervalsStillAllowRealFiveSecondStrikes() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 10, 10, 29_000);     // [0, 1000)만 신선
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 0));
        fix(t, 5_000, 10, 10, 29_000); // [5000, 6000)만 신선
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 5_000));
        assertEquals(2_000, t.totalsAt(6_000).getTotalValidScanMs());
        assertEquals(750_000L - 20_000L, s.hpAt(6_000).getHpUnits());
    }

    @Test
    public void hpFormula_locationOffPausesDamage() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFix(t, 0);
        strictFix(t, 15_000);
        device(s, LOCATION_OFF, 20_000); // 유효시간 20초에서 멈춘다(위치 서비스 OFF는 정지가 아니라 품질 정지)

        assertEquals(55 * HP, s.hpAt(20_000).getHpUnits());
        assertEquals(55 * HP, s.hpAt(40_000).getHpUnits());
        assertEquals(55, s.evaluate(40_000).getHp().getDisplayHp());
        assertEquals(MiningEvaluation.State.MINING, s.evaluate(40_000).getState());
    }

    @Test
    public void hpNeverBelowZero_andNoStrikeAfterHpZero() {
        MiningSession s = session(3);
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 60_000, 15_000);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 50_000));
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO, hit(s, 55_000)); // 53.572초에 HP 0
        assertEquals(Long.valueOf(53_572), s.hpZeroOffsetMs());
        assertEquals(0L, s.hpAt(80_000).getHpUnits());
        assertEquals(1, s.getStrikeCues().size());
    }

    @Test
    public void outOfOrderScanIsNotAStrike() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0);
        assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit(s, 10_000));
        assertEquals(ObservationOutcome.HitDecision.OUT_OF_ORDER, hit(s, 7_000)); // 늦게 처리된 7초 광고
        assertEquals(1, s.getStrikeCues().size());
    }

    // ---------------------------------------------------------------- 완료 조건

    @Test
    public void observedCompletion_totalBoundary29999vs30000() {
        // HP 0이 total 30초보다 먼저 오려면 시작 HP가 작아야 한다. 서버 스냅샷 HP 20, Lv.1 → HP 0은 20초.
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.fromSettings(20, 10, 5_000, 1));
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 40_000, 10_000);
        see(s, "ev", Ads.parsed(), 1_000);

        assertEquals(Long.valueOf(20_000), s.hpZeroOffsetMs());
        MiningEvaluation before = s.evaluate(29_999);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, before.getState());
        assertEquals(29_999, before.getTotals().getTotalValidScanMs());

        MiningEvaluation e = s.evaluate(30_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(30_000), e.getConditionMetOffsetMs());
        assertEquals(20_000, s.completionSnapshot(30_000).getMiningActiveMs()); // HP 0 경계에서 멈춘 채굴시간
    }

    @Test
    public void negativeCompletion_boundary69999vs70000() {
        MiningSession s = session(2);
        PhaseTimeline t = s.getTimeline();
        generalOnlyFix(t, 0);                        // 처음 10초는 일반만
        strictFixesEvery(t, 10_000, 90_000, 10_000); // 그 뒤 엄격 → negative 70초는 80초에 찬다

        MiningEvaluation before = s.evaluate(79_999);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, before.getState());
        assertNull(before.getClaim());
        assertEquals(69_999, before.getTotals().getQualifiedNegativeScanMs());

        MiningEvaluation e = s.evaluate(80_000);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(80_000), e.getConditionMetOffsetMs());
        CompletionSnapshot snap = s.completionSnapshot(80_000);
        assertEquals(80_000, snap.getTotalValidScanMs());
        assertEquals(70_000, snap.getQualifiedNegativeScanMs());
        assertEquals(62_500, snap.getMiningActiveMs());
    }

    @Test
    public void parseFailureObservationCompletesObservedPath_andExcludesGhost() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        strictFixesEvery(t, 0, 100_000, 10_000);
        // 엄격 표본이 100초 계속돼도, 20초의 길이 오류 관측 한 번이 GHOST를 제외한다.
        ObservationOutcome o = see(s, "len-err", Ads.lengthError(), 20_000);
        assertTrue(o.getContext().isActiveQualifiedCandidate());

        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(75_000), e.getConditionMetOffsetMs()); // max(관측 20, total 30, HP0 75)
        assertEquals(75_000, e.getPointOffsetMs());
        assertEquals(75_000, e.getTotals().getTotalValidScanMs()); // 100초에 물어도 조건 성립 시각 값으로 고정

        CompletionSnapshot snap = s.completionSnapshot(100_000);
        assertEquals(20_000, snap.getQualifiedNegativeScanMs()); // 관측 시각에서 멈춘 기록용 값
        assertNull(snap.getLastValidTemperatureCelsius());        // 온도 없음 → 기능2가 EARTH
        assertEquals(Arrays.asList("len-err"), snap.getActiveObservedEventIds());
    }

    @Test
    public void otherSensorAdsDoNotExcludeGhost() {
        MiningSession s = apiS1();
        assertNull(see(s, "x1", Ads.otherSensor(), 10_000));
        assertNull(see(s, "x2", Ads.otherSensor(), 20_000));
        assertFalse(s.getTimeline().isSessionTargetObserved());
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, s.evaluate(70_000).getClaim());
    }

    @Test
    public void pendingOnlyObservation_noGhostAndNoObservedCompletion() {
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
    public void pendingObservation_thenNewActiveQualifiedObservationCompletes() {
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
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, e.getState()); // HP 0은 85초
        assertNull(e.getClaim());
        assertEquals(20_000, e.getTotals().getQualifiedNegativeScanMs());
    }

    @Test
    public void lateProcessedObservationBeforeGhostTime_switchesToObservedPath() {
        MiningSession s = apiS1();
        see(s, "late", Ads.parsed(), 69_000); // 스캔 시각 69초, 처리는 마지막
        MiningEvaluation e = s.evaluate(70_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim()); // 69초 관측은 적격이므로 일반 완료 경로
        assertEquals(Long.valueOf(69_000), e.getConditionMetOffsetMs());
        assertEquals(69_000, s.completionSnapshot(70_000).getQualifiedNegativeScanMs());
    }

    /** 같은 밀리초 규칙: 첫 대상 관측이 엄격 70초 도달과 같은 밀리초면 GHOST가 아니다. 적격이면 일반 완료다. */
    @Test
    public void sameMillisecondQualifiedObservation_isObservedCompletionNotGhost() {
        MiningSession s = apiS1();
        see(s, "edge", Ads.parsed(), 70_000);
        MiningEvaluation e = s.evaluate(70_000);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(70_000), e.getConditionMetOffsetMs());
        CompletionSnapshot snap = s.completionSnapshot(70_000);
        assertTrue(snap.isTargetObserved());
        assertEquals(Arrays.asList("edge"), snap.getActiveObservedEventIds());
    }

    /** 같은 밀리초 규칙: 비적격 관측뿐이면 GHOST·일반 완료 모두 아니다. 새 적격 관측을 기다린다. */
    @Test
    public void sameMillisecondUnqualifiedObservation_waitsForNewQualifiedObservation() {
        MiningSession s = apiS1();
        device(s, LOCATION_OFF, 70_000); // 70초부터 품질 정지 → negative는 정확히 70000에서 멈춘다
        ObservationOutcome o = see(s, "edge", Ads.parsed(), 70_000);
        assertFalse(o.getContext().isActiveQualifiedCandidate());
        assertEquals(70_000, s.getTimeline().totalsAt(80_000).getQualifiedNegativeScanMs());

        MiningEvaluation e = s.evaluate(80_000);
        assertEquals(MiningEvaluation.State.HP_ZERO_VERIFYING, e.getState());
        assertNull(e.getClaim());
    }

    /** 첫 관측이 GHOST 성립 시각보다 늦으면, 성립 시각에는 미관측이었으므로 GHOST가 그대로다(정상 동결 뒤 광고는 소급하지 않는다). */
    @Test
    public void observationAfterGhostConditionDoesNotRemoveGhost() {
        MiningSession s = apiS1();
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, s.evaluate(70_000).getClaim());
        see(s, "after", Ads.parsed(), 70_001);
        MiningEvaluation e = s.evaluate(70_001);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(70_000), e.getConditionMetOffsetMs());
        assertTrue(s.completionSnapshot(70_001).getActiveObservedEventIds().isEmpty()); // 70001 관측은 근거 범위 밖
    }

    @Test
    public void ghostAlsoNeedsHpZero_whenServerHpIsLarger() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.fromSettings(100, 10, 5_000, 1));
        strictFixesEvery(s.getTimeline(), 0, 110_000, 10_000);
        MiningEvaluation before = s.evaluate(99_999);
        assertEquals(MiningEvaluation.State.MINING, before.getState());
        assertTrue(before.getTotals().meetsMinNegativeScan());
        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(OutcomeClaim.NEGATIVE_COMPLETE, e.getClaim());
        assertEquals(Long.valueOf(100_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void damageUnitsFromSettingsAreApplied() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.fromSettings(60, 20, 5_000, 1));
        strictFix(s.getTimeline(), 0);
        assertEquals(40 * HP, s.hpAt(10_000).getHpUnits()); // 60 − 10초 × 2HP
        assertEquals(Long.valueOf(30_000), s.hpZeroOffsetMs());
    }

    @Test
    public void conditionAtExactly300000IsIncluded() {
        MiningSession s = session(3);
        strictFix(s.getTimeline(), 246_428);
        strictFix(s.getTimeline(), 270_000);
        see(s, "ev", Ads.parsed(), 250_000);
        MiningEvaluation e = s.evaluate(300_000);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(Long.valueOf(300_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void conditionAt300001IsNotReached() {
        MiningSession s = session(3);
        strictFix(s.getTimeline(), 246_429);
        strictFix(s.getTimeline(), 270_001);
        see(s, "ev", Ads.parsed(), 250_000);

        assertEquals(6L, s.hpAt(300_000).getHpUnits());
        assertNull(s.hpZeroOffsetMs());
        MiningEvaluation e = s.evaluate(300_001);
        assertEquals(MiningEvaluation.State.TIME_LIMIT_REACHED, e.getState());
        assertEquals(1, e.getHp().getDisplayHp());
        assertEquals(ObservationOutcome.HitDecision.NOT_QUALIFIED, hit(s, 300_001)); // 300초 뒤 새 활동 없음
    }

    @Test
    public void stopBeforeCondition_isStoppedAndFreezesHp() {
        MiningSession s = apiS2();
        device(s, BLUETOOTH_OFF, 70_000);

        MiningEvaluation e = s.evaluate(80_000);
        assertEquals(MiningEvaluation.State.STOPPED, e.getState());
        assertEquals(StopReason.BLUETOOTH_OFF, e.getStopReason());
        assertEquals(5 * HP, e.getHp().getHpUnits()); // 75 − 70
        assertEquals(MiningEvaluation.State.STOPPED, s.evaluate(300_001).getState());
        assertNull(s.completionSnapshot(300_001));
    }

    @Test
    public void stopAtExactConditionOffsetIsStopped_oneMsLaterIsConditionMet() {
        MiningSession same = apiS2();
        device(same, BLUETOOTH_OFF, 75_000);
        assertEquals(MiningEvaluation.State.STOPPED, same.evaluate(75_000).getState());

        MiningSession later = apiS2();
        device(later, BLUETOOTH_OFF, 75_001);
        MiningEvaluation e = later.evaluate(75_001);
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.getState());
        assertEquals(Long.valueOf(75_000), e.getConditionMetOffsetMs());
    }

    @Test
    public void lastValidTemperatureUsesQualifiedObservationsUpToCondition() {
        MiningSession s = session(1);
        PhaseTimeline t = s.getTimeline();
        generalOnlyFix(t, 0);
        assertTrue(see(s, "A", Ads.parsed(2000, Ads.TS + 1), 1_000).isHitAccepted()); // 20℃, 적격
        poorFix(t, 2_000);
        see(s, "B", Ads.parsed(2500, Ads.TS + 3), 3_000);                              // 25℃, 비적격
        generalOnlyFix(t, 4_000);
        assertTrue(see(s, "C", Ads.parsed(-5000, Ads.TS + 6), 6_000).isHitAccepted()); // 온도 오류, 연출은 재생
        generalOnlyFix(t, 34_000);
        generalOnlyFix(t, 64_000);
        // 조건 성립: total 2 + (t − 4) = 75 → t = 77초
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO,
                see(s, "D", Ads.parsed(3000, Ads.TS + 80), 80_000).getHitDecision());

        CompletionSnapshot snap = s.completionSnapshot(85_000);
        assertEquals(77_000, snap.getConditionMetOffsetMs());
        assertEquals(Double.valueOf(20.0), snap.getLastValidTemperatureCelsius());
        assertEquals("sensor 01@" + (Ads.TS + 1), snap.getLastValidTemperatureMeasurementId());
        assertEquals(Arrays.asList("A", "B", "C"), snap.getActiveObservedEventIds()); // D는 조건 성립 뒤
        assertEquals(2, s.getStrikeCues().size());
    }

    @Test
    public void hpZeroNeverReached_returnsNullAndMining() {
        MiningSession s = session(1);
        strictFix(s.getTimeline(), 0); // 30초만 신선
        assertNull(s.hpZeroOffsetMs());
        MiningEvaluation e = s.evaluate(100_000);
        assertEquals(MiningEvaluation.State.MINING, e.getState());
        assertEquals(45, e.getHp().getDisplayHp());
        assertEquals(75, s.evaluate(0).getHp().getDisplayHp());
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
        assertEquals(10, MiningRules.defaults(1).getMiningDamageUnitsPerMs());
        assertEquals(12, MiningRules.defaults(2).getMiningDamageUnitsPerMs());
        assertEquals(14, MiningRules.defaults(3).getMiningDamageUnitsPerMs());
        assertEquals(75, MiningRules.defaults(1).getInitialHp());
        assertEquals(750_000L, MiningRules.defaults(1).initialHpUnits());
        assertEquals(75_000L, MiningRules.defaults(1).hpZeroMiningMs());
        assertEquals(62_500L, MiningRules.defaults(2).hpZeroMiningMs());
        assertEquals(53_572L, MiningRules.defaults(3).hpZeroMiningMs()); // 53571.43… 올림
        // 서버가 고정한 스냅샷 값은 레벨표로 다시 계산하지 않는다.
        assertEquals(11, MiningRules.fromSettings(75, 11, 5_000, 1).getMiningDamageUnitsPerMs());
        for (int bad : new int[]{0, 4}) {
            try {
                MiningRules.defaults(bad);
                fail("곡괭이 레벨 " + bad);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
    }
}
