package com.senseloop.core.session.queue;

import com.senseloop.core.session.Phase;
import org.junit.Before;
import org.junit.Test;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import static org.junit.Assert.*;

/**
 * 관측 A 큐의 전송 시점·응답 처리·재시도·7일·재실행 (F3 FR-92~95, TC-105~107·115~117, API v1.3 §5).
 * 사건 JSON은 짧은 가짜 문자열을 쓴다. 실제 사건 JSON은 session.ObservationQueueJsonTest에서 확인한다.
 */
public class ObservationQueueTest {

    static final String S = "s1";
    /** 2026-11-22T06:00:00Z */
    static final long T0 = 1_795_327_200_000L;
    static final long DAY = 24L * 60 * 60 * 1000;

    static final class FakeClock implements ObservationQueue.Clock {
        long elapsed = 0;
        Long epoch = T0;

        @Override public long nowElapsedMs() { return elapsed; }
        @Override public Long nowTrustedEpochMs() { return epoch; }

        void at(long ms) {
            epoch = epoch == null ? null : epoch + (ms - elapsed);
            elapsed = ms;
        }
    }

    FakeClock clock;
    ObservationQueueStore store;
    ObservationQueue q;

    /** 시험에 쓸 저장소. Android SQLite 구현을 같은 시험으로 확인할 때 하위 클래스가 바꾼다. */
    protected ObservationQueueStore newStore() {
        return new InMemoryObservationQueueStore();
    }

    @Before
    public void setUp() {
        clock = new FakeClock();
        store = newStore();
        q = new ObservationQueue(store, clock);
    }

    static String json(String id) { return "{\"eventId\":\"" + id + "\"}"; }

    QueuedObservation active(String id, boolean qualified) {
        return q.enqueue(S, id, Phase.ACTIVE, qualified, T0 + clock.elapsed, json(id));
    }

    QueuedObservation pending(String id) {
        return q.enqueue(S, id, Phase.GPS_PENDING, false, T0 + clock.elapsed, json(id));
    }

    static List<EventResult> stored(ObservationBatch b) {
        List<EventResult> out = new ArrayList<EventResult>();
        for (String id : b.getEventIds()) out.add(new EventResult(id, EventResult.STORED, null, "ACTIVE_QUALIFIED"));
        return out;
    }

    QueuedObservation entry(String id) {
        for (QueuedObservation e : q.entries(S)) if (e.getEventId().equals(id)) return e;
        throw new AssertionError(id);
    }

    // ---------------------------------------------------------------- 전송 시점 (FR-93, TC-105)

    @Test
    public void firstQualifiedActiveObservation_isSentImmediately() {
        active("e1", true);
        ObservationBatch b = q.poll();
        assertNotNull(b);
        assertEquals(Collections.singletonList("e1"), b.getEventIds());
        assertEquals(S, b.getSessionId());
        assertEquals("{\"events\":[" + json("e1") + "]}", b.getRequestJson());
    }

    @Test
    public void followUpObservation_waitsUpTo10s_exactBoundary() {
        active("e1", false); // 비적격 관측은 즉시 대상이 아니다
        assertNull(q.poll());
        assertEquals(Long.valueOf(10_000), q.nextWakeElapsedMs());
        clock.at(9_999);
        assertNull(q.poll());
        clock.at(10_000);
        ObservationBatch b = q.poll();
        assertNotNull(b);
        assertEquals(Collections.singletonList("e1"), b.getEventIds());
    }

    @Test
    public void laterEvents_doNotPushBatchDeadline() {
        pending("p1");
        clock.at(8_000);
        pending("p2");
        clock.at(9_999);
        pending("p3");
        assertEquals(Long.valueOf(10_000), q.nextWakeElapsedMs());
        clock.at(10_000);
        ObservationBatch b = q.poll();
        assertEquals(Arrays.asList("p1", "p2", "p3"), b.getEventIds());
    }

    @Test
    public void secondQualifiedObservation_joinsBatchWindow() {
        active("e1", true);
        ObservationBatch b1 = q.poll();
        q.onResults(b1, stored(b1));
        clock.at(20_000);
        active("e2", true);
        assertNull(q.poll());
        clock.at(30_000);
        assertEquals(Collections.singletonList("e2"), q.poll().getEventIds());
    }

