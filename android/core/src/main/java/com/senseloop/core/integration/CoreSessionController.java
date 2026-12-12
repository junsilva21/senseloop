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
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.DistanceCalculator;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.session.MiningEvaluation;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.queue.EventResult;
import com.senseloop.core.session.queue.ObservationBatch;
import com.senseloop.core.research.ResearchUploader;
import com.senseloop.core.session.ResearchUploadState;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.FreezeResult;
import com.senseloop.core.session.store.StoredCompletion;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;

/**
 * UI 요청과 서버 응답, 현장 입력을 이어 주는 Core 흐름 관리자.
 *
 * 무엇인지: UiIntegrationContract의 Core 몫 이벤트(미션 시작, GPS 인증, 원세션 조회, 기존 근거 제출, 취소, 재실행 복원)를
 *   처리하고, 그 결과를 Sink로 알린다. Android 어댑터(app 모듈)는 이 클래스를 감싸 UI 형식으로 바꾸기만 한다.
 * 왜 순수 Java로 두는지: 시작 응답 유실·GPS 재전송·완료 제출 503·재실행 복원 같은 흐름을 가짜 서버로 JVM에서 시험하기 위해서다.
 * 근거: Backend API v1.3 §1(멱등 키)·§3(activeSessionId=null의 뜻)·§4(시작·GPS·원세션 복구·상태별 복구)·§5(관측 큐)·§6(제출·503·취소),
 *   F3 FR-63~68, docs/ANDROID_UI_INTEGRATION.md.
 *
 * 서버 시각: 응답의 serverNow마다 ServerTimeTracker를 갱신한다. 관측 큐의 Clock.nowTrustedEpochMs()는 이 값을 쓴다.
 *
 * 스레드: 모든 메서드를 한 작업 스레드에서 부른다. 서버 호출이 동기라서 UI 스레드에서 부르면 안 된다.
 *   tick()은 0.5초 정도마다 부른다. 여기서 화면 값 갱신, GPS 인증 자동 전송, 완료 근거 제출, 관측 큐 전송, 재시도를 한다.
 *
 * 비정상 종료 보고: ACTIVE에서 완료 조건 전에 활동이 멈추면(Bluetooth·권한·스캔·전경·실제 이탈) /terminations로 알린다.
 *   결과를 모르면 같은 requestId·같은 본문으로 다시 보내고, 서버가 거절하면(409·422) 다시 보내지 않고 서버 상태를 조회한다.
 *
 * 처리 중 자동 조회: 서버가 RECEIVING·COMPLETION_PENDING·관측 대조·REWARD_PENDING이라고 답하면 tick에서 원세션을
 *   2·3·5·10·30·60초 간격으로 다시 조회한다(PENDING_REFRESH_DELAYS_MS). 최종 상태를 받으면 멈춘다.
 *
 * Research 업로드: setResearchUploader로 켠 빌드에서만 현장 세션의 대상 측정을 연구실 큐에 넣고 tick마다 보낸다.
 *   항목 상태를 SenseLoop 서버에 따로 보고하는 /research-upload-status는 아직 하지 않는다.
 * 하지 않는 일: 진행 중 세션의 자동 채굴 재개(금지, FR-68).
 */
public final class CoreSessionController {

    /** 결과를 받는 쪽. Android 어댑터가 UI 스레드로 넘긴다. */
    public interface Sink {
        /**
         * 세션 단계를 화면에 적용한다. 단계는 서버 SessionView에서 정하고, Core 검증 상태(HP 0 확인 중)만 덧붙인다.
         *
         * @param stage          서버 단계. 단, 서버가 ACTIVE이면 Core 전용 단계를 덧붙인다:
         *                       HP 0이고 현장 조건이 부족하면 HP_ZERO_VERIFYING, 조건 성립 뒤 근거를 저장했으면 EVIDENCE_SUBMITTING
         * @param hasTimelyProof 이 단말에 정시 근거(FROZEN)가 있는가
         * @param view           단계를 정한 서버 SessionView. SUBMISSION_UNCONFIRMED처럼 서버 응답이 없으면 null
         * @param liveField      이 단말이 지금 이 세션의 현장 입력(BLE·GPS)을 받고 있는가. 재실행 복원·시작 실패·활동 종료 뒤에는
         *                       false다. false인데 stage가 GPS_PENDING·ACTIVE이면 UI는 채굴·GPS 화면 대신 상태 조회 화면을 연다
         */
        void onSession(String sessionId, Stage stage, Storage storage, boolean hasTimelyProof, String reasonCode,
                       SessionViewDto view, boolean liveField);

