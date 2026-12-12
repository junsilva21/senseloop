package com.senseloop.core.integration;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.integration.SessionStageMapper.Stage;
import com.senseloop.core.integration.SessionStageMapper.Storage;
import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.CancelRequest;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.RewardDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.session.api.ResearchUploadDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.research.InMemoryResearchUploadStore;
import com.senseloop.core.research.ResearchApi;
import com.senseloop.core.research.ResearchResult;
import com.senseloop.core.research.ResearchUpload;
import com.senseloop.core.research.ResearchUploadQueue;
import com.senseloop.core.research.ResearchUploader;
import com.senseloop.core.session.queue.EventResult;
import com.senseloop.core.session.queue.InMemoryObservationQueueStore;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.queue.ObservationQueueStore;
import com.senseloop.core.session.queue.QueuedObservation;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.InMemoryCompletionEvidenceStore;

import org.junit.Before;
import org.junit.Test;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Deque;
import java.util.List;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;

/** CoreSessionController를 가짜 서버로 시험한다. 시나리오마다 서버 응답을 차례로 넣어 둔다. */
public class CoreSessionControllerTest {

    static final class FakeServer implements CoreServerApi {
        final Deque<ApiResult<GameStateDto>> game = new ArrayDeque<ApiResult<GameStateDto>>();
        final Deque<ApiResult<SessionViewDto>> start = new ArrayDeque<ApiResult<SessionViewDto>>();
        final Deque<ApiResult<SessionViewDto>> gps = new ArrayDeque<ApiResult<SessionViewDto>>();
        final Deque<ApiResult<SessionViewDto>> submit = new ArrayDeque<ApiResult<SessionViewDto>>();
        final Deque<ApiResult<SessionViewDto>> attempt = new ArrayDeque<ApiResult<SessionViewDto>>();
        final Deque<ApiResult<SessionViewDto>> cancel = new ArrayDeque<ApiResult<SessionViewDto>>();
        final Deque<ApiResult<SessionViewDto>> terminate = new ArrayDeque<ApiResult<SessionViewDto>>();
        final List<StartAttemptRequest> startCalls = new ArrayList<StartAttemptRequest>();
        final List<GpsAuthRequest> gpsCalls = new ArrayList<GpsAuthRequest>();
        final List<String> submitCalls = new ArrayList<String>();
        final List<String> attemptCalls = new ArrayList<String>();
        final List<CancelRequest> cancelCalls = new ArrayList<CancelRequest>();
        final List<String> terminateCalls = new ArrayList<String>();
        final List<String> observationCalls = new ArrayList<String>();

        static <T> ApiResult<T> next(Deque<ApiResult<T>> q) {
            return q.isEmpty() ? ApiResult.<T>transportFailure() : q.poll();
        }

        @Override public ApiResult<ResearchUploadDto> reportResearchUpload(
                String id, String reportId, ResearchUploadDto upload) {
            throw new AssertionError("Research reports use a separate executor");
        }

        @Override public ApiResult<GameStateDto> getGame() { return next(game); }
        @Override public ApiResult<SessionViewDto> startAttempt(StartAttemptRequest r) { startCalls.add(r); return next(start); }
        @Override public ApiResult<SessionViewDto> authenticateGps(String id, GpsAuthRequest r) { gpsCalls.add(r); return next(gps); }
        @Override public ApiResult<SessionViewDto> submitCompletion(String id, String json) { submitCalls.add(json); return next(submit); }
        @Override public ApiResult<SessionViewDto> getAttempt(String id) { attemptCalls.add(id); return next(attempt); }
        @Override public ApiResult<SessionViewDto> cancel(String id, CancelRequest r) { cancelCalls.add(r); return next(cancel); }
        @Override public ApiResult<SessionViewDto> terminate(String id, String json) { terminateCalls.add(json); return next(terminate); }

        @Override public ApiResult<List<EventResult>> postObservations(String sessionId, String json) {
            observationCalls.add(json);
            List<EventResult> out = new ArrayList<EventResult>();
            int i = 0;
            while ((i = json.indexOf("\"eventId\":\"", i)) >= 0) {
                int s = i + 11, e = json.indexOf('"', s);
                out.add(new EventResult(json.substring(s, e), EventResult.STORED, null, "ACTIVE_QUALIFIED"));
                i = e;
            }
            return ApiResult.success(200, out);
        }
    }

    static final class Recorded {
        final String sessionId;
        final Stage stage;
        final Storage storage;
        final boolean proof;
        final boolean live;

        Recorded(String sessionId, Stage stage, Storage storage, boolean proof, boolean live) {
            this.sessionId = sessionId;
            this.stage = stage;
            this.storage = storage;
            this.proof = proof;
            this.live = live;
        }
    }

    FieldSessionEngineTest.FakeClock clock;
    FakeServer server;
    InMemoryKeyValueStore kv;
    CompletionEvidenceStore evidence;
    ObservationQueue queue;
    final List<Recorded> sessions = new ArrayList<Recorded>();
    final List<String> startErrors = new ArrayList<String>();
    final List<Long> rewards = new ArrayList<Long>();
    FieldSessionEngine.Display lastDisplay;
    int fieldStarts, fieldStops, uuid;
    CoreSessionController controller;
    ServerTimeTracker tracker;

    /** 시험에 쓸 완료 근거 저장소. Android SQLite 구현을 같은 시험으로 확인할 때 하위 클래스가 바꾼다. */
    protected CompletionEvidenceStore newEvidenceStore() {
        return new InMemoryCompletionEvidenceStore();
    }

    /** 시험에 쓸 관측 큐 저장소. 바꾸는 이유는 newEvidenceStore와 같다. */
    protected ObservationQueueStore newQueueStore() {
        return new InMemoryObservationQueueStore();
    }

    @Before
    public void setUp() {
        clock = new FieldSessionEngineTest.FakeClock();
        server = new FakeServer();
        kv = new InMemoryKeyValueStore();
        evidence = newEvidenceStore();
        queue = new ObservationQueue(newQueueStore(), new ObservationQueue.Clock() {
            @Override public long nowElapsedMs() { return clock.nanos / 1_000_000L; }
            @Override public Long nowTrustedEpochMs() { return 1_795_327_200_000L; }
        });
        tracker = new ServerTimeTracker(clock);
        controller = newController();
    }

