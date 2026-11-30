package com.senseloop.core.session;

import com.senseloop.core.ble.ServerTimeReference;

/** 세션 테스트 도우미. 시간은 ACTIVE 기준점부터의 ms로 적는다. */
final class Timelines {
    private Timelines() {}

    static final String BOOT = "boot-1";
    static final long ANCHOR_NS = 10_000_000_000L;
    /** 2026-11-22T06:00:00Z (API v1.3 예시의 activeAt). */
    static final long ANCHOR_AT_MS = 1_795_327_200_000L;
    static final CoreRules RULES = CoreRules.defaults();

    /**
     * 테스트용 거리 계산: 표본의 위도 값을 그대로 거리(m)로 쓴다.
     * 경계값(50.000, 50.001 등)을 정확히 넣기 위해서다. 실제 좌표 거리는 DistanceCalculatorTest에서 따로 시험한다.
     */
    static final DistanceCalculator LAT_AS_DISTANCE = new DistanceCalculator() {
        @Override
        public double distanceMeters(double sLat, double sLon, double lat, double lon) {
            return lat;
        }
    };

    static long ns(long offsetMs) {
        return ANCHOR_NS + offsetMs * 1_000_000L;
    }

    static PhaseClock clock(Phase phase) {
        return PhaseClock.start(phase, ANCHOR_NS, BOOT, new ServerTimeReference(ANCHOR_AT_MS, ANCHOR_NS, BOOT));
    }

    static PhaseTimeline active() {
        return new PhaseTimeline(clock(Phase.ACTIVE), RULES, 0, 0, LAT_AS_DISTANCE, DeviceState.allOk(), false);
    }

    static PhaseTimeline activeAfterPendingObservation() {
        return new PhaseTimeline(clock(Phase.ACTIVE), RULES, 0, 0, LAT_AS_DISTANCE, DeviceState.allOk(), true);
    }

    static PhaseTimeline pending() {
        return new PhaseTimeline(clock(Phase.GPS_PENDING), RULES, 0, 0, LAT_AS_DISTANCE, DeviceState.allOk(), false);
    }

    /** atMs에 표본을 적용한다. 표본은 ageMs만큼 전에 측정된 것이다. */
    static PhaseTimeline.FixResult fix(PhaseTimeline t, long atMs, double distance, double accuracy, long ageMs) {
        LocationSample s = new LocationSample(distance, 0, accuracy, ns(atMs) - ageMs * 1_000_000L, null);
        return t.applyLocation(s, ns(atMs), BOOT);
    }

    static PhaseTimeline.FixResult fix(PhaseTimeline t, long atMs, double distance, double accuracy) {
        return fix(t, atMs, distance, accuracy, 0);
    }

    /** 일반·엄격 모두 만족하는 표본 (d10, acc10). */
    static void strictFix(PhaseTimeline t, long atMs) { fix(t, atMs, 10, 10); }

    /** 일반만 만족하는 표본 (d30, acc15 → d+acc=45 > 40). */
    static void generalOnlyFix(PhaseTimeline t, long atMs) { fix(t, atMs, 30, 15); }

    /** 품질 정지 표본 (accuracy 31m > 30m). */
    static void poorFix(PhaseTimeline t, long atMs) { fix(t, atMs, 10, 31); }

    static DeviceState state(boolean fg, boolean screen, boolean bt, boolean perm, boolean loc, boolean scan) {
        return new DeviceState(fg, screen, bt, perm, loc, scan);
    }
}