        /** Core 계산 값(HP·남은 시간·GPS·관측 상태) */
        void onMiningDisplay(String sessionId, FieldSessionEngine.Display display);

        /** 시작 요청이 세션을 만들지 못했다. errorCode가 null이면 결과를 모른다(같은 requestId로 다시 보낼 수 있다) */
        void onStartError(String errorCode);

        /** COMPLETED의 실제 지급 결과. committedBalanceUnits는 GET /me/game의 잔액(조회 실패면 null) */
        void onReward(SessionViewDto view, Long committedBalanceUnits);
    }

    /** 현장 입력(BLE 스캔·위치 구독)을 켜고 끄는 Android 쪽 기능 */
    public interface FieldIo {
        void startFieldInputs(SensorTarget target);

        void stopFieldInputs();

        DeviceState currentDeviceState();
    }

    /** 새 UUID(requestId·eventId) */
    public interface Ids {
        String newUuid();
    }

    /** 확실하지 않은 서버 결과 뒤 다시 시도하는 간격(§5·통합 FR-F15와 같은 값을 쓴다. 제출·GPS·취소에 쓰는 것은 Core 결정) */
    static final long[] RETRY_DELAYS_MS = {5_000L, 30_000L, 120_000L, 300_000L};
    /** GPS 인증을 422 뒤 새 표본으로 다시 보낼 때 최소 간격(Core 결정, 서버 요청 폭주 방지) */
    static final long GPS_RETRY_MIN_INTERVAL_MS = 2_000L;
    /**
     * 서버가 처리 중(접수·검증·관측 대조·보상 대기)이라고 답한 세션을 다시 조회하는 간격(Core 결정).
     * 보통은 몇 초 안에 끝나므로 처음에는 짧게 묻고, 같은 단계가 이어지면 늘린다. 관측 대조는 최대 1시간까지 걸릴 수 있어 60초에서 멈춘다.
     * 단계가 바뀌면(예: COMPLETION_PENDING → REWARD_PENDING) 처음 간격부터 다시 센다.
     */
    static final long[] PENDING_REFRESH_DELAYS_MS = {2_000L, 3_000L, 5_000L, 10_000L, 30_000L, 60_000L};

    private final CoreServerApi api;
    private final Sink sink;
    private final FieldIo io;
    private final Ids ids;
    private final MonotonicClock clock;
    private final CoreRules rules;
    private final DistanceCalculator distance;
    private final ObservationQueue queue;
    private final CompletionEvidenceStore evidence;
    private final PendingStartRegistry pendingStart;
    private final OriginalSessionRegistry originals;
    private final ServerTimeTracker serverTime;
    /** 관측 A 전송(postObservations)을 실행하는 곳. Android에서는 별도 스레드다. 기본값은 호출한 스레드에서 바로 실행한다 */
    private final Executor observationSender;
    /** 전송 스레드가 끝낸 관측 요청의 결과. Core 스레드가 다음 tick에서 꺼내 큐에 반영한다 */
    private final ConcurrentLinkedQueue<SentBatch> sentBatches = new ConcurrentLinkedQueue<SentBatch>();

    private FieldSessionEngine engine;
    /** 이 engine의 활동 종료(정지·조건 성립·300초)를 이미 처리했는가. 종료는 tick 밖(광고·위치 입력)에서도 일어난다 */
    private boolean endHandled;
    /** 이 engine의 마지막 tick에서 본 Core 로컬 진행 상태. GPS_PENDING이거나 아직 tick 전이면 null */
    private MiningEvaluation.State lastMiningState;
    /** 이 engine 세션에 마지막으로 알린 Core 전용 단계(HP_ZERO_VERIFYING·EVIDENCE_SUBMITTING). 같은 단계는 한 번만 보낸다 */
    private Stage announcedLocalStage;
    /** 이 engine 세션에 대해 마지막으로 받은 서버 SessionView. Core 전용 단계를 알릴 때 마감 시각·저장 경계를 그대로 쓴다 */
    private SessionViewDto lastEngineView;
    private GpsAuthRequest gpsInFlight;
    private long gpsNextAttemptMs;
    private int gpsFailures;
    private final Map<String, Retry> submissions = new HashMap<String, Retry>();
    private final Map<String, CancelRequest> cancels = new HashMap<String, CancelRequest>();
    /** 결과를 아직 모르는 종료 보고. 값의 json은 처음 만든 본문이고 재전송 때 바꾸지 않는다 */
    private final Map<String, Retry> terminations = new HashMap<String, Retry>();
    /** 연구실 Mobile 업로드. 설정하지 않으면(null) Research 큐를 쓰지 않는다 */
    private ResearchUploader research;
    /** 서버가 처리 중이라고 답해서 다음 단계를 기다리며 다시 조회할 세션 */
    private final Map<String, PendingRefresh> pendingRefreshes = new HashMap<String, PendingRefresh>();

