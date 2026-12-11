package com.senseloop.core.integration;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.integration.SessionStageMapper.Stage;
import com.senseloop.core.integration.SessionStageMapper.Storage;

import org.junit.Test;

import java.util.Arrays;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/** 시작 requestId 재사용, 미확인 원세션 목록, SessionView → UI 단계·저장 경계, RFC 3339 해석. */
public class CoreIntegrationLogicTest {

    // ---------------------------------------------------------------- 시작 requestId (§4 원세션 복구, F3 TC-07)

    @Test
    public void startRequest_isStoredBeforeSendAndReusedAfterUnknownOutcome() {
        InMemoryKeyValueStore kv = new InMemoryKeyValueStore();
        PendingStartRegistry reg = new PendingStartRegistry(kv);
        StartAttemptRequest first = reg.prepare("sensor 07", "uuid-1", "ghost-core-v1");
        assertEquals("uuid-1", first.requestId);

        // 앱이 꺼졌다 켜져도 같은 요청이 남는다
        PendingStartRegistry again = new PendingStartRegistry(kv);
        reg.onResult(first, ApiResult.transportFailure());
        StartAttemptRequest retry = again.prepare("sensor 07", "uuid-2", "ghost-core-v1");
        assertEquals("응답 유실 뒤에는 UI가 준 새 UUID 대신 원 requestId", first, retry);

        again.onResult(retry, ApiResult.httpError(503, null, null));
        assertEquals(first, again.pending());
        again.onResult(retry, ApiResult.success(201, new Object()));
        assertNull(again.pending());
        assertEquals("uuid-3", again.prepare("sensor 07", "uuid-3", "ghost-core-v1").requestId);
    }

    @Test
    public void pendingStartForOtherSensor_isResolvedFirst() {
        InMemoryKeyValueStore store = new InMemoryKeyValueStore();
        PendingStartRegistry reg = new PendingStartRegistry(store);
        StartAttemptRequest old = reg.prepare("sensor 07", "uuid-1", "ghost-core-v1", "list-1");
        reg.onResult(old, ApiResult.httpError(408, null, null));
        StartAttemptRequest next = new PendingStartRegistry(store)
                .prepare("sensor 15", "uuid-2", "ghost-core-v1", "list-2");
        assertEquals("다른 센서를 눌러도 결과를 모르는 옛 요청을 먼저 같은 본문으로 보낸다", old, next);
        assertEquals("list-1", next.listId);
    }

    @Test
    public void definitiveErrorsClear_authErrorsKeep() {
        PendingStartRegistry reg = new PendingStartRegistry(new InMemoryKeyValueStore());
        StartAttemptRequest r = reg.prepare("sensor 07", "uuid-1", "ghost-core-v1");
        reg.onResult(r, ApiResult.httpError(401, "AUTH_REQUIRED", null));
        assertEquals(r, reg.pending());
        reg.onResult(r, ApiResult.httpError(409, "MISSION_COOLDOWN", null));
        assertNull(reg.pending());

        StartAttemptRequest s = reg.prepare("sensor 07", "uuid-2", "ghost-core-v1");
        reg.onResult(new StartAttemptRequest("sensor 07", "other", "ghost-core-v1"), ApiResult.success(201, null));
        assertEquals("다른 요청의 결과로 지우지 않는다", s, reg.pending());
    }

    @Test
    public void apiResultOutcomeUnknown() {
        assertTrue(ApiResult.transportFailure().isOutcomeUnknown());
        assertTrue(ApiResult.httpError(500, null, null).isOutcomeUnknown());
        assertTrue(ApiResult.httpError(429, null, null).isOutcomeUnknown());
        assertFalse(ApiResult.httpError(409, "X", null).isOutcomeUnknown());
        assertFalse(ApiResult.success(200, null).isOutcomeUnknown());
        try {
            ApiResult.success(409, null);
            fail();
        } catch (IllegalArgumentException expected) { }
    }

    // ---------------------------------------------------------------- 미확인 원세션 목록 (§4, BT-02)

    @Test
    public void originalSessions_queryLocalIdsEvenWhenServerHasNoActiveSession() {
        InMemoryKeyValueStore kv = new InMemoryKeyValueStore();
        OriginalSessionRegistry reg = new OriginalSessionRegistry(kv);
        reg.add("s1");
        reg.add("s2");
        reg.add("s1");
        assertEquals(Arrays.asList("s1", "s2"), reg.sessionsToQuery(null));
        assertEquals(Arrays.asList("s1", "s2", "s3"), new OriginalSessionRegistry(kv).sessionsToQuery("s3"));
        assertEquals(Arrays.asList("s1", "s2"), reg.sessionsToQuery("s2"));
        reg.remove("s1");
        assertEquals(Arrays.asList("s2"), reg.list());
        reg.remove("s2");
        assertNull(kv.get(OriginalSessionRegistry.KEY));
    }

    // ---------------------------------------------------------------- SessionView → UI (§2, §6)

    static SessionViewDto view(String status) {
        SessionViewDto v = new SessionViewDto();
        v.sessionId = "s1";
        v.status = status;
        return v;
    }

