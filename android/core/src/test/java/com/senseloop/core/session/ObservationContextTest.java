package com.senseloop.core.session;

import com.senseloop.core.ble.ServerTimeReference;
import org.junit.Test;

import static com.senseloop.core.session.Timelines.*;
import static org.junit.Assert.*;

/** API v1.3 §5: 관측 A의 offsetMs·phaseAnchorAt·gpsFix·deviceEvent 대응 관계. */
public class ObservationContextTest {

    @Test
    public void v13_serverChecks_holdByConstruction() {
        PhaseTimeline t = active();
        fix(t, 30_000, 35, 10, 1_000);
        for (long obs : new long[]{30_000, 45_000}) {
            ObservationContext c = t.recordTargetObservation(ns(obs), BOOT);
            GpsFixRecord f = c.getGpsFix();
            assertTrue(f.getSampledOffsetMs() <= c.getOffsetMs());
            assertEquals(f.getFixAgeMs() + (c.getOffsetMs() - f.getSampledOffsetMs()), (long) c.getFixAgeMs());
            assertEquals(c.getOffsetMs(), c.getDeviceEvent().getOffsetMs());
            assertEquals(c.getPhaseAnchorAtEpochMs() + c.getOffsetMs(), c.getObservedAtEpochMs());
            assertEquals(c.getObservedAtEpochMs(), c.getDeviceEvent().getObservedAtEpochMs());
            assertEquals(35.0, c.getDistanceMeters(), 0.0);
        }
        assertEquals(Long.valueOf(16_000), t.contextAt(45_000).getFixAgeMs()); // 1000 + 15000
    }

    @Test
    public void activeQualifiedCandidate_followsGeneralGpsAndDevice() {
        PhaseTimeline t = active();
        fix(t, 30_000, 35, 10, 1_000); // 59,000ms까지 신선
        assertTrue(t.contextAt(30_000).isActiveQualifiedCandidate());
        assertTrue(t.contextAt(59_000).isActiveQualifiedCandidate());  // age 30,000
        assertFalse(t.contextAt(59_001).isActiveQualifiedCandidate()); // age 30,001
        assertFalse(t.contextAt(10_000).isActiveQualifiedCandidate()); // 아직 표본 없음
    }

    @Test
    public void noFix_meansGpsFieldsNull() {
        PhaseTimeline t = active();
        ObservationContext c = t.recordTargetObservation(ns(5_000), BOOT);
        assertNull(c.getGpsFix());
        assertNull(c.getDistanceMeters());
        assertNull(c.getAccuracyMeters());
        assertNull(c.getFixAgeMs());
        assertNotNull(c.getDeviceEvent());
        assertTrue(t.isSessionTargetObserved()); // GPS를 몰라도 실제 관측은 GHOST 제외 사실이다
    }

    @Test
    public void afterStopOrAfter300s_notQualified() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 320_000; at += 20_000) strictFix(t, at);
        assertTrue(t.contextAt(300_000).isActiveQualifiedCandidate());
        assertFalse(t.contextAt(300_001).isActiveQualifiedCandidate());

        PhaseTimeline s = active();
        strictFix(s, 0);
        s.applyDeviceState(state(true, true, false, true, true, true), ns(10_000), BOOT);
        assertFalse(s.contextAt(10_000).isActiveQualifiedCandidate());
        assertTrue(s.contextAt(9_999).isActiveQualifiedCandidate());
    }

    @Test
    public void lateObservation_usesStateAtItsOwnTime() {
        PhaseTimeline t = active();
        strictFix(t, 0);
        t.applyDeviceState(state(true, true, true, true, false, true), ns(20_000), BOOT);
        ObservationContext c = t.recordTargetObservation(ns(15_000), BOOT); // 20초 이후에 처리됐지만 15초 관측
        assertTrue(c.getDeviceEvent().getState().isLocationServiceEnabled());
        assertTrue(c.isActiveQualifiedCandidate());
    }

    @Test
    public void phaseClock_offsetsAndAnchor() {
        ServerTimeReference ref = new ServerTimeReference(ANCHOR_AT_MS - 2_000, ANCHOR_NS - 2_000_000_000L, BOOT);
        PhaseClock c = PhaseClock.start(Phase.ACTIVE, ANCHOR_NS, BOOT, ref);
        assertEquals(ANCHOR_AT_MS, c.getPhaseAnchorAtEpochMs()); // serverNow + 응답 뒤 2초 경과
        assertEquals(Long.valueOf(1_234), c.offsetMs(ANCHOR_NS + 1_234_999_999L, BOOT)); // 내림
        assertNull(c.offsetMs(ANCHOR_NS - 1, BOOT));
        assertNull(c.offsetMs(ANCHOR_NS, "boot-2"));
    }

    @Test(expected = IllegalStateException.class)
    public void phaseClock_untrustedReference_throws() {
        ServerTimeReference ref = new ServerTimeReference(ANCHOR_AT_MS, ANCHOR_NS, "boot-0");
        PhaseClock.start(Phase.ACTIVE, ANCHOR_NS, BOOT, ref);
    }
}