    private static final class PendingRefresh {
        /** 마지막으로 받은 처리 중 단계. 단계가 바뀌면 간격을 처음부터 다시 센다 */
        Stage stage;
        /** 이 단계를 연속으로 받은 횟수 */
        int count;
        long nextAttemptMs;
    }

    private static final class SentBatch {
        final ObservationBatch batch;
        final ApiResult<List<EventResult>> result;

        SentBatch(ObservationBatch batch, ApiResult<List<EventResult>> result) {
            this.batch = batch;
            this.result = result;
        }
    }

    private static final Executor RUN_IN_CALLER = new Executor() {
        @Override public void execute(Runnable r) { r.run(); }
    };

    private static final class Retry {
        final String json;
        int failures;
        long nextAttemptMs;

        Retry(String json) { this.json = json; }
    }

    public CoreSessionController(CoreServerApi api, Sink sink, FieldIo io, Ids ids, MonotonicClock clock,
                                 CoreRules rules, DistanceCalculator distance, ObservationQueue queue,
                                 CompletionEvidenceStore evidence, KeyValueStore keyValues,
                                 ServerTimeTracker serverTime) {
        this(api, sink, io, ids, clock, rules, distance, queue, evidence, keyValues, serverTime, RUN_IN_CALLER);
    }

    /**
     * @param observationSender 관측 A 요청을 실행할 곳. 관측 전송이 느려도 tick·BLE 입력·완료 근거 동결이 밀리지 않도록
     *                          Android에서는 별도 스레드를 넘긴다(PR #11 리뷰 P1). 큐 갱신은 언제나 Core 스레드에서 한다.
     */
    public CoreSessionController(CoreServerApi api, Sink sink, FieldIo io, Ids ids, MonotonicClock clock,
                                 CoreRules rules, DistanceCalculator distance, ObservationQueue queue,
                                 CompletionEvidenceStore evidence, KeyValueStore keyValues,
                                 ServerTimeTracker serverTime, Executor observationSender) {
        if (api == null || sink == null || io == null || ids == null || clock == null || rules == null
                || distance == null || queue == null || evidence == null || keyValues == null || serverTime == null
                || observationSender == null) {
            throw new IllegalArgumentException("필수 인자 누락");
        }
        this.observationSender = observationSender;
        this.api = api;
        this.sink = sink;
        this.io = io;
        this.ids = ids;
        this.clock = clock;
        this.rules = rules;
        this.distance = distance;
        this.queue = queue;
        this.evidence = evidence;
        this.pendingStart = new PendingStartRegistry(keyValues);
        this.originals = new OriginalSessionRegistry(keyValues);
        this.serverTime = serverTime;
    }

    // ---------------------------------------------------------------- UI 이벤트

    /**
     * START_MISSION. 결과를 모르는 옛 시작 요청이 있으면 UI의 requestId 대신 옛 요청을 같은 본문으로 다시 보낸다.
     * 진행 중인 현장 세션이 있으면 아무것도 하지 않는다(UI가 이미 시작 버튼을 막는다).
     */
    public void startMission(String sensorId, String uiRequestId) {
        startMission(sensorId, uiRequestId, null);
    }

    public void startMission(String sensorId, String uiRequestId, String listId) {
        if (engine != null && !engine.isActivityEnded()) return;
        StartAttemptRequest req = pendingStart.prepare(sensorId, uiRequestId, rules.getVersion(), listId);
        ApiResult<SessionViewDto> r = api.startAttempt(req);
        pendingStart.onResult(req, r);
        if (r.isSuccess() && r.getBody() != null && r.getBody().sessionId != null) {
            SessionViewDto view = r.getBody();
            originals.add(view.sessionId); // 시작 승인 즉시 영속(§4 원세션 복구)
            beginFieldSession(view);
            return;
        }
        if (r.isOutcomeUnknown() || r.isSuccess()) {
            sink.onStartError(null);
            return;
        }
        sink.onStartError(r.getErrorCode());
        if ("SESSION_ALREADY_OCCUPIED".equals(r.getErrorCode())) restore();
    }

