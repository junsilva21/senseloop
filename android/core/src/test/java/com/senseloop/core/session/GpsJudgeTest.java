package com.senseloop.core.session;

import org.junit.Test;

import static com.senseloop.core.session.Timelines.RULES;
import static org.junit.Assert.*;

/** F3 TC-15~21·24: 표본 하나의 일반·엄격·이탈 판정 경계. */
public class GpsJudgeTest {

    @Test
    public void tc15_distance50Inclusive_50point001IsActualExit() {
        assertTrue(GpsJudge.isGeneral(RULES, 50.000, 20, 0));
        assertFalse(GpsJudge.isGeneral(RULES, 50.001, 20, 0));
        assertTrue(GpsJudge.isActualExit(RULES, 50.001, 20, 0));
        assertFalse(GpsJudge.isActualExit(RULES, 50.000, 20, 0));
    }

    @Test
    public void tc16_accuracy30Inclusive_30point001IsPauseNotExit() {
        assertTrue(GpsJudge.isGeneral(RULES, 20, 30.000, 0));
        assertFalse(GpsJudge.isGeneral(RULES, 20, 30.001, 0));
        assertFalse(GpsJudge.isActualExit(RULES, 20, 30.001, 0));
        assertFalse(GpsJudge.isActualExit(RULES, 60, 30.001, 0)); // 반경 밖처럼 보여도 정확도 부족이면 이탈 확정 금지
    }

    @Test
    public void tc17_age30sInclusive() {
        assertTrue(GpsJudge.isGeneral(RULES, 10, 10, 29_999));
        assertTrue(GpsJudge.isGeneral(RULES, 10, 10, 30_000));
        assertFalse(GpsJudge.isGeneral(RULES, 10, 10, 30_001));
        assertFalse(GpsJudge.isGeneral(RULES, 10, 10, -1)); // 미래 표본
    }

    @Test
    public void tc18_invalidMeasurementsAreNeverGeneral() {
        assertFalse(GpsJudge.isGeneral(RULES, Double.NaN, 10, 0));
        assertFalse(GpsJudge.isGeneral(RULES, 10, Double.NaN, 0));
        assertFalse(GpsJudge.isGeneral(RULES, 10, -1, 0));
        assertFalse(GpsJudge.isGeneral(RULES, 10, Double.POSITIVE_INFINITY, 0));
        assertFalse(GpsJudge.isActualExit(RULES, Double.POSITIVE_INFINITY, 10, 0));
    }

    @Test
    public void tc20_strictSum40Inclusive_generalStillValid() {
        assertTrue(GpsJudge.isStrict(RULES, 20, 20, 0));
        assertFalse(GpsJudge.isStrict(RULES, 20.001, 20, 0));
        assertTrue(GpsJudge.isGeneral(RULES, 20.001, 20, 0));
    }

    @Test
    public void tc21_strictAccuracy20Inclusive() {
        assertTrue(GpsJudge.isStrict(RULES, 10, 20.000, 0));
        assertFalse(GpsJudge.isStrict(RULES, 10, 20.001, 0));
        assertTrue(GpsJudge.isGeneral(RULES, 10, 20.001, 0));
    }

    @Test
    public void tc21_distanceOnlyCheckIsNotEnough() {
        // d ≤ 40만 보면 통과하지만 d+accuracy = 50 > 40이라 엄격이 아니다(FR-19 2항)
        assertFalse(GpsJudge.isStrict(RULES, 35, 15, 0));
    }

    @Test
    public void tc24_exitNeedsFreshAndAccurateSample() {
        assertTrue(GpsJudge.isActualExit(RULES, 50.001, 20, 30_000));
        assertFalse(GpsJudge.isActualExit(RULES, 50.001, 40, 0));
        assertFalse(GpsJudge.isActualExit(RULES, 50.001, 20, 30_001));
    }

    @Test
    public void tc19_haversine_meterFixtures() {
        DistanceCalculator h = DistanceCalculator.HAVERSINE;
        assertEquals(0.0, h.distanceMeters(36.628, 127.457, 36.628, 127.457), 1e-9);
        // 위도 1도 = 2πR/360 = 111,195.08m (R=6,371,008.8m)
        assertEquals(111_195.08, h.distanceMeters(0, 0, 1, 0), 0.01);
        // 공학관 예시 좌표에서 북쪽으로 0.00045도 ≈ 50.04m
        double d = h.distanceMeters(36.628, 127.457, 36.62845, 127.457);
        assertEquals(50.04, d, 0.01);
        assertEquals(d, h.distanceMeters(36.62845, 127.457, 36.628, 127.457), 1e-9); // 대칭
    }
}