    CoreSessionController newController() {
        return newController(new Executor() {
            @Override public void execute(Runnable r) { r.run(); }
        });
    }

    /** 관측 전송을 바로 실행하지 않고 쌓아 두는 sender. runAll()을 불러야 HTTP 요청이 실제로 실행된다. */
    static final class HeldSender implements Executor {
        final List<Runnable> held = new ArrayList<Runnable>();
        @Override public void execute(Runnable r) { held.add(r); }
        void runAll() {
            List<Runnable> now = new ArrayList<Runnable>(held);
            held.clear();
            for (Runnable r : now) r.run();
        }
    }

    CoreSessionController newController(Executor observationSender) {
        return new CoreSessionController(server, new CoreSessionController.Sink() {
            @Override public void onSession(String id, Stage stage, Storage storage, boolean proof, String reason,
                                            SessionViewDto view, boolean live) {
                sessions.add(new Recorded(id, stage, storage, proof, live));
            }
            @Override public void onMiningDisplay(String id, FieldSessionEngine.Display d) { lastDisplay = d; }
            @Override public void onStartError(String code) { startErrors.add(code); }
            @Override public void onReward(SessionViewDto v, Long balance) { rewards.add(balance); }
        }, new CoreSessionController.FieldIo() {
            @Override public void startFieldInputs(SensorTarget t) { fieldStarts++; }
            @Override public void stopFieldInputs() { fieldStops++; }
            @Override public DeviceState currentDeviceState() { return DeviceState.allOk(); }
        }, new CoreSessionController.Ids() {
            @Override public String newUuid() { return "u" + (++uuid); }
        }, clock, CoreRules.defaults(), FieldSessionEngineTest.LAT_DIFF_METERS, queue, evidence, kv, tracker,
                observationSender);
    }

    static SessionViewDto view(String status) {
        SessionViewDto v = new SessionViewDto();
        v.sessionId = "s1";
        v.sensorId = "sensor 01";
        v.status = status;
        v.activeAt = "2026-11-22T06:00:00Z";
        v.serverNow = "2026-11-22T06:00:00Z";
        v.coreRuleVersion = CoreRules.DEFAULT_VERSION;
        return v;
    }

    Recorded last() { return sessions.get(sessions.size() - 1); }

    LocationSample fix(double distance) {
        return new LocationSample(FieldSessionEngineTest.LAT + distance, FieldSessionEngineTest.LON, 10,
                clock.nanos - 1_000_000_000L, null);
    }

    AdvertisementInput ad() {
        return AdvertisementInput.fromAdvertisingBytes(
                FieldSessionEngineTest.adBytes("demo-sensor", 560, 1950, 1_795_327_229L), "D8:3A:DD:00:00:01",
                -61, clock.nanos, 0L);
    }