    /** REQUEST_GPS_AUTH. 조건을 만족하는 표본이 있으면 바로 보낸다(tick에서도 자동으로 보낸다). */
    public void requestGpsAuth() {
        gpsNextAttemptMs = 0;
        maybeSendGps(nowMs());
    }

    /** REFRESH_ORIGINAL_SESSION */
    public void refresh(String sessionId) {
        if (isBlank(sessionId)) return;
        ApiResult<SessionViewDto> r = api.getAttempt(sessionId);
        if (r.isSuccess() && r.getBody() != null) applyView(r.getBody());
    }

    /** SUBMIT_ORIGINAL_PROOF. 이 단말에 정시 근거(FROZEN)가 있을 때만 같은 JSON을 보낸다. 새 근거는 만들지 않는다. */
    public void submitOriginal(String sessionId) {
        if (isBlank(sessionId)) return;
        StoredCompletion stored = evidence.load(sessionId);
        if (stored == null || stored.getState() != StoredCompletion.State.FROZEN) return;
        Retry retry = submissions.get(sessionId);
        if (retry == null) {
            retry = new Retry(stored.getSubmissionJson());
            submissions.put(sessionId, retry);
        }
        retry.nextAttemptMs = 0;
        sendSubmission(sessionId, retry, nowMs());
    }

    /** CANCEL_ORIGINAL_SESSION. 응답을 모르면 같은 requestId로 다시 보낸다. 결과는 서버 확정 상태로만 표시한다. */
    public void cancel(String sessionId) {
        if (isBlank(sessionId)) return;
        CancelRequest req = cancels.get(sessionId);
        if (req == null) {
            req = new CancelRequest(ids.newUuid());
            cancels.put(sessionId, req);
        }
        ApiResult<SessionViewDto> r = api.cancel(sessionId, req);
        if (!r.isOutcomeUnknown()) cancels.remove(sessionId);
        if (r.isSuccess() && r.getBody() != null) {
            applyView(r.getBody());
        } else {
            refresh(sessionId); // 409 COMPLETION_ALREADY_STORED 등: 서버의 현재 상태를 보여 준다
        }
    }

    /**
     * RESTORE_SESSIONS (앱 재실행·SESSION_ALREADY_OCCUPIED).
     * GET /me/game 뒤 로컬 미확인 ID와 activeSessionId를 중복 없이 각각 원세션 조회한다(§4).
     * 진행 중 세션이어도 현장 입력을 다시 켜지 않는다(완료 조건 전 종료 뒤 자동 채굴 재개 금지, FR-68).
     */
    /**
     * Research 업로드를 켠다(연구실 주소를 설정한 빌드에서만). 켜면 현장 세션의 대상 측정을 Research 큐에 넣고,
     * tick마다 한 건씩 보내며, 완료 근거 researchUploads[]에 이 세션 항목 상태를 넣는다.
     */
    public void setResearchUploader(ResearchUploader uploader) {
        this.research = uploader;
        if (engine != null) engine.setResearchStates(researchStates());
    }

    private FieldSessionEngine.ResearchStates researchStates() {
        final ResearchUploader r = research;
        if (r == null) return null;
        return new FieldSessionEngine.ResearchStates() {
            @Override public List<ResearchUploadState> forSession(String sessionId) {
                return r.statesForSession(sessionId);
            }
        };
    }

    public void restore() {
        ApiResult<GameStateDto> game = api.getGame();
        if (!game.isSuccess() || game.getBody() == null) return; // 인증·통신 문제: 로컬 ID는 지우지 않는다
        serverTime.update(game.getBody().serverNow);
        if (engine != null) engine.onServerTime(game.getBody().serverNow);
        for (String id : originals.sessionsToQuery(game.getBody().activeSessionId)) {
            ApiResult<SessionViewDto> r = api.getAttempt(id);
            if (!r.isSuccess() || r.getBody() == null) continue;
            SessionViewDto view = r.getBody();
            applyView(view);
            queue.resume(id);
            if (SessionStageMapper.canRetryFrozenSubmission(view) && !submissions.containsKey(id)) {
                StoredCompletion stored = evidence.load(id);
                if (stored != null && stored.getState() == StoredCompletion.State.FROZEN) {
                    Retry retry = new Retry(stored.getSubmissionJson());
                    submissions.put(id, retry);
                    sendSubmission(id, retry, nowMs());
                }
            }
        }
    }

