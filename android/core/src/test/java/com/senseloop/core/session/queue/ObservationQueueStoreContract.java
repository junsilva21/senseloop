package com.senseloop.core.session.queue;

import com.senseloop.core.session.Phase;

import org.junit.Before;
import org.junit.Test;

import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * ObservationQueueStore 구현이 지켜야 할 규약 시험. 메모리 구현과 Android SQLite 구현이 같은 시험을 통과해야 한다.
 * 하위 클래스는 저장소를 만들고(newStore), "앱 재실행"처럼 같은 저장 위치를 새로 연다(reopen).
 */
public abstract class ObservationQueueStoreContract {

    protected abstract ObservationQueueStore newStore();

    /** 같은 저장 위치를 새 객체로 다시 연다. 메모리 구현은 같은 객체를 돌려줘도 된다. */
    protected abstract ObservationQueueStore reopen();

    private ObservationQueueStore store;

    @Before
    public void createStore() {
        store = newStore();
    }

    static QueuedObservation entry(String session, String event, long seq) {
        return new QueuedObservation(session, event, seq, Phase.ACTIVE, true, 1_700_000_000_123L + seq,
                "{\"eventId\":\"" + event + "\",\"note\":\"한글·\\\"따옴표\\\"\"}",
                QueuedObservation.State.PENDING, 0, null, null, null);
    }

    @Test
    public void insertedEntries_surviveReopenWithAllFields() {
        QueuedObservation a = entry("s1", "e1", 0);
        QueuedObservation b = new QueuedObservation("s1", "e2", 1, Phase.GPS_PENDING, false, 1_700_000_000_999L,
                "{\"eventId\":\"e2\"}", QueuedObservation.State.PENDING, 0, null, null, null);
        store.insert(a);
        store.insert(b);

        List<QueuedObservation> all = reopen().loadAll();
        assertEquals(2, all.size());
        QueuedObservation ra = find(all, "e1");
        QueuedObservation rb = find(all, "e2");
        assertSame(a, ra);
        assertSame(b, rb);
    }

    @Test
    public void update_changesOnlyStatusFieldsAndSurvivesReopen() {
        QueuedObservation a = entry("s1", "e1", 0);
        store.insert(a);
        QueuedObservation failed = a.withFailure().withFailure();
        store.update(failed);
        QueuedObservation done = failed.withFinal(QueuedObservation.State.CONFIRMED, "STORED", null, "ACTIVE_QUALIFIED");
        store.update(done);

        QueuedObservation r = find(reopen().loadAll(), "e1");
        assertSame(done, r);
        assertEquals(2, r.getFailedAttempts());
        assertEquals("STORED", r.getServerStatus());
        assertNull(r.getReasonCode());
    }

    @Test
    public void insert_rejectsSameKey() {
        store.insert(entry("s1", "e1", 0));
        try {
            store.insert(entry("s1", "e1", 5));
            fail("같은 (sessionId, eventId)는 두 번 넣을 수 없다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertEquals(0, find(reopen().loadAll(), "e1").getSeq());
    }

    @Test
    public void sameEventIdInAnotherSession_isAnotherKey() {
        store.insert(entry("s1", "e1", 0));
        store.insert(entry("s2", "e1", 1));
        assertEquals(2, reopen().loadAll().size());
    }

    @Test
    public void update_rejectsMissingKey() {
        try {
            store.update(entry("s1", "missing", 0));
            fail("없는 키는 update할 수 없다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertTrue(reopen().loadAll().isEmpty());
    }

    @Test
    public void update_rejectsChangedBodyOrOriginalTime() {
        QueuedObservation a = entry("s1", "e1", 0);
        store.insert(a);
        QueuedObservation[] altered = {
                new QueuedObservation("s1", "e1", 0, Phase.ACTIVE, true, a.getObservedAtEpochMs(), "{\"other\":1}",
                        QueuedObservation.State.CONFIRMED, 0, "STORED", null, null),
                new QueuedObservation("s1", "e1", 0, Phase.ACTIVE, true, a.getObservedAtEpochMs() + 1, a.getEventJson(),
                        QueuedObservation.State.CONFIRMED, 0, "STORED", null, null),
                new QueuedObservation("s1", "e1", 9, Phase.ACTIVE, true, a.getObservedAtEpochMs(), a.getEventJson(),
                        QueuedObservation.State.CONFIRMED, 0, "STORED", null, null),
                new QueuedObservation("s1", "e1", 0, Phase.GPS_PENDING, false, a.getObservedAtEpochMs(),
                        a.getEventJson(), QueuedObservation.State.CONFIRMED, 0, "STORED", null, null),
        };
        for (QueuedObservation x : altered) {
            try {
                store.update(x);
                fail("사건 본문·원시각·seq·phase는 바꾸지 않는다");
            } catch (IllegalStateException expected) {
                // 규약 3
            }
        }
        QueuedObservation r = find(reopen().loadAll(), "e1");
        assertSame(a, r);
        assertFalse(r.getState().isFinal());
    }

    static QueuedObservation find(List<QueuedObservation> all, String eventId) {
        for (QueuedObservation e : all) if (e.getEventId().equals(eventId)) return e;
        throw new AssertionError("없음: " + eventId);
    }

    static void assertSame(QueuedObservation expected, QueuedObservation actual) {
        assertEquals(expected.getSessionId(), actual.getSessionId());
        assertEquals(expected.getEventId(), actual.getEventId());
        assertEquals(expected.getSeq(), actual.getSeq());
        assertEquals(expected.getPhase(), actual.getPhase());
        assertEquals(expected.isActiveQualifiedCandidate(), actual.isActiveQualifiedCandidate());
        assertEquals(expected.getObservedAtEpochMs(), actual.getObservedAtEpochMs());
        assertEquals(expected.getEventJson(), actual.getEventJson());
        assertEquals(expected.getState(), actual.getState());
        assertEquals(expected.getFailedAttempts(), actual.getFailedAttempts());
        assertEquals(expected.getServerStatus(), actual.getServerStatus());
        assertEquals(expected.getReasonCode(), actual.getReasonCode());
        assertEquals(expected.getQualification(), actual.getQualification());
    }
}