    @Test
    public void immediateSend_carriesWaitingEventsAlong() {
        pending("p1");
        clock.at(3_000);
        active("e1", true);
        ObservationBatch b = q.poll();
        assertEquals(Arrays.asList("p1", "e1"), b.getEventIds());
    }

    @Test
    public void nothingQueued_noEmptyBatch() {
        assertNull(q.poll());
        assertNull(q.nextWakeElapsedMs());
        clock.at(60_000);
        assertNull(q.poll());
    }

    @Test
    public void onlyOneRequestInFlight() {
        active("e1", true);
        ObservationBatch b = q.poll();
        assertNotNull(b);
        assertNull(q.poll());
        assertNull(q.nextWakeElapsedMs());
        clock.at(3_000);
        pending("p1"); // 날아가는 중인 e1은 새 기한의 기준이 아니다
        assertNull(q.poll());
        q.onResults(b, stored(b));
        assertEquals(Long.valueOf(13_000), q.nextWakeElapsedMs());
    }

    @Test
    public void batchIsCappedAtMax() {
        for (int i = 0; i < ObservationQueue.MAX_BATCH_EVENTS + 3; i++) pending("p" + i);
        clock.at(10_000);
        ObservationBatch b = q.poll();
        assertEquals(ObservationQueue.MAX_BATCH_EVENTS, b.size());
        q.onResults(b, stored(b));
        assertEquals(3, q.poll().size());
    }

    @Test
    public void eventLeftOutByCap_keepsFirstWaitingDeadline() {
        for (int i = 0; i < ObservationQueue.MAX_BATCH_EVENTS; i++) pending("p" + i);
        clock.at(8_000);
        pending("late"); // 기한은 처음 사건의 10,000을 따른다(18,000이 아니다)
        clock.at(10_000);
        ObservationBatch b = q.poll();
        assertFalse(b.getEventIds().contains("late"));
        q.onResults(b, stored(b));
        assertEquals(Collections.singletonList("late"), q.poll().getEventIds());
    }

    // ---------------------------------------------------------------- 응답 처리 (§5 Core의 큐 처리, TC-106·117)

    @Test
    public void storedAndReplayed_areConfirmed_withQualification() {
        pending("p1");
        pending("p2");
        clock.at(10_000);
        ObservationBatch b = q.poll();
        q.onResults(b, Arrays.asList(
                new EventResult("p1", EventResult.STORED, null, "PRE_ACTIVE_GHOST_EXCLUSION"),
                new EventResult("p2", EventResult.REPLAYED, null, "PRE_ACTIVE_GHOST_EXCLUSION")));
        assertEquals(QueuedObservation.State.CONFIRMED, entry("p1").getState());
        assertEquals(QueuedObservation.State.CONFIRMED, entry("p2").getState());
        assertEquals("REPLAYED", entry("p2").getServerStatus());
        assertEquals("PRE_ACTIVE_GHOST_EXCLUSION", entry("p1").getQualification());
        assertTrue(q.isSettled(S));
        clock.at(1_000_000);
        assertNull(q.poll());
    }

    @Test
    public void rejectedAndConflict_endAutoResend_keepReason() {
        pending("p1");
        pending("p2");
        pending("p3");
        clock.at(10_000);
        ObservationBatch b = q.poll();
        q.onResults(b, Arrays.asList(
                new EventResult("p1", EventResult.REJECTED, "TARGET_MISMATCH", "UNQUALIFIED"),
                new EventResult("p2", EventResult.CONFLICT, "IDEMPOTENCY_CONFLICT", null),
                new EventResult("p3", EventResult.STORED, null, "SESSION_ONLY")));
        assertEquals(QueuedObservation.State.REJECTED, entry("p1").getState());
        assertEquals("TARGET_MISMATCH", entry("p1").getReasonCode());
        assertEquals(QueuedObservation.State.CONFLICT, entry("p2").getState());
        assertEquals("IDEMPOTENCY_CONFLICT", entry("p2").getReasonCode());
        assertEquals(json("p1"), entry("p1").getEventJson()); // 원본 보존
        assertTrue(q.isSettled(S));
        clock.at(1_000_000);
        assertNull(q.poll());
    }