    // ---------------------------------------------------------------- 현장 입력 (FieldIo가 부른다)

    public void onLocation(LocationSample sample) {
        if (engine != null) engine.onLocation(sample);
    }

    public FieldSessionEngine.AdResult onAdvertisement(AdvertisementInput input) {
        if (engine == null) return null;
        FieldSessionEngine.AdResult r = engine.onAdvertisement(input);
        if (r != null && r.measurement != null && research != null) {
            // 반복 광고·충돌·무효 측정은 큐가 거른다. 결과는 게임 진행과 상관없다(FR-83).
            research.offer(r.measurement, input.getMac(), input.getRssiDbm(), engine.getSessionId());
        }
        return r;
    }

    public void onDeviceState(DeviceState state) {
        if (engine != null) engine.onDeviceState(state);
    }

    // ---------------------------------------------------------------- 주기 처리

    /**
     * 다음 tick()까지 기다릴 시간(ms). 보통은 normalDelayMs이고, 300초 한도 직전에는 더 짧다
     * (FieldSessionEngine.recommendedTickDelayMs). tick을 예약하는 쪽(CoreUiAdapter)이 매번 이 값으로 예약한다.
     */
    public long nextTickDelayMs(long normalDelayMs) {
        return engine == null ? normalDelayMs : engine.recommendedTickDelayMs(normalDelayMs);
    }

    /** 0.5초 정도마다 부른다. 한도 직전에는 nextTickDelayMs()가 권하는 간격으로 부른다. */
    public void tick() {
        long now = nowMs();
        if (engine != null) {
            FieldSessionEngine current = engine;
            FieldSessionEngine.Display d = current.tick();
            lastMiningState = d.miningState;
            sink.onMiningDisplay(current.getSessionId(), d);
            // Core 전용 단계가 바뀌면 화면을 바꾼다. 두 경우를 구별한다(2026-12-01 확정 계약, UI-04~06).
            //   HP 0 + 현장 조건 부족 → HP_ZERO_VERIFYING(공통 실루엣·일반 안내)
            //   현장 조건 성립 + 근거 저장 → EVIDENCE_SUBMITTING(실루엣 없이 접수·검증·보상 대기)
            // HP 0과 동시에 조건이 성립하면 HP_ZERO_VERIFYING을 거치지 않는다. 서버의 접수·저장·보상 상태가 오면 그 값이 우선한다(present).
            Stage local = localStage(current.getSessionId());
            if (local != null && local != announcedLocalStage && lastEngineView != null) {
                announcedLocalStage = local;
                present(lastEngineView, SessionStageMapper.stageOf(lastEngineView));
            }
            if (d.activityEnded && !endHandled) {
                endHandled = true;
                onActivityEnded(current);
            }
            maybeSendGps(now);
        }
        for (Map.Entry<String, Retry> e : new HashMap<String, Retry>(submissions).entrySet()) {
            if (e.getValue().nextAttemptMs <= now) sendSubmission(e.getKey(), e.getValue(), now);
        }
        for (Map.Entry<String, Retry> e : new HashMap<String, Retry>(terminations).entrySet()) {
            if (e.getValue().nextAttemptMs <= now) sendTermination(e.getKey(), e.getValue(), now);
        }
        refreshPendingSessions(now);
        pumpObservations();
        if (research != null) research.pump();
    }

    /**
     * 서버가 처리 중이라고 답한 세션을 정해진 간격으로 다시 조회한다. 사용자가 "결과 확인"을 누르지 않아도
     * 보상 확정(COMPLETED)이나 실패가 화면에 반영되게 하려는 것이다.
     * 완료 근거의 결과를 아직 모르는 세션은 건너뛴다. 그때는 제출 재시도가 서버 상태를 가져온다.
     * 조회에 실패하면 같은 간격으로 다시 묻는다. 성공하면 applyView가 다음 간격을 정하거나(계속 처리 중) 목록에서 지운다.
     */
    private void refreshPendingSessions(long now) {
        for (Map.Entry<String, PendingRefresh> e : new HashMap<String, PendingRefresh>(pendingRefreshes).entrySet()) {
            String sessionId = e.getKey();
            PendingRefresh p = e.getValue();
            if (p.nextAttemptMs > now || submissions.containsKey(sessionId)) continue;
            p.nextAttemptMs = now + pendingDelay(p.count);
            refresh(sessionId);
        }
    }