    /** 시작 → GPS 인증 성공까지. */
    void startAndActivate() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        controller.onLocation(fix(35));
        server.gps.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
    }

    // ---------------------------------------------------------------- 시작

    @Test
    public void activeResponseWithoutActiveAt_stopsFieldInputsInsteadOfCrashing() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        controller.onLocation(fix(35));
        SessionViewDto active = view("ACTIVE");
        active.activeAt = null;
        server.gps.add(ApiResult.success(200, active));
        controller.tick();
        assertEquals(1, fieldStops);
        assertNull("현장 엔진을 내렸다", controller.getFieldSessionId());
        assertSame("세션은 서버 상태로 보여 준다", Stage.ACTIVE, last().stage);
        controller.tick(); // 엔진이 없어도 이어서 돈다
    }

    @Test
    public void startResponseLost_nextClickReusesRequestIdThenStartsField() {
        controller.startMission("sensor 01", "ui-1");
        assertEquals(Collections.<String>singletonList(null), startErrors);
        assertEquals(0, fieldStarts);

        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-2");
        assertEquals(2, server.startCalls.size());
        assertEquals("ui-1", server.startCalls.get(1).requestId);
        assertEquals(1, fieldStarts);
        assertSame(Stage.GPS_PENDING, last().stage);
        assertSame(Storage.CONFIRMED_NOT_STORED, last().storage);
        assertTrue("현장 입력을 켠 세션이다", last().live);
        assertEquals(Collections.singletonList("s1"), new OriginalSessionRegistry(kv).list());
        assertEquals("s1", controller.getFieldSessionId());
        clock.advanceMs(1_500);
        assertEquals("시작 응답 serverNow(05:59:50) + 1.5초", Long.valueOf(1_795_327_191_500L), tracker.nowEpochMs());
        clock.boot = "boot-2";
        assertNull("재부팅 뒤에는 추정하지 않는다", tracker.nowEpochMs());
    }

    @Test
    public void startRejected_showsErrorAndOccupiedTriggersRestore() {
        server.start.add(ApiResult.<SessionViewDto>httpError(409, "SESSION_ALREADY_OCCUPIED", "s0"));
        GameStateDto g = new GameStateDto();
        g.activeSessionId = "s0";
        g.serverNow = "2026-11-22T06:00:00Z";
        server.game.add(ApiResult.success(200, g));
        SessionViewDto s0 = view("ACTIVE");
        s0.sessionId = "s0";
        server.attempt.add(ApiResult.success(200, s0));
        controller.startMission("sensor 01", "ui-1");
        assertEquals(Collections.singletonList("SESSION_ALREADY_OCCUPIED"), startErrors);
        assertEquals(Collections.singletonList("s0"), server.attemptCalls);
        assertEquals("s0", last().sessionId);
        assertFalse("복원 조회로 받은 ACTIVE다. UI는 채굴 화면을 열지 않는다", last().live);
        assertEquals("근거 없는 진행 세션은 채굴을 재개하지 않는다", 0, fieldStarts);
        assertNull(new PendingStartRegistry(kv).pending());
    }

    @Test
    public void unsupportedCoreRuleVersion_showsSessionButNoFieldInputs() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView("ghost-core-v0")));
        controller.startMission("sensor 01", "ui-1");
        assertSame(Stage.GPS_PENDING, last().stage);
        assertFalse("현장 엔진이 없으므로 GPS 화면 대신 상태 조회 화면", last().live);
        assertEquals(0, fieldStarts);
        assertNull(controller.getFieldSessionId());
    }

    // ---------------------------------------------------------------- GPS

    @Test
    public void gpsAuth_resendsSameRequestAfterUnknownOutcome() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        controller.tick();
        assertTrue("표본 없으면 보내지 않는다", server.gpsCalls.isEmpty());

        controller.onLocation(fix(35));
        controller.tick(); // 응답 유실
        assertEquals(1, server.gpsCalls.size());
        clock.advanceMs(4_999);
        controller.tick();
        assertEquals("5초 전에는 다시 보내지 않는다", 1, server.gpsCalls.size());
        clock.advanceMs(1);
        server.gps.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
        assertEquals(2, server.gpsCalls.size());
        assertSame("같은 requestId·같은 본문", server.gpsCalls.get(0), server.gpsCalls.get(1));
        assertSame(Stage.ACTIVE, last().stage);
    }

    @Test
    public void gpsFixInvalid_usesNewRequestIdLater() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        controller.onLocation(fix(35));
        server.gps.add(ApiResult.<SessionViewDto>httpError(422, "GPS_FIX_INVALID", null));
        controller.tick();
        clock.advanceMs(2_000);
        controller.onLocation(fix(30));
        server.gps.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
        assertEquals(2, server.gpsCalls.size());
        assertFalse(server.gpsCalls.get(0).requestId.equals(server.gpsCalls.get(1).requestId));
        assertSame(Stage.ACTIVE, last().stage);
    }

    @Test
    public void gpsExpired_isTerminalAndStopsField() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        SessionViewDto failed = view("FAILED");
        failed.reasonCode = "GPS_EXPIRED";
        server.attempt.add(ApiResult.success(200, failed));
        controller.refresh("s1");
        assertSame(Stage.FAILED, last().stage);
        assertEquals(1, fieldStops);
        assertNull(controller.getFieldSessionId());
        assertTrue(new OriginalSessionRegistry(kv).list().isEmpty());
    }

    // ---------------------------------------------------------------- 완료 제출

    /**
     * PR #11 리뷰 P1: 관측 요청이 느려도 tick이 막히지 않아야 한다.
     * 관측 요청이 끝나지 않은 채로 완료 조건이 성립해도, 근거는 대기 시간(1초) 뒤 tick에서 바로 동결·제출된다.
     */
    @Test
    public void slowObservationRequest_doesNotDelayEvidenceFreeze() {
        HeldSender sender = new HeldSender();
        controller = newController(sender);
        startAndActivate();
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(35));
            if (t == 30) controller.onAdvertisement(ad());
            controller.tick();
        }
        assertEquals("관측 요청은 전송 스레드에 넘겼고 아직 실행되지 않았다", 1, sender.held.size());
        assertEquals(0, server.observationCalls.size());
        assertEquals(QueuedObservation.State.PENDING, queue.entries("s1").get(0).getState());

        server.submit.add(ApiResult.success(202, view("COMPLETION_PENDING")));
        clock.advanceMs(15_000); // offset 75,000: 조건 성립
        controller.tick();
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS); // offset 76,000
        controller.tick();
        assertEquals("관측 응답을 기다리는 중에도 근거를 동결·제출한다", 1, server.submitCalls.size());
        assertTrue(server.submitCalls.get(0).contains("\"evidencePersistedOffsetMs\":76000"));
        assertEquals("응답을 기다리는 묶음이 있으면 새 관측 요청을 만들지 않는다", 1, sender.held.size());

        sender.runAll();                 // 전송 스레드가 요청을 끝냈다
        assertEquals(QueuedObservation.State.PENDING, queue.entries("s1").get(0).getState());
        controller.tick();               // 결과는 Core 스레드의 다음 tick에서 큐에 반영한다
        assertEquals(1, server.observationCalls.size());
        assertEquals(QueuedObservation.State.CONFIRMED, queue.entries("s1").get(0).getState());
    }

    @Test
    public void closeWithRequestInFlight_letsNextControllerResend() {
        HeldSender sender = new HeldSender();
        controller = newController(sender);
        startAndActivate();
        clock.advanceMs(15_000);
        controller.onLocation(fix(35));
        controller.onAdvertisement(ad());
        controller.tick();
        assertEquals(1, sender.held.size());
        assertNull("응답을 기다리는 동안 큐는 새 묶음을 만들지 않는다", queue.poll());

        controller.close(); // 화면 재생성 등으로 어댑터를 바꾼다. 큐는 그대로 쓴다
        controller = newController();
        clock.advanceMs(60_000);
        controller.tick();
        assertEquals("다음 컨트롤러가 같은 사건을 다시 보낸다", 1, server.observationCalls.size());
        assertEquals(QueuedObservation.State.CONFIRMED, queue.entries("s1").get(0).getState());
        sender.runAll(); // 버린 컨트롤러의 늦은 결과는 큐에 반영되지 않는다
        controller.tick();
        assertEquals(QueuedObservation.State.CONFIRMED, queue.entries("s1").get(0).getState());
    }

    @Test
    public void observationSenderFailure_releasesBatchForRetry() {
        final int[] calls = {0};
        controller = newController(new Executor() {
            @Override public void execute(Runnable r) {
                if (calls[0]++ == 0) throw new RejectedExecutionException("sender stopped");
                r.run();
            }
        });
        startAndActivate();
        clock.advanceMs(15_000);
        controller.onLocation(fix(35));
        controller.onAdvertisement(ad());
        controller.tick();
        assertEquals("거절된 묶음은 전송 실패로 돌려 큐가 멈추지 않는다", 0, server.observationCalls.size());
        assertEquals(1, queue.entries("s1").get(0).getFailedAttempts());
        clock.advanceMs(60_000);
        controller.onLocation(fix(35));
        controller.tick();
        assertEquals("재시도 간격 뒤 다시 보낸다", 1, server.observationCalls.size());
        assertEquals(QueuedObservation.State.CONFIRMED, queue.entries("s1").get(0).getState());
    }

    @Test
    public void completion_submits503ThenSameJsonThenReward() {
        startAndActivate();
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(35));
            if (t == 30) controller.onAdvertisement(ad());
            controller.tick();
        }
        assertEquals("첫 적격 관측은 바로 보낸다", 1, server.observationCalls.size());
        assertEquals(QueuedObservation.State.CONFIRMED, queue.entries("s1").get(0).getState());

        server.submit.add(ApiResult.<SessionViewDto>httpError(503, "SUBMISSION_UNCONFIRMED", null));
        server.attempt.add(ApiResult.success(200, view("ACTIVE"))); // 아직 최초 수신 전
        clock.advanceMs(15_000); // offset 75,000: HP 0과 동시에 일반 완료 조건 성립
        controller.tick();
        assertEquals("늦은 BLE 콜백을 기다리는 동안은 동결·제출하지 않는다", 0, server.submitCalls.size());
        assertEquals("기다리는 동안 현장 입력은 계속 받는다", 0, fieldStops);
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS); // offset 76,000: 대기 끝
        controller.tick();
        assertEquals(1, server.submitCalls.size());
        assertEquals(1, fieldStops);
        Recorded beforeSubmit = sessions.get(sessions.size() - 2);
        assertSame("조건이 이미 충족됐으면 실루엣 없이 근거 제출 대기로 간다", Stage.EVIDENCE_SUBMITTING, beforeSubmit.stage);
        for (Recorded r : sessions) {
            assertFalse("HP 0과 동시에 조건이 성립하면 HP_ZERO_VERIFYING을 거치지 않는다", r.stage == Stage.HP_ZERO_VERIFYING);
        }
        assertSame(Stage.SUBMISSION_UNCONFIRMED, last().stage);
        assertSame(Storage.UNKNOWN, last().storage);
        assertTrue(controller.hasTimelyProof("s1"));
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.refresh("s1");
        assertSame("보낸 제출의 결과를 모르는 동안에는 취소를 막는다", Storage.UNKNOWN, last().storage);

        clock.advanceMs(5_000);
        SessionViewDto pending = view("COMPLETION_PENDING");
        pending.receivedAt = "2026-11-22T06:01:04Z";
        pending.storedAt = "2026-11-22T06:01:04Z";
        server.submit.add(ApiResult.success(202, pending));
        controller.tick();
        assertEquals(2, server.submitCalls.size());
        assertEquals("재제출은 처음과 같은 바이트", server.submitCalls.get(0), server.submitCalls.get(1));
        assertSame(Stage.COMPLETION_PENDING, last().stage);
        assertSame(Storage.CONFIRMED_STORED, last().storage);
        assertTrue("202 cannot publish a reward", rewards.isEmpty());

        SessionViewDto done = view("COMPLETED");
        done.reward = new RewardDto();
        server.attempt.add(ApiResult.success(200, done));
        GameStateDto g = new GameStateDto();
        g.balanceUnits = 5_000_000L;
        server.game.add(ApiResult.success(200, g));
        controller.refresh("s1");
        assertSame(Stage.COMPLETED, last().stage);
        assertEquals(Collections.singletonList(5_000_000L), rewards);
        assertTrue(new OriginalSessionRegistry(kv).list().isEmpty());

        clock.advanceMs(60_000);
        controller.tick();
        assertEquals("확정 뒤에는 다시 보내지 않는다", 2, server.submitCalls.size());
    }

    @Test
    public void submissionClosed409_isNotRetried() {
        startAndActivate();
        // 첫 표본(35m)은 엄격 조건(d+accuracy ≤ 40m)을 넘으므로 15초부터 엄격 누적이 시작된다 → 90초에 75초
        for (int t = 15; t <= 90; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(10));
        }
        server.submit.add(ApiResult.<SessionViewDto>httpError(409, "COMPLETION_ALREADY_STORED", null));
        SessionViewDto stored = view("COMPLETION_PENDING");
        stored.storedAt = "2026-11-22T06:01:31Z";
        server.attempt.add(ApiResult.success(200, stored));
        controller.tick();
        assertEquals(1, server.submitCalls.size());
        assertSame(Stage.COMPLETION_PENDING, last().stage);
        clock.advanceMs(300_000);
        controller.tick();
        assertEquals(1, server.submitCalls.size());
    }

    @Test
    public void stoppedActivity_refreshesInsteadOfSubmitting() {
        startAndActivate();
        clock.advanceMs(10_000);
        controller.onDeviceState(new DeviceState(true, true, true, false, true, true)); // 권한 철회
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
        assertTrue(lastDisplay.activityEnded);
        assertEquals(1, fieldStops);
        assertTrue(server.submitCalls.isEmpty());
        assertEquals("완료 근거 대신 종료 보고를 보낸다", 1, server.terminateCalls.size());
        assertEquals(Collections.singletonList("s1"), server.attemptCalls);
        assertNull(controller.getFieldSessionId());
        assertSame(Stage.ACTIVE, last().stage);
        assertFalse("활동이 끝났으므로 채굴 화면을 열지 않는다", last().live);
    }

    // ---------------------------------------------------------------- 재실행 복원·취소

    @Test
    public void restore_queriesLocalIdsWithNullActiveAndResubmitsStoredProof() {
        new OriginalSessionRegistry(kv).add("s9");
        evidence.saveSealed("s9", "{\"sealed\":true}");
        evidence.saveFrozen("s9", "{\"frozen\":true}", 59_000L);
        GameStateDto g = new GameStateDto();
        g.activeSessionId = null; // 점유 없음이지만 로컬 ID는 조회한다
        server.game.add(ApiResult.success(200, g));
        SessionViewDto grace = view("SUBMISSION_GRACE");
        grace.sessionId = "s9";
        server.attempt.add(ApiResult.success(200, grace));
        SessionViewDto pending = view("COMPLETION_PENDING");
        pending.sessionId = "s9";
        pending.storedAt = "2026-11-22T06:10:01Z";
        server.submit.add(ApiResult.success(202, pending));

        CoreSessionController restarted = newController();
        restarted.restore();
        assertEquals(Collections.singletonList("s9"), server.attemptCalls);
        assertEquals(Collections.singletonList("{\"frozen\":true}"), server.submitCalls);
        assertTrue("SUBMISSION_GRACE 화면에서 정시 근거 있음을 알린다", sessions.get(0).proof);
        assertSame(Stage.COMPLETION_PENDING, last().stage);
        assertEquals("자동 채굴 재개 금지", 0, fieldStarts);
        assertEquals("최종 결과 전에는 원 ID를 지우지 않는다", Collections.singletonList("s9"),
                new OriginalSessionRegistry(kv).list());
    }

    // ---------------------------------------------------------------- Research 업로드

    /** 현장 대상 측정이 Research 큐에 들어가고, tick에서 보내지고, 동결한 완료 근거 researchUploads[]에 들어간다. */
    @Test
    public void research_measurementIsQueuedSentAndFrozenIntoEvidence() {
        final List<String> labRequests = new ArrayList<String>();
        ResearchUploadQueue rq = new ResearchUploadQueue(new InMemoryResearchUploadStore(),
                new ResearchUploadQueue.Clock() {
                    @Override public long nowElapsedMs() { return clock.nanos / 1_000_000L; }
                    @Override public Long nowTrustedEpochMs() { return 1_795_327_230_000L; }
                });
        ResearchUploader uploader = new ResearchUploader(rq, new ResearchApi() {
            @Override public ResearchResult send(ResearchUpload e, String sender) {
                labRequests.add(e.getMeasurementId() + " " + sender);
                return ResearchResult.stored("42");
            }
        }, "sender-1", new java.util.concurrent.Executor() {
            @Override public void execute(Runnable r) { r.run(); }
        });
        controller.setResearchUploader(uploader);
        startAndActivate();
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(35));
            if (t == 30) {
                controller.onAdvertisement(ad());
                controller.onAdvertisement(ad()); // 같은 측정의 반복 광고
            }
            controller.tick();
        }
        assertEquals("반복 광고는 한 번만 보낸다", 1, labRequests.size());
        assertTrue(labRequests.get(0), labRequests.get(0).endsWith("@1795327229 sender-1"));
        ResearchUpload stored = rq.all().get(0);
        assertEquals(ResearchUpload.State.SUCCEEDED, stored.getState());
        assertEquals("s1", stored.getSessionId());

        server.submit.add(ApiResult.success(202, view("COMPLETION_PENDING")));
        clock.advanceMs(15_000);
        controller.tick();
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS);
        controller.tick();
        assertEquals(1, server.submitCalls.size());
        String json = server.submitCalls.get(0);
        assertTrue(json, json.contains("\"researchUploads\":[{\"clientUploadId\":\"" + stored.getClientUploadId() + "\""));
        assertTrue(json, json.contains("\"status\":\"SUCCEEDED\""));
        assertTrue(json, json.contains("\"recordId\":\"42\""));
    }

    @Test
    public void researchOff_evidenceHasEmptyResearchUploads() {
        startAndActivate();
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(35));
            if (t == 30) controller.onAdvertisement(ad());
            controller.tick();
        }
        server.submit.add(ApiResult.success(202, view("COMPLETION_PENDING")));
        clock.advanceMs(15_000);
        controller.tick();
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS);
        controller.tick();
        assertTrue(server.submitCalls.get(0), server.submitCalls.get(0).contains("\"researchUploads\":[]"));
    }

    // ---------------------------------------------------------------- 처리 중 자동 조회

    SessionViewDto s9(String status) {
        SessionViewDto v = view(status);
        v.sessionId = "s9";
        return v;
    }

    /** 재실행 복원으로 s9의 COMPLETION_PENDING을 받은 상태를 만든다. 조회 기록은 비운다. */
    void restorePending() {
        new OriginalSessionRegistry(kv).add("s9");
        server.game.add(ApiResult.success(200, new GameStateDto()));
        server.attempt.add(ApiResult.success(200, s9("COMPLETION_PENDING")));
        controller.restore();
        assertSame(Stage.COMPLETION_PENDING, last().stage);
        server.attemptCalls.clear();
    }

    @Test
    public void pendingCompletion_isRefreshedAutomaticallyUntilReward() {
        restorePending();
        clock.advanceMs(1_999);
        controller.tick();
        assertTrue("첫 조회는 2초 뒤", server.attemptCalls.isEmpty());

        server.attempt.add(ApiResult.success(200, s9("REWARD_PENDING")));
        clock.advanceMs(1);
        controller.tick();
        assertEquals(Collections.singletonList("s9"), server.attemptCalls);
        assertSame(Stage.REWARD_PENDING, last().stage);

        SessionViewDto done = s9("COMPLETED");
        done.reward = new RewardDto();
        server.attempt.add(ApiResult.success(200, done));
        GameStateDto g = new GameStateDto();
        g.balanceUnits = 7_000_000L;
        server.game.add(ApiResult.success(200, g));
        clock.advanceMs(2_000); // 단계가 바뀌었으므로 다시 2초 간격
        controller.tick();
        assertEquals(2, server.attemptCalls.size());
        assertSame(Stage.COMPLETED, last().stage);
        assertEquals("버튼을 누르지 않아도 보상이 화면에 간다", Collections.singletonList(7_000_000L), rewards);

        clock.advanceMs(600_000);
        controller.tick();
        assertEquals("최종 상태 뒤에는 더 묻지 않는다", 2, server.attemptCalls.size());
    }

    @Test
    public void pendingRefresh_backsOffWhileTheSameStageContinues() {
        restorePending();
        long[] expected = {2_000L, 3_000L, 5_000L, 10_000L, 30_000L, 60_000L, 60_000L};
        for (int i = 0; i < expected.length; i++) {
            server.attempt.add(ApiResult.success(200, s9("COMPLETION_PENDING")));
            clock.advanceMs(expected[i] - 1);
            controller.tick();
            assertEquals("조회 " + (i + 1) + "은 " + expected[i] + "ms 전에 하지 않는다", i, server.attemptCalls.size());
            clock.advanceMs(1);
            controller.tick();
            assertEquals("조회 " + (i + 1) + "은 " + expected[i] + "ms에 한다", i + 1, server.attemptCalls.size());
        }
    }

    @Test
    public void pendingRefresh_keepsAskingAfterTransportFailure() {
        restorePending();
        clock.advanceMs(2_000);
        controller.tick(); // 응답 없음(가짜 서버 큐가 비어 있으면 통신 실패)
        assertEquals(1, server.attemptCalls.size());
        assertSame("실패해도 화면 단계는 그대로", Stage.COMPLETION_PENDING, last().stage);

        SessionViewDto failed = s9("FAILED");
        failed.reasonCode = "OBSERVATION_EVIDENCE_INCOMPLETE";
        server.attempt.add(ApiResult.success(200, failed));
        clock.advanceMs(2_999);
        controller.tick();
        assertEquals("실패 뒤에도 다음 간격(3초)을 지킨다", 1, server.attemptCalls.size());
        clock.advanceMs(1);
        controller.tick();
        assertEquals(2, server.attemptCalls.size());
        assertSame(Stage.FAILED, last().stage);
        clock.advanceMs(600_000);
        controller.tick();
        assertEquals(2, server.attemptCalls.size());
    }

    @Test
    public void activeOrGraceSessions_areNotPolled() {
        new OriginalSessionRegistry(kv).add("s9");
        server.game.add(ApiResult.success(200, new GameStateDto()));
        server.attempt.add(ApiResult.success(200, s9("SUBMISSION_GRACE")));
        controller.restore();
        server.attemptCalls.clear();
        clock.advanceMs(600_000);
        controller.tick();
        assertTrue("제출 유예는 단말이 할 일이 있는 단계라 자동 조회하지 않는다", server.attemptCalls.isEmpty());
    }

    @Test
    public void pendingRefresh_waitsWhileSubmissionResultIsUnknown() {
        new OriginalSessionRegistry(kv).add("s9");
        evidence.saveSealed("s9", "{\"sealed\":true}");
        evidence.saveFrozen("s9", "{\"frozen\":true}", 59_000L);
        restorePending();
        // 사용자가 기존 근거 제출을 눌렀는데 결과를 모른다(503). 이 동안은 제출 재시도가 상태를 가져온다
        SessionViewDto grace = s9("SUBMISSION_GRACE");
        server.attempt.add(ApiResult.success(200, grace));
        server.submit.add(ApiResult.<SessionViewDto>httpError(503, "SUBMISSION_UNCONFIRMED", null));
        controller.submitOriginal("s9");
        int afterSubmit = server.attemptCalls.size();
        clock.advanceMs(4_999); // 제출 재시도(5초) 전, 처리 중 조회 간격(2초)은 지났다
        controller.tick();
        assertEquals("제출 결과를 모르는 동안에는 처리 중 조회를 하지 않는다", afterSubmit, server.attemptCalls.size());
    }

    @Test
    public void restore_waitsForCommittedRewardWithoutResubmitting() {
        new OriginalSessionRegistry(kv).add("s9");
        evidence.saveSealed("s9", "{\"sealed\":true}");
        evidence.saveFrozen("s9", "{\"frozen\":true}", 59_000L);
        server.game.add(ApiResult.success(200, new GameStateDto()));
        SessionViewDto pending = view("COMPLETION_PENDING");
        pending.sessionId = "s9";
        server.attempt.add(ApiResult.success(200, pending));
        CoreSessionController restarted = newController();
        restarted.restore();
        assertTrue(server.submitCalls.isEmpty());
        assertSame(Stage.COMPLETION_PENDING, last().stage);
        assertEquals("s9", last().sessionId);
        assertFalse(last().live);
        assertTrue(rewards.isEmpty());

        SessionViewDto completed = view("COMPLETED");
        completed.sessionId = "s9";
        completed.reward = new RewardDto();
        completed.reward.monster = new RewardDto.Monster();
        completed.reward.monster.speciesId = "normal-earth";
        server.attempt.add(ApiResult.success(200, completed));
        GameStateDto game = new GameStateDto();
        game.balanceUnits = 5_000_000L;
        server.game.add(ApiResult.success(200, game));
        restarted.refresh("s9");

        assertSame(Stage.COMPLETED, last().stage);
        assertEquals("s9", last().sessionId);
        assertEquals(Collections.singletonList(5_000_000L), rewards);
        assertTrue(server.submitCalls.isEmpty());
        assertEquals(0, fieldStarts);
    }

    @Test
    public void restore_retriesOriginalBodyWhenServerOnlySavedReceipt() {
        String body = "{\"frozen\":true}";
        new OriginalSessionRegistry(kv).add("s9");
        evidence.saveSealed("s9", "{\"sealed\":true}");
        evidence.saveFrozen("s9", body, 59_000L);
        server.game.add(ApiResult.success(200, new GameStateDto()));

        SessionViewDto receiving = view("SUBMISSION_GRACE");
        receiving.sessionId = "s9";
        receiving.processingPhase = "RECEIVING";
        receiving.receivedAt = "2026-11-22T06:01:04Z";
        server.attempt.add(ApiResult.success(200, receiving));
        server.submit.add(ApiResult.httpError(503, "SUBMISSION_UNCONFIRMED", null));
        server.attempt.add(ApiResult.success(200, receiving));

        CoreSessionController restarted = newController();
        restarted.restore();
        assertEquals(Collections.singletonList(body), server.submitCalls);
        assertSame(Stage.RECEIVING, last().stage);
        assertSame(Storage.UNKNOWN, last().storage);
        assertEquals(0, fieldStarts);

        SessionViewDto stored = view("COMPLETION_PENDING");
        stored.sessionId = "s9";
        stored.receivedAt = receiving.receivedAt;
        stored.storedAt = "2026-11-22T06:01:09Z";
        server.submit.add(ApiResult.success(202, stored));
        clock.advanceMs(5_000);
        restarted.tick();
        assertEquals(java.util.Arrays.asList(body, body), server.submitCalls);
        assertSame(Storage.CONFIRMED_STORED, last().storage);
        clock.advanceMs(60_000);
        restarted.tick();
        assertEquals(2, server.submitCalls.size());
    }

    @Test
    public void restoreWithoutGame_keepsLocalIds() {
        new OriginalSessionRegistry(kv).add("s9");
        controller.restore();
        assertTrue(server.attemptCalls.isEmpty());
        assertEquals(Collections.singletonList("s9"), new OriginalSessionRegistry(kv).list());
    }

    @Test
    public void cancel_reusesRequestIdUntilServerAnswers() {
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.cancel("s1"); // 응답 유실
        SessionViewDto cancelled = view("CANCELLED");
        cancelled.reasonCode = "USER_CANCELLED";
        server.cancel.add(ApiResult.success(200, cancelled));
        controller.cancel("s1");
        assertEquals(2, server.cancelCalls.size());
        assertSame(server.cancelCalls.get(0), server.cancelCalls.get(1));
        assertSame(Stage.CANCELLED, last().stage);

        server.cancel.add(ApiResult.<SessionViewDto>httpError(409, "COMPLETION_ALREADY_STORED", null));
        server.attempt.add(ApiResult.success(200, view("COMPLETION_PENDING")));
        controller.cancel("s1");
        assertEquals("새 취소는 새 requestId", 3, server.cancelCalls.size());
        assertFalse(server.cancelCalls.get(2).requestId.equals(server.cancelCalls.get(0).requestId));
        assertSame(Stage.COMPLETION_PENDING, last().stage);
    }

    @Test
    public void submitOriginal_withoutProofDoesNothing() {
        controller.submitOriginal("s1");
        assertTrue(server.submitCalls.isEmpty());
    }

    // ---------------------------------------------------------------- HP 0 검증 화면 (PR #2 리뷰 1)

    /** 신호 없이 GPS 일반 조건만 75초 유지한다(Lv.1 HP 0). 35m 표본은 엄격 조건(d+accuracy ≤ 40m)을 넘어 GHOST 누적도 없다. */
    void mineWithoutSignalUntilHpZero() {
        startAndActivate();
        for (int t = 15; t <= 75; t += 15) {
            clock.advanceMs(15_000);
            controller.onLocation(fix(35));
            controller.tick();
        }
    }

    @Test
    public void hpZero_opensVerifyingOnceThenServerStageWins() {
        mineWithoutSignalUntilHpZero();
        assertEquals(0, lastDisplay.hp);
        assertSame(com.senseloop.core.session.MiningEvaluation.State.HP_ZERO_VERIFYING, lastDisplay.miningState);
        assertSame("HP 0이면 채굴 화면에 머물지 않는다", Stage.HP_ZERO_VERIFYING, last().stage);
        assertSame("서버 ACTIVE·미수신이면 취소 가능 경계를 유지한다", Storage.CONFIRMED_NOT_STORED, last().storage);
        assertTrue("HP 0 확인 중에도 현장 입력은 계속 받는다", last().live);
        assertEquals(0, fieldStops);

        int count = sessions.size();
        clock.advanceMs(500);
        controller.tick();
        assertEquals("화면 전환은 한 번만 보낸다", count, sessions.size());

        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.refresh("s1");
        assertSame("서버가 아직 ACTIVE면 Core 검증 상태를 유지한다", Stage.HP_ZERO_VERIFYING, last().stage);

        // 현장 확인 중 신호가 들어오면 일반 완료 조건이 성립한다 → 근거 제출 대기 → 서버 상태가 우선
        clock.advanceMs(4_500); // offset 80,000
        controller.onLocation(fix(35));
        controller.onAdvertisement(ad());
        SessionViewDto pending = view("COMPLETION_PENDING");
        pending.receivedAt = "2026-11-22T06:01:21Z";
        pending.storedAt = "2026-11-22T06:01:21Z";
        server.submit.add(ApiResult.success(202, pending));
        controller.tick();
        assertEquals("늦은 BLE 콜백을 기다리는 동안은 제출하지 않는다", 0, server.submitCalls.size());
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS); // offset 81,000
        controller.tick();
        assertEquals(1, server.submitCalls.size());
        assertSame("근거를 저장한 뒤에는 실루엣이 아니라 제출 대기다", Stage.EVIDENCE_SUBMITTING,
                sessions.get(sessions.size() - 2).stage);
        assertSame("서버의 접수·저장 상태가 오면 그 값을 쓴다", Stage.COMPLETION_PENDING, last().stage);
        assertSame(Storage.CONFIRMED_STORED, last().storage);
        assertTrue("완료 근거를 제출하면 종료 보고는 보내지 않는다", server.terminateCalls.isEmpty());
    }

    @Test
    public void hpZeroThenStopped_doesNotKeepVerifyingOverlay() {
        mineWithoutSignalUntilHpZero();
        assertSame(Stage.HP_ZERO_VERIFYING, last().stage);
        clock.advanceMs(1_000);
        controller.onDeviceState(new DeviceState(true, true, true, false, true, true)); // 권한 철회
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
        assertSame(com.senseloop.core.session.MiningEvaluation.State.STOPPED, lastDisplay.miningState);
        assertSame("정지 뒤에는 검증 중으로 보이지 않고 서버 상태를 따른다", Stage.ACTIVE, last().stage);
        assertFalse(last().live);
    }

    // ---------------------------------------------------------------- 재실행 복원 ACTIVE (PR #2 리뷰 2)

    @Test
    public void restoreActive_reportsLookupWithoutFieldEngine() {
        new OriginalSessionRegistry(kv).add("s1");
        GameStateDto g = new GameStateDto();
        g.activeSessionId = "s1";
        g.serverNow = "2026-11-22T06:00:00Z";
        server.game.add(ApiResult.success(200, g));
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));

        CoreSessionController restarted = newController();
        restarted.restore();
        assertSame(Stage.ACTIVE, last().stage);
        assertFalse("현장 엔진이 없음을 UI에 알린다", last().live);
        assertEquals("채굴을 다시 시작하지 않는다", 0, fieldStarts);
        assertNull(restarted.getFieldSessionId());

        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        restarted.refresh("s1");
        assertFalse("다시 조회해도 현장 엔진 없음", last().live);
    }

    // ---------------------------------------------------------------- 비정상 종료 보고 (/terminations)

    static SessionViewDto failed(String reason) {
        SessionViewDto v = view("FAILED");
        v.reasonCode = reason;
        return v;
    }

    @Test
    public void bluetoothOff_reportsTerminationAtStopOffset() {
        startAndActivate();
        clock.advanceMs(10_000);
        controller.onDeviceState(new DeviceState(true, true, false, true, true, true)); // Bluetooth 꺼짐
        server.terminate.add(ApiResult.success(200, failed("BLUETOOTH_OFF")));
        controller.tick();

        assertEquals(1, server.terminateCalls.size());
        String json = server.terminateCalls.get(0);
        assertTrue(json, json.startsWith("{\"requestId\":\"u"));
        assertTrue(json, json.contains("\"reasonCode\":\"BLUETOOTH_OFF\""));
        assertTrue(json, json.contains("\"occurredAt\":\"2026-11-22T06:00:10Z\""));
        assertTrue(json, json.contains("\"phase\":\"ACTIVE\""));
        assertTrue(json, json.contains("\"phaseAnchorAt\":\"2026-11-22T06:00:00Z\""));
        assertTrue(json, json.contains("\"offsetMs\":10000,\"deviceEvent\":{\"offsetMs\":10000,"
                + "\"observedAt\":\"2026-11-22T06:00:10Z\""));
        assertTrue("서버는 사유와 같은 기기 신호를 대조한다", json.contains("\"bluetoothEnabled\":false"));
        assertTrue("원 표본 시각이 없는 표본은 보내지 않는다", json.endsWith("\"gpsFix\":null}"));

        assertSame("서버가 닫은 결과를 바로 보여 준다", Stage.FAILED, last().stage);
        assertTrue("성공하면 따로 조회하지 않는다", server.attemptCalls.isEmpty());
        assertTrue(server.submitCalls.isEmpty());
        assertEquals(1, fieldStops);
        assertNull(controller.getFieldSessionId());
    }

    @Test
    public void terminationOutcomeUnknown_resendsSameBodyUntilAnswered() {
        startAndActivate();
        clock.advanceMs(10_000);
        controller.onDeviceState(new DeviceState(true, true, true, true, true, false)); // 스캔 중단
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick(); // 응답 없음(가짜 서버 기본값: 통신 실패)
        assertEquals(1, server.terminateCalls.size());
        assertEquals("결과를 모르면 서버 상태를 조회해 보여 준다", 1, server.attemptCalls.size());

        clock.advanceMs(CoreSessionController.RETRY_DELAYS_MS[0] - 1);
        controller.tick();
        assertEquals("재시도 간격 전에는 보내지 않는다", 1, server.terminateCalls.size());

        server.terminate.add(ApiResult.success(200, failed("SCAN_INTERRUPTED")));
        clock.advanceMs(1);
        controller.tick();
        assertEquals(2, server.terminateCalls.size());
        assertEquals("같은 requestId·같은 본문", server.terminateCalls.get(0), server.terminateCalls.get(1));
        assertSame(Stage.FAILED, last().stage);

        clock.advanceMs(600_000);
        controller.tick();
        assertEquals("확정된 뒤에는 다시 보내지 않는다", 2, server.terminateCalls.size());
    }

    @Test
    public void terminationRejected_isNotResent() {
        startAndActivate();
        clock.advanceMs(10_000);
        controller.onDeviceState(new DeviceState(false, true, true, true, true, true)); // 전경 이탈
        server.terminate.add(ApiResult.<SessionViewDto>httpError(422, "TERMINATION_EVIDENCE_INVALID", null));
        server.attempt.add(ApiResult.success(200, view("ACTIVE")));
        controller.tick();
        assertTrue(server.terminateCalls.get(0).contains("\"reasonCode\":\"FOREGROUND_EXIT\""));
        assertEquals("거절되면 서버 상태를 조회한다", Collections.singletonList("s1"), server.attemptCalls);

        clock.advanceMs(600_000);
        controller.tick();
        assertEquals("거절된 본문은 다시 보내지 않는다", 1, server.terminateCalls.size());
        assertFalse("활동이 끝났으므로 채굴 화면을 열지 않는다", last().live);
    }

    @Test
    public void outOfRange_reportsExitFix() {
        startAndActivate();
        clock.advanceMs(5_000);
        // 1초 전에 찍힌 정확한 표본(10m)인데 거리가 52m: 실제 이탈(테스트 거리 계산은 위도 차이를 미터로 쓴다)
        controller.onLocation(new LocationSample(FieldSessionEngineTest.LAT + 52, FieldSessionEngineTest.LON, 10,
                clock.nanos - 1_000_000_000L, 1_795_327_204_000L));
        server.terminate.add(ApiResult.success(200, failed("OUT_OF_RANGE")));
        controller.tick();

        String json = server.terminateCalls.get(0);
        assertTrue(json, json.contains("\"reasonCode\":\"OUT_OF_RANGE\""));
        assertTrue(json, json.contains("\"offsetMs\":5000,"));
        assertTrue("이탈을 판정한 표본을 같은 오프셋으로 보낸다",
                json.contains("\"gpsFix\":{\"fixId\":\"f1\",\"sampledOffsetMs\":5000,\"distanceMeters\":52,"
                        + "\"accuracyMeters\":10,\"fixAgeMs\":1000,\"sampledAt\":\"2026-11-22T06:00:04Z\"}"));
        assertSame(Stage.FAILED, last().stage);
    }

    @Test
    public void deviceOffDuringGpsPending_doesNotReportTermination() {
        server.start.add(ApiResult.success(201, FieldSessionEngineTest.startView(CoreRules.DEFAULT_VERSION)));
        controller.startMission("sensor 01", "ui-1");
        clock.advanceMs(5_000);
        controller.onDeviceState(new DeviceState(true, true, false, true, true, true));
        controller.tick();
        assertTrue("GPS 대기 중 정지는 Core가 판단하지 않는다(서버 180초 기한)", server.terminateCalls.isEmpty());
    }
}