    @Test
    public void eventMissingFromResults_orUnknownStatus_isRetriedWithSameBody() {
        pending("p1");
        pending("p2");
        clock.at(10_000);
        ObservationBatch b = q.poll();
        q.onResults(b, Arrays.asList(
                new EventResult("p1", "SOMETHING_NEW", null, null),
                new EventResult("zz", EventResult.STORED, null, null))); // 배치에 없는 eventId는 무시
        assertEquals(1, entry("p1").getFailedAttempts());
        assertEquals(1, entry("p2").getFailedAttempts());
        clock.at(15_000);
        ObservationBatch retry = q.poll();
        assertEquals(b.getRequestJson(), retry.getRequestJson()); // 같은 eventId·같은 본문
    }

    @Test(expected = IllegalStateException.class)
    public void responseForUnknownBatch_isRejected() {
        active("e1", true);
        ObservationBatch b = q.poll();
        q.onResults(b, stored(b));
        q.onResults(b, stored(b)); // 이미 처리한 배치
    }

    // ---------------------------------------------------------------- 재시도 (§5, 통합 FR-F15)

    @Test
    public void transportFailure_backoff_5s_30s_2m_5m_then5m() {
        active("e1", true);
        long t = 0;
        long[] delays = {5_000, 30_000, 120_000, 300_000, 300_000, 300_000};
        for (int i = 0; i < delays.length; i++) {
            ObservationBatch b = q.poll();
            assertNotNull("시도 " + i, b);
            q.onTransportFailure(b);
            assertEquals(i + 1, entry("e1").getFailedAttempts());
            assertEquals(Long.valueOf(t + delays[i]), q.nextWakeElapsedMs());
            clock.at(t + delays[i] - 1);
            assertNull(q.poll());
            t += delays[i];
            clock.at(t);
        }
        assertNotNull(q.poll());
    }

    @Test
    public void serverErrorsAndThrottling_areRetried() {
        for (int status : new int[]{500, 503, 408, 429}) {
            setUp();
            active("e1", true);
            q.onHttpError(q.poll(), status);
            assertEquals("HTTP " + status, 1, entry("e1").getFailedAttempts());
            assertEquals(QueuedObservation.State.PENDING, entry("e1").getState());
            assertEquals(Long.valueOf(5_000), q.nextWakeElapsedMs());
        }
    }

    @Test
    public void notYetDueRetry_isNotPulledIntoImmediateBatch() {
        pending("p1");
        clock.at(10_000);
        q.onTransportFailure(q.poll()); // p1은 15,000에 다시
        clock.at(11_000);
        active("e1", true);
        ObservationBatch b = q.poll();
        assertEquals(Collections.singletonList("e1"), b.getEventIds());
        q.onResults(b, stored(b));
        clock.at(15_000);
        assertEquals(Collections.singletonList("p1"), q.poll().getEventIds());
    }

    // ---------------------------------------------------------------- HTTP 오류 (Core 결정)

    @Test
    public void http422_multiEventBatch_isSplit_thenSingle422IsInvalid() {
        pending("p1");
        pending("p2");
        clock.at(10_000);
        q.onHttpError(q.poll(), 422);
        assertEquals(0, entry("p1").getFailedAttempts());

        ObservationBatch one = q.poll();
        assertEquals(Collections.singletonList("p1"), one.getEventIds());
        q.onHttpError(one, 422);
        assertEquals(QueuedObservation.State.INVALID, entry("p1").getState());
        assertEquals("HTTP_422", entry("p1").getReasonCode());

        ObservationBatch two = q.poll();
        assertEquals(Collections.singletonList("p2"), two.getEventIds());
        q.onResults(two, stored(two));
        assertEquals(QueuedObservation.State.CONFIRMED, entry("p2").getState());
    }

    @Test
    public void authOrOwnershipErrors_holdSession_untilResume() {
        for (int status : new int[]{401, 403, 404, 400}) {
            setUp();
            active("e1", true);
            q.onHttpError(q.poll(), status);
            assertEquals(Integer.valueOf(status), q.heldStatus(S));
            assertEquals(QueuedObservation.State.PENDING, entry("e1").getState());
            assertEquals(0, entry("e1").getFailedAttempts());
            clock.at(1_000_000);
            assertNull(q.poll());
            assertNull(q.nextWakeElapsedMs());
            q.resume(S);
            assertNull(q.heldStatus(S));
            assertEquals(Collections.singletonList("e1"), q.poll().getEventIds());
        }
    }