    /** 받은 서버 단계에 맞춰 다시 조회할지 정한다. 처리 중이 아니면 조회를 멈춘다. */
    private void schedulePendingRefresh(String sessionId, Stage stage) {
        if (!SessionStageMapper.isServerProcessing(stage)) {
            pendingRefreshes.remove(sessionId);
            return;
        }
        PendingRefresh p = pendingRefreshes.get(sessionId);
        if (p == null) {
            p = new PendingRefresh();
            pendingRefreshes.put(sessionId, p);
        }
        if (p.stage != stage) {
            p.stage = stage;
            p.count = 0;
        }
        p.nextAttemptMs = nowMs() + pendingDelay(p.count);
        p.count++;
    }

    // ---------------------------------------------------------------- 조회

    /** 진행 중인 현장 세션 ID. 없으면 null. */
    public String getFieldSessionId() {
        return engine == null || engine.isActivityEnded() ? null : engine.getSessionId();
    }

    /** 이 단말에 정시 근거가 있는가 */
    public boolean hasTimelyProof(String sessionId) {
        StoredCompletion stored = sessionId == null ? null : evidence.load(sessionId);
        return stored != null && stored.getState() == StoredCompletion.State.FROZEN;
    }

    // ---------------------------------------------------------------- 내부

    private void beginFieldSession(SessionViewDto view) {
        try {
            engine = FieldSessionEngine.start(view, clock, rules, distance, io.currentDeviceState(), queue, evidence,
                    new FieldSessionEngine.EventIds() {
                        @Override public String next() { return ids.newUuid(); }
                    });
            engine.setResearchStates(researchStates());
        } catch (FieldSessionEngine.UnsupportedCoreRuleVersionException e) {
            engine = null; // 원세션 조회만 한다(§4)
        } catch (IllegalArgumentException e) {
            engine = null; // 응답에 필요한 값이 없다. 세션은 서버 상태만 보여 준다
        }
        endHandled = false;
        lastMiningState = null;
        announcedLocalStage = null;
        lastEngineView = null;
        gpsInFlight = null;
        gpsNextAttemptMs = 0;
        gpsFailures = 0;
        applyView(view);
        if (engine != null) io.startFieldInputs(engine.getTarget());
    }

    private void maybeSendGps(long now) {
        if (engine == null || engine.isActivityEnded() || engine.getPhase() != Phase.GPS_PENDING) {
            return;
        }
        if (now < gpsNextAttemptMs) return;
        GpsAuthRequest req = gpsInFlight != null ? gpsInFlight : engine.gpsAuthCandidate(ids.newUuid());
        if (req == null) return;
        gpsInFlight = req;
        String sessionId = engine.getSessionId();
        ApiResult<SessionViewDto> r = api.authenticateGps(sessionId, req);
        if (r.isOutcomeUnknown()) {
            gpsNextAttemptMs = now + delay(gpsFailures++); // 같은 requestId·같은 본문으로 다시 보낸다
            return;
        }
        gpsInFlight = null;
        gpsFailures = 0;
        if (r.isSuccess() && r.getBody() != null) {
            SessionViewDto view = r.getBody();
            if ("ACTIVE".equals(view.status) && engine != null && sessionId.equals(engine.getSessionId())) {
                try {
                    engine.onActiveResponse(view);
                } catch (IllegalArgumentException e) {
                    // activeAt이 없거나 모순되면 서버가 받아 줄 기준점을 만들 수 없다.
                    // 그래서 시작 응답 때처럼 현장 입력을 끄고, 세션은 서버 상태만 보여 준다.
                    io.stopFieldInputs();
                    engine = null;
                }
            }
            applyView(view);
            return;
        }
        gpsNextAttemptMs = now + GPS_RETRY_MIN_INTERVAL_MS;
        if (!"GPS_FIX_INVALID".equals(r.getErrorCode())) refresh(sessionId); // 만료 등: 서버 상태를 따른다
    }

    private void onActivityEnded(FieldSessionEngine e) {
        io.stopFieldInputs();
        FreezeResult f = e.getFreezeResult();
        if (f != null && f.isSubmittable()) {
            Retry retry = new Retry(f.getSubmissionJson());
            submissions.put(e.getSessionId(), retry);
            sendSubmission(e.getSessionId(), retry, nowMs());
            return;
        }
        String termination = e.terminationJson(ids.newUuid());
        if (termination != null) {
            // 완료 조건 전 정지: 서버에 종료를 알려 세션을 바로 닫는다(점유·예약 해제, 실패 원인 표시)
            Retry retry = new Retry(termination);
            terminations.put(e.getSessionId(), retry);
            sendTermination(e.getSessionId(), retry, nowMs());
            return;
        }
        refresh(e.getSessionId()); // 300초·LATE·다른 부팅: 서버 판정(SUBMISSION_GRACE→EXPIRED 등)을 보여 준다
    }