    @Test
    public void stageMapping() {
        assertEquals(Stage.GPS_PENDING, SessionStageMapper.stageOf(view("GPS_PENDING")));
        assertEquals(Stage.EXPIRED, SessionStageMapper.stageOf(view("EXPIRED")));
        assertNull("서버 status가 아닌 값", SessionStageMapper.stageOf(view("RECEIVING")));
        assertNull(SessionStageMapper.stageOf(view("SOMETHING_NEW")));
        assertNull(SessionStageMapper.stageOf(null));

        SessionViewDto receiving = view("SUBMISSION_GRACE");
        receiving.processingPhase = "RECEIVING";
        receiving.receivedAt = "2026-11-22T06:10:00Z";
        assertEquals(Stage.RECEIVING, SessionStageMapper.stageOf(receiving));
        assertEquals(Storage.UNKNOWN, SessionStageMapper.storageOf(receiving, false));

        SessionViewDto reconcile = view("COMPLETION_PENDING");
        reconcile.reasonCode = "OBSERVATION_RECONCILIATION_PENDING";
        assertEquals(Stage.OBSERVATION_RECONCILIATION_PENDING, SessionStageMapper.stageOf(reconcile));
        assertEquals(Storage.CONFIRMED_STORED, SessionStageMapper.storageOf(reconcile, false));
    }

    @Test
    public void storageBoundary_isThreeValued() {
        SessionViewDto active = view("ACTIVE");
        assertSame(Storage.CONFIRMED_NOT_STORED, SessionStageMapper.storageOf(active, false));
        assertSame("보낸 제출의 결과를 모르면 취소를 막는다", Storage.UNKNOWN, SessionStageMapper.storageOf(active, true));
        SessionViewDto received = view("ACTIVE");
        received.receivedAt = "2026-11-22T06:01:00Z";
        assertSame(Storage.UNKNOWN, SessionStageMapper.storageOf(received, false));
        SessionViewDto stored = view("ACTIVE");
        stored.storedAt = "2026-11-22T06:01:01Z";
        assertSame(Storage.CONFIRMED_STORED, SessionStageMapper.storageOf(stored, false));
        assertSame(Storage.CONFIRMED_STORED, SessionStageMapper.storageOf(view("REWARD_PENDING"), false));
        assertSame(Storage.UNKNOWN, SessionStageMapper.storageOf(view("FAILED"), false));
    }

    @Test
    public void firstSubmissionAllowedOnlyBeforeReceipt() {
        assertTrue(SessionStageMapper.acceptsFirstSubmission(view("SUBMISSION_GRACE")));
        assertTrue(SessionStageMapper.acceptsFirstSubmission(view("ACTIVE")));
        // Core 전용 단계 이름은 서버 status가 아니다(API §2). 서버가 이 값을 보내도 화면 단계로 쓰지 않는다.
        assertNull(SessionStageMapper.stageOf(view("HP_ZERO_VERIFYING")));
        assertNull(SessionStageMapper.stageOf(view("EVIDENCE_SUBMITTING")));
        assertFalse(SessionStageMapper.acceptsFirstSubmission(view("HP_ZERO_VERIFYING")));
        assertFalse(SessionStageMapper.acceptsFirstSubmission(view("GPS_PENDING")));
        assertFalse(SessionStageMapper.acceptsFirstSubmission(view("COMPLETION_PENDING")));
        assertFalse(SessionStageMapper.acceptsFirstSubmission(view("EXPIRED")));
        SessionViewDto received = view("SUBMISSION_GRACE");
        received.receivedAt = "2026-11-22T06:10:00Z";
        assertFalse(SessionStageMapper.acceptsFirstSubmission(received));
        assertTrue(SessionStageMapper.isTerminal(Stage.CANCELLED));
        assertFalse(SessionStageMapper.isTerminal(Stage.REWARD_PENDING));
    }

    // ---------------------------------------------------------------- RFC 3339

    @Test
    public void rfc3339() {
        assertEquals(Long.valueOf(1_795_327_200_000L), Rfc3339.parseEpochMs("2026-11-22T06:00:00Z"));
        assertEquals(Long.valueOf(1_795_327_229_000L), Rfc3339.parseEpochMs("2026-11-22T06:00:29Z"));
        assertEquals(Long.valueOf(1_795_327_200_250L), Rfc3339.parseEpochMs("2026-11-22T15:00:00.250+09:00"));
        assertEquals(Long.valueOf(1_795_327_200_123L), Rfc3339.parseEpochMs("2026-11-22T06:00:00.123456Z"));
        assertEquals(Long.valueOf(0L), Rfc3339.parseEpochMs("1970-01-01T00:00:00Z"));
        assertEquals(Long.valueOf(951_782_400_000L), Rfc3339.parseEpochMs("2000-02-29T00:00:00Z"));
        assertNull(Rfc3339.parseEpochMs(null));
        for (String bad : new String[]{"2026-11-22 06:00:00Z", "2026-11-22T06:00:00", "2026-13-01T00:00:00Z",
                "2026-11-22T06:00:00+0900", "2026-11-22T06:00:00.Z"}) {
            try {
                Rfc3339.parseEpochMs(bad);
                fail(bad);
            } catch (IllegalArgumentException expected) { }
        }
    }
}