    @Test
    public void heldSession_doesNotBlockOtherSession() {
        active("e1", true);
        q.onHttpError(q.poll(), 401);
        q.enqueue("s2", "x1", Phase.ACTIVE, true, T0, json("x1"));
        ObservationBatch b = q.poll();
        assertEquals("s2", b.getSessionId());
    }

    // ---------------------------------------------------------------- 7일 (§5, TC-107)

    @Test
    public void sevenDays_exactBoundaryStillSent_oneMsLaterExpired() {
        q.enqueue(S, "old", Phase.ACTIVE, false, T0 - 7 * DAY, json("old"));
        q.enqueue(S, "older", Phase.ACTIVE, false, T0 - 7 * DAY - 1, json("older"));
        clock.at(10_000);
        clock.epoch = T0; // 원관측 + 7일 정확 경계
        ObservationBatch b = q.poll();
        assertEquals(Collections.singletonList("old"), b.getEventIds());
        assertEquals(QueuedObservation.State.EXPIRED, entry("older").getState());
    }

    @Test
    public void untrustedServerTime_holdsSending() {
        active("e1", true);
        clock.epoch = null;
        assertNull(q.poll());
        assertEquals(QueuedObservation.State.PENDING, entry("e1").getState());
        clock.epoch = T0;
        assertNotNull(q.poll());
    }

    // ---------------------------------------------------------------- 재실행 (FR-95, TC-107)

    @Test
    public void restart_resendsPendingWithOriginalKey_keepsFinalStates() {
        pending("p1");
        active("e1", true);
        ObservationBatch b = q.poll();
        q.onResults(b, Arrays.asList(new EventResult("p1", EventResult.STORED, null, null)));
        // p1 확인, e1은 응답에 없어 실패 1회
        clock.elapsed = 500; // 재부팅 뒤 단조 시계는 새로 시작한다
        ObservationQueue restarted = new ObservationQueue(store, clock);
        ObservationBatch again = restarted.poll();
        assertEquals(Collections.singletonList("e1"), again.getEventIds());
        assertEquals("{\"events\":[" + json("e1") + "]}", again.getRequestJson());
        restarted.onTransportFailure(again);
        // 시도 횟수가 이어진다: 두 번째 실패이므로 30초 뒤
        assertEquals(Long.valueOf(500 + 30_000), restarted.nextWakeElapsedMs());

        QueuedObservation added = restarted.enqueue(S, "e2", Phase.ACTIVE, false, T0, json("e2"));
        assertTrue(added.getSeq() > 1);
        try {
            restarted.enqueue(S, "e1", Phase.ACTIVE, true, T0, json("e1"));
            fail("재실행 뒤에도 같은 eventId는 거절한다");
        } catch (IllegalArgumentException expected) {
        }
    }

    @Test
    public void restart_whileInFlight_entryIsSentAgain() {
        active("e1", true);
        assertNotNull(q.poll()); // 응답 전에 앱이 끝남
        ObservationQueue restarted = new ObservationQueue(store, clock);
        assertEquals(Collections.singletonList("e1"), restarted.poll().getEventIds());
    }

    // ---------------------------------------------------------------- 조회·입력 검사

    @Test
    public void pendingPhaseEventIds_inQueueOrder_regardlessOfServerResult() {
        pending("p1");
        active("e1", true);
        pending("p2");
        ObservationBatch b = q.poll();
        q.onResults(b, Arrays.asList(new EventResult("p1", EventResult.REJECTED, "X", null)));
        assertEquals(Arrays.asList("p1", "p2"), q.pendingPhaseEventIds(S));
        assertEquals(Collections.<String>emptyList(), q.pendingPhaseEventIds("other"));
    }

    @Test(expected = IllegalArgumentException.class)
    public void duplicateEventId_isRejected() {
        pending("p1");
        pending("p1");
    }

    @Test(expected = IllegalArgumentException.class)
    public void pendingPhaseObservation_cannotBeQualifiedCandidate() {
        q.enqueue(S, "p1", Phase.GPS_PENDING, true, T0, json("p1"));
    }

    @Test
    public void duplicateEventIdAcrossSessions_isAllowed() {
        q.enqueue("s1", "e1", Phase.ACTIVE, true, T0, json("e1"));
        q.enqueue("s2", "e1", Phase.ACTIVE, true, T0, json("e1"));
        assertEquals(1, q.entries("s1").size());
        assertEquals(1, q.entries("s2").size());
    }
}