    private void sendTermination(String sessionId, Retry retry, long now) {
        ApiResult<SessionViewDto> r = api.terminate(sessionId, retry.json);
        if (r.isSuccess() && r.getBody() != null) {
            terminations.remove(sessionId);
            applyView(r.getBody());
            return;
        }
        if (r.isOutcomeUnknown()) {
            retry.nextAttemptMs = now + delay(retry.failures++); // 같은 requestId·같은 본문으로 다시 보낸다
        } else {
            // 409 SESSION_CLOSED(이미 닫힘·근거 접수됨)·422 TERMINATION_EVIDENCE_INVALID: 같은 본문을 다시 보내도 결과가 같다.
            // 서버 기한(ACTIVE 300초·제출 유예 600초)이 세션을 닫는다.
            terminations.remove(sessionId);
        }
        refresh(sessionId); // 어느 쪽이든 서버의 지금 상태를 보여 준다
    }

    private void sendSubmission(String sessionId, Retry retry, long now) {
        ApiResult<SessionViewDto> r = api.submitCompletion(sessionId, retry.json);
        if (r.isSuccess() && r.getBody() != null) {
            submissions.remove(sessionId);
            applyView(r.getBody());
            return;
        }
        if (r.isOutcomeUnknown()) {
            // 원세션의 저장이 확인될 때까지 동일한 동결 본문을 재시도한다.
            retry.nextAttemptMs = now + delay(retry.failures++);
            sink.onSession(sessionId, Stage.SUBMISSION_UNCONFIRMED, Storage.UNKNOWN, true, null, null,
                    isLiveField(sessionId));
            ApiResult<SessionViewDto> check = api.getAttempt(sessionId);
            if (check.isSuccess() && check.getBody() != null) {
                SessionViewDto view = check.getBody();
                if (!SessionStageMapper.canRetryFrozenSubmission(view)) {
                    submissions.remove(sessionId);
                    applyView(view);
                } else if (SessionStageMapper.stageOf(view) == Stage.RECEIVING) {
                    applyView(view);
                }
            }
            return;
        }
        // 409 SESSION_CLOSED·COMPLETION_ALREADY_STORED 등 확정 응답: 같은 본문을 자동으로 다시 보내지 않는다
        submissions.remove(sessionId);
        refresh(sessionId);
    }

    private void applyView(SessionViewDto view) {
        Stage stage = SessionStageMapper.stageOf(view);
        if (stage == null || view.sessionId == null) return;
        if (SessionStageMapper.storageOf(view, false) == Storage.CONFIRMED_STORED) {
            submissions.remove(view.sessionId);
        }
        serverTime.update(view.serverNow);
        if (isEngineSession(view.sessionId)) {
            engine.onServerTime(view.serverNow);
            lastEngineView = view;
        }
        present(view, stage);
        schedulePendingRefresh(view.sessionId, stage);
        if (!SessionStageMapper.isTerminal(stage)) return;
        if (engine != null && view.sessionId.equals(engine.getSessionId())) {
            if (!endHandled) io.stopFieldInputs();
            engine = null;
        }
        submissions.remove(view.sessionId);
        terminations.remove(view.sessionId);
        if (stage == Stage.COMPLETED && view.reward != null) {
            ApiResult<GameStateDto> game = api.getGame();
            Long balance = game.isSuccess() && game.getBody() != null ? game.getBody().balanceUnits : null;
            sink.onReward(view, balance);
        }
        originals.remove(view.sessionId); // 최종 결과를 화면에 반영한 뒤에만 지운다(§4)
    }

    /**
     * 서버 단계에 Core 검증 상태를 덧붙여 Sink로 보낸다. 서버 시각은 갱신하지 않는다(예전 SessionView를 다시 보일 때도 쓰기 때문).
     * 서버가 ACTIVE일 때만 Core 전용 단계(HP_ZERO_VERIFYING·EVIDENCE_SUBMITTING)로 바꾼다.
     * 서버가 그보다 뒤 단계(RECEIVING·COMPLETION_PENDING·보상 등)를 주면 서버 값을 그대로 쓴다.
     */
    private void present(SessionViewDto view, Stage serverStage) {
        if (serverStage == null || view.sessionId == null) return;
        Stage local = serverStage == Stage.ACTIVE ? localStage(view.sessionId) : null;
        Stage shown = local != null ? local : serverStage;
        Storage storage = SessionStageMapper.storageOf(view, submissions.containsKey(view.sessionId));
        sink.onSession(view.sessionId, shown, storage, hasTimelyProof(view.sessionId), view.reasonCode, view,
                isLiveField(view.sessionId));
    }

