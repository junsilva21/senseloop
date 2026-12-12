package com.senseloop.core.session.store;

import org.junit.Before;
import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.fail;

/**
 * CompletionEvidenceStore 구현이 지켜야 할 규약 시험. 메모리 구현과 Android SQLite 구현이 같은 시험을 통과해야 한다.
 * 하위 클래스는 저장소를 만들고(newStore), "앱 재실행"처럼 같은 저장 위치를 새로 연다(reopen).
 */
public abstract class CompletionEvidenceStoreContract {

    protected abstract CompletionEvidenceStore newStore();

    /** 같은 저장 위치를 새 객체로 다시 연다. 메모리 구현은 같은 객체를 돌려줘도 된다. */
    protected abstract CompletionEvidenceStore reopen();

    private CompletionEvidenceStore store;

    static final String SEALED = "{\"sessionId\":\"s1\",\"note\":\"봉인·\\\"원본\\\"\"}";
    static final String SUBMISSION = "{\"sessionId\":\"s1\",\"evidencePersistedOffsetMs\":61234}";

    @Before
    public void createStore() {
        store = newStore();
    }

    @Test
    public void missingSession_loadsNull() {
        assertNull(store.load("none"));
    }

    @Test
    public void sealedThenFrozen_survivesReopen() {
        store.saveSealed("s1", SEALED);
        StoredCompletion sealed = reopen().load("s1");
        assertEquals(StoredCompletion.State.SEALED, sealed.getState());
        assertEquals(SEALED, sealed.getSealedJson());
        assertNull(sealed.getSubmissionJson());
        assertNull(sealed.getEvidencePersistedOffsetMs());

        store.saveFrozen("s1", SUBMISSION, 61_234L);
        StoredCompletion frozen = reopen().load("s1");
        assertEquals(StoredCompletion.State.FROZEN, frozen.getState());
        assertEquals(SEALED, frozen.getSealedJson());
        assertEquals(SUBMISSION, frozen.getSubmissionJson());
        assertEquals(Long.valueOf(61_234L), frozen.getEvidencePersistedOffsetMs());
    }

    @Test
    public void sealedThenLate_survivesReopen() {
        store.saveSealed("s1", SEALED);
        store.markLate("s1", 300_001L);
        StoredCompletion late = reopen().load("s1");
        assertEquals(StoredCompletion.State.LATE, late.getState());
        assertEquals(SEALED, late.getSealedJson());
        assertNull(late.getSubmissionJson());
        assertEquals(Long.valueOf(300_001L), late.getEvidencePersistedOffsetMs());
    }

    @Test
    public void saveSealed_rejectsSecondRecordForSameSession() {
        store.saveSealed("s1", SEALED);
        try {
            store.saveSealed("s1", "{\"other\":1}");
            fail("한 세션에 기록은 하나다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertEquals(SEALED, reopen().load("s1").getSealedJson());
    }

    @Test
    public void frozenRecord_isNeverOverwritten() {
        store.saveSealed("s1", SEALED);
        store.saveFrozen("s1", SUBMISSION, 61_234L);
        try {
            store.saveFrozen("s1", "{\"changed\":1}", 99L);
            fail("FROZEN을 다시 쓰면 안 된다");
        } catch (IllegalStateException expected) {
            // 규약 2: SEALED → FROZEN 한 번
        }
        try {
            store.markLate("s1", 300_001L);
            fail("FROZEN을 LATE로 바꾸면 안 된다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        StoredCompletion r = reopen().load("s1");
        assertEquals(StoredCompletion.State.FROZEN, r.getState());
        assertEquals(SUBMISSION, r.getSubmissionJson());
        assertEquals(Long.valueOf(61_234L), r.getEvidencePersistedOffsetMs());
    }

    @Test
    public void lateRecord_cannotBecomeFrozen() {
        store.saveSealed("s1", SEALED);
        store.markLate("s1", 300_001L);
        try {
            store.saveFrozen("s1", SUBMISSION, 61_234L);
            fail("LATE를 정시 근거로 바꾸면 안 된다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertEquals(StoredCompletion.State.LATE, reopen().load("s1").getState());
    }

    @Test
    public void finishingWithoutSealed_isRejected() {
        try {
            store.saveFrozen("s1", SUBMISSION, 61_234L);
            fail("SEALED 없이 FROZEN 불가");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        try {
            store.markLate("s1", 300_001L);
            fail("SEALED 없이 LATE 불가");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertNull(reopen().load("s1"));
    }

    @Test
    public void sessions_areIndependent() {
        store.saveSealed("s1", SEALED);
        store.saveSealed("s2", "{\"sessionId\":\"s2\"}");
        store.saveFrozen("s2", "{\"s2\":true}", 10L);
        assertEquals(StoredCompletion.State.SEALED, reopen().load("s1").getState());
        assertEquals(StoredCompletion.State.FROZEN, reopen().load("s2").getState());
    }
}