    private boolean isEngineSession(String sessionId) {
        return engine != null && sessionId != null && sessionId.equals(engine.getSessionId());
    }

    /** 이 단말이 지금 이 세션의 현장 입력을 받고 있는가(엔진이 있고 활동이 끝나지 않았다) */
    private boolean isLiveField(String sessionId) {
        return isEngineSession(sessionId) && !engine.isActivityEnded();
    }

    /**
     * 이 세션에 덧붙일 Core 전용 단계. 없으면 null(서버 단계를 그대로 쓴다).
     * CONDITION_MET이어도 정시 근거(FROZEN)를 저장하지 못했으면 덧붙이지 않는다. 그때는 제출할 근거가 없으므로 서버 판정을 그대로 보여 준다.
     */
    private Stage localStage(String sessionId) {
        if (!isEngineSession(sessionId) || lastMiningState == null) return null;
        switch (lastMiningState) {
            case HP_ZERO_VERIFYING:
                return Stage.HP_ZERO_VERIFYING;
            case CONDITION_MET:
                return hasTimelyProof(sessionId) ? Stage.EVIDENCE_SUBMITTING : null;
            default:
                return null;
        }
    }

    /**
     * 관측 A를 보낸다. HTTP 요청은 observationSender에서 실행하고, 결과는 sentBatches를 거쳐 Core 스레드에서 큐에 반영한다.
     * 큐는 응답을 기다리는 묶음이 있으면 다음 묶음을 만들지 않는다(poll이 null). 그래서 동시에 나가는 관측 요청은 하나뿐이다.
     */
    private void pumpObservations() {
        applySentBatches();
        final ObservationBatch batch = queue.poll();
        if (batch == null) return;
        try {
            observationSender.execute(new Runnable() {
                @Override public void run() {
                    ApiResult<List<EventResult>> r;
                    try {
                        r = api.postObservations(batch.getSessionId(), batch.getRequestJson());
                    } catch (RuntimeException e) {
                        r = ApiResult.transportFailure(); // 결과가 오지 않으면 큐가 이 묶음을 영영 기다리게 된다
                    }
                    sentBatches.add(new SentBatch(batch, r));
                }
            });
        } catch (RejectedExecutionException e) {
            sentBatches.add(new SentBatch(batch, ApiResult.<List<EventResult>>transportFailure()));
        }
        applySentBatches(); // 바로 실행하는 sender(테스트 기본값)면 이 tick에서 결과를 반영한다
    }

    /**
     * 이 컨트롤러를 버리기 전에 Core 스레드에서 부른다. 이미 끝난 관측 요청 결과는 반영하고,
     * 아직 응답을 기다리는 묶음은 결과를 모르는 실패로 돌린다. 그래야 같은 큐를 쓰는 다음 컨트롤러가 다시 보낼 수 있다.
     */
    public void close() {
        applySentBatches();
        queue.releaseInFlight();
    }

    private void applySentBatches() {
        SentBatch sent;
        while ((sent = sentBatches.poll()) != null) {
            ApiResult<List<EventResult>> r = sent.result;
            if (r.isSuccess()) {
                queue.onResults(sent.batch, r.getBody());
            } else if (r.getKind() == ApiResult.Kind.TRANSPORT_FAILURE) {
                queue.onTransportFailure(sent.batch);
            } else {
                queue.onHttpError(sent.batch, r.getHttpStatus());
            }
        }
    }

    private long nowMs() {
        return clock.elapsedRealtimeNanos() / 1_000_000L;
    }

    private static long delay(int failures) {
        return RETRY_DELAYS_MS[Math.min(failures, RETRY_DELAYS_MS.length - 1)];
    }

    private static long pendingDelay(int count) {
        return PENDING_REFRESH_DELAYS_MS[Math.min(count, PENDING_REFRESH_DELAYS_MS.length - 1)];
    }

    private static boolean isBlank(String s) {
        return s == null || s.isEmpty();
    }
}
