package com.senseloop.core.integration;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.AdvertisementProcessor;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.Measurement;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.ble.ServerTimeReference;
import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.SensorBindingDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.SettingsDto;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.DistanceCalculator;
import com.senseloop.core.session.GpsJudge;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.session.MiningEvaluation;
import com.senseloop.core.session.MiningRules;
import com.senseloop.core.session.MiningSession;
import com.senseloop.core.session.ObservationContext;
import com.senseloop.core.session.ObservationOutcome;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.PhaseClock;
import com.senseloop.core.session.PhaseTimeline;
import com.senseloop.core.session.ResearchUploadState;
import com.senseloop.core.session.SessionContext;
import com.senseloop.core.session.StopReason;
import com.senseloop.core.session.StrikeCue;
import com.senseloop.core.session.api.ObservationDto;
import com.senseloop.core.session.api.SessionDtoMapper;
import com.senseloop.core.session.api.TerminationJson;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.CompletionFreezer;
import com.senseloop.core.session.store.FreezeResult;

import java.util.Collections;
import java.util.List;

/**
 * 현장 세션 하나를 3~6단계 Core 코드로 진행하는 객체.
 *
 * 무엇인지: 서버 응답(시작·GPS 인증)과 기기 입력(위치 표본·BLE 광고·기기 상태)을 받아서, 앞 단계에서 만든
 *   PhaseClock·PhaseTimeline·MiningSession·ObservationQueue·CompletionFreezer를 정해진 순서로 부른다.
 * 왜 필요한지: 각 클래스의 사용법은 core README에 예시로만 있었다. 그래서 Android 코드가 그 순서를 직접 지키면
 *   실수하기 쉽다. 예를 들어 CONDITION_MET을 본 뒤에도 광고를 넣으면 GHOST 주장이 사라질 수 있다(5단계 README).
 *   이 객체가 순서를 한곳에서 지키고, Android 코드는 입력을 넘기고 결과만 화면·서버로 보낸다.
 * 어떻게 동작하는지:
 *   1) start(): 시작 응답(GPS_PENDING)을 처음 적용하는 순간 GPS_PENDING 기준점과 타임라인을 만든다.
 *   2) GPS_PENDING: 위치 표본을 기록하고, 일반 GPS 조건을 만족하는 최신 표본이 있으면 gpsAuthCandidate()가 인증 요청을 만든다.
 *      대상 광고를 보면 pre_active 관측으로 기록하고 관측 큐에 넣는다(FR-96).
 *   3) onActiveResponse(): GPS 인증 성공 응답을 처음 적용하는 순간 ACTIVE 기준점·타임라인·MiningSession·CompletionFreezer를 만든다.
 *      같은 응답을 다시 받아도 기준점을 바꾸지 않는다(API v1.3 §5 "중복 응답으로 기준점을 재설정하지 않는다").
 *   4) ACTIVE: 광고마다 타격을 판정하고 관측 큐에 넣는다. tick()은 HP·남은 시간을 계산한다.
 *      CONDITION_MET이 되면 BLE_CALLBACK_SETTLE_MS 동안 늦게 도착하는 콜백을 기다린 뒤 완료 근거를 동결한다.
 *      기다리는 동안 스캔 시각이 조건 성립 시각 이하인 광고는 반영하고, 그보다 늦게 스캔한 광고는 받지 않는다.
 *      동결한 뒤로는 광고·위치를 받지 않는다(새 활동은 조건 성립 시각에서 끝난다, FR-30).
 *
 * 하지 않는 일: 서버 호출, 스레드, 재실행 복원(완료 조건 전 종료 뒤에는 자동 채굴을 재개하지 않으므로 이 객체를 다시 만들지 않는다, F3 FR-68).
 *   Research 업로드를 켰으면 동결 순간의 이 세션 Research 항목 상태를 넘기고, 꺼져 있으면 빈 목록을 넘긴다. 종료 보고는 본문(terminationJson)만 만들고, 전송은 CoreSessionController가 한다.
 * 스레드: 한 스레드에서만 부른다(ObservationQueue와 같은 스레드).
 */
public final class FieldSessionEngine {

    /**
     * 완료 조건이 성립한 뒤 근거를 동결하기 전에 기다리는 시간(ms).
     * 무엇인지: BLE 콜백이 스캔 시각보다 늦게 Core 스레드에 도착할 수 있는 시간의 상한으로 잡은 값이다.
     * 왜 필요한지: 명세(API v1.3 §6, 기능2 FR-11 4항)는 후보와 같은 밀리초까지의 관측을 반영한 뒤 동결하라고 정한다.
     *   그런데 tick()·위치·기기 상태 입력이 늦은 콜백보다 먼저 처리되면, 바로 동결할 경우 그 관측이 버려진다(PR #9 리뷰 P1-2).
     * 값: 스캔 설정이 reportDelay 0이라 콜백 지연은 보통 이보다 훨씬 짧다고 본다. 명세에 없는 Core 내부 값이며 현장 시험으로 확인해야 한다.
     */
    static final long BLE_CALLBACK_SETTLE_MS = 1_000L;

    /**
     * ACTIVE 한도(300초)보다 이만큼 앞선 시각부터는 기다리지 않고 동결한다.
     * 무엇인지: 동결을 시작해서 근거 저장을 마칠 때까지 필요한 여유다. 기다리다가 저장이 300초를 넘으면 정시 근거가 아니게 된다(LATE).
     * 왜 이 값인지: 한도 가까이에서는 tick을 FINAL_TICK_INTERVAL_MS(50ms)마다 부르므로(recommendedTickDelayMs),
     *   동결은 예정 시각보다 최대 50ms 늦게 시작한다. 나머지 150ms를 저장 시간과 스레드 지연으로 남겼다.
     *   예전 값(1,000ms)은 tick이 0.5초마다만 온다고 보고 잡은 값이라, 299초 이후에 성립한 조건은 기다리지 않고 바로 동결했다(PR #9 리뷰).
     * 한계: 지금 근거 저장소는 메모리라 빠르다. 저장소를 Room 등으로 바꾸면 저장 시간을 다시 재고 이 값을 확인해야 한다(Core 추정값, 명세에 없음).
     */
    static final long FREEZE_SAFETY_MARGIN_MS = 200L;

    /** 한도 가까이(FINAL_TICK_WINDOW_MS 이내)에서 권하는 tick 간격(ms). 조건 성립과 동결 예정 시각을 늦게 알아채지 않게 한다. */
    public static final long FINAL_TICK_INTERVAL_MS = 50L;

    /**
     * ACTIVE 남은 시간이 이 값 이하이면 tick을 FINAL_TICK_INTERVAL_MS마다 부르길 권한다.
     * BLE_CALLBACK_SETTLE_MS + FREEZE_SAFETY_MARGIN_MS(1,200ms)보다 길어야 한다. 그래야 대기 시간이 한도에 걸리는 경우가 모두 이 구간 안에 든다.
     */
    static final long FINAL_TICK_WINDOW_MS = 3_000L;

    /** 세션 안에서 고유한 관측 eventId를 만든다. Android에서는 UUID.randomUUID().toString(). */
    public interface EventIds {
        String next();
    }

    /** 세션의 coreRuleVersion을 이 앱이 지원하지 않는다. 새 근거를 만들지 않는다(API v1.3 §4 시작 버전 가드). */
    public static final class UnsupportedCoreRuleVersionException extends IllegalStateException {
        public UnsupportedCoreRuleVersionException(String version) {
            super("지원하지 않는 coreRuleVersion: " + version);
        }
    }

    /** 광고 한 건의 처리 결과. 대상 광고가 아니면 onAdvertisement()가 null을 돌려준다. */
    /** 완료 근거를 동결할 때 넣을 Research 항목 상태를 주는 곳(ResearchUploader). 없으면 빈 목록을 넣는다. */
    public interface ResearchStates {
        List<ResearchUploadState> forSession(String sessionId);
    }

    private ResearchStates researchStates;

    /** Research 업로드를 켰을 때 CoreSessionController가 넘긴다. 동결 순간의 이 세션 항목 상태가 researchUploads[]가 된다. */
    public void setResearchStates(ResearchStates states) {
        this.researchStates = states;
    }

    public static final class AdResult {
        public final String eventId;
        public final Phase phase;
        /** GPS_PENDING 관측이면 null */
        public final ObservationOutcome.HitDecision hitDecision;
        /** 재생할 타격 연출. 피해는 없다. 없으면 null */
        public final StrikeCue strikeCue;
        /** 구조 파싱에 성공한 측정 기록(Research 큐에 넘긴다). 파싱에 실패했으면 null */
        public final Measurement measurement;

        AdResult(String eventId, Phase phase, ObservationOutcome.HitDecision hitDecision, StrikeCue strikeCue,
                 Measurement measurement) {
            this.eventId = eventId;
            this.phase = phase;
            this.hitDecision = hitDecision;
            this.strikeCue = strikeCue;
            this.measurement = measurement;
        }
    }

    /**
     * 화면에 보낼 값. HP와 일반 진행 정보만 담는다.
     * 엄격 GPS·negative·GHOST 조건은 넣지 않는다(API v1.3 §4 "공개 설정과 Core 전용 설정", OP-12).
     */
    public static final class Display {
        public final Phase phase;
        public final int hp;
        public final int maxHp;
        public final int pickaxeLevel;
        /** 지금 최신 표본이 일반 GPS 조건(50m·30m·30초)을 만족하는가 */
        public final boolean validGps;
        /** 이 세션에서 대상 광고를 관측했는가 */
        public final boolean targetObserved;
        /** 마지막 대상 광고의 구조 파싱 성공 여부 */
        public final boolean packetParsed;
        /** 마지막 대상 광고의 온도·CO₂·시각이 모두 유효한가 */
        public final boolean measurementValid;
        /** GPS_PENDING은 GPS 인증 기한까지, ACTIVE는 300초까지 남은 ms. 모르면 null */
        public final Long remainingMs;
        /** ACTIVE의 Core 로컬 진행 상태. GPS_PENDING이면 null */
        public final MiningEvaluation.State miningState;
        /** 새 활동을 더 받지 않는가(조건 성립·정지·300초) */
        public final boolean activityEnded;

        Display(Phase phase, int hp, int maxHp, int pickaxeLevel, boolean validGps, boolean targetObserved,
                boolean packetParsed, boolean measurementValid, Long remainingMs,
                MiningEvaluation.State miningState, boolean activityEnded) {
            this.phase = phase;
            this.hp = hp;
            this.maxHp = maxHp;
            this.pickaxeLevel = pickaxeLevel;
            this.validGps = validGps;
            this.targetObserved = targetObserved;
            this.packetParsed = packetParsed;
            this.measurementValid = measurementValid;
            this.remainingMs = remainingMs;
            this.miningState = miningState;
            this.activityEnded = activityEnded;
        }
    }

    private final MonotonicClock clock;
    private final CoreRules rules;
    private final DistanceCalculator distance;
    private final SessionContext context;
    private final SensorTarget target;
    private final double sensorLatitude;
    private final double sensorLongitude;
    private final SettingsDto settings;
    private final MiningRules miningRules;
    private final ObservationQueue queue;
    private final CompletionEvidenceStore evidenceStore;
    private final EventIds eventIds;
    private final Long gpsDeadlineEpochMs;
    private final PhaseTimeline pendingTimeline;

    private ServerTimeReference serverTime;
    private PhaseClock activeClock;
    private PhaseTimeline activeTimeline;
    private MiningSession mining;
    private CompletionFreezer freezer;
    private FreezeResult freezeResult;
    private MiningEvaluation lastEvaluation;
    private boolean activityEnded;
    private DeviceState deviceState;
    private LocationSample lastSample;
    private BleObservation lastTargetObservation;

    private FieldSessionEngine(MonotonicClock clock, CoreRules rules, DistanceCalculator distance,
                               SessionContext context, SensorTarget target, double sensorLatitude,
                               double sensorLongitude, SettingsDto settings, MiningRules miningRules,
                               ObservationQueue queue, CompletionEvidenceStore evidenceStore, EventIds eventIds,
                               Long gpsDeadlineEpochMs, ServerTimeReference serverTime, long startedAtEpochMs,
                               DeviceState initialState) {
        this.clock = clock;
        this.rules = rules;
        this.distance = distance;
        this.context = context;
        this.target = target;
        this.sensorLatitude = sensorLatitude;
        this.sensorLongitude = sensorLongitude;
        this.settings = settings;
        this.miningRules = miningRules;
        this.queue = queue;
        this.evidenceStore = evidenceStore;
        this.eventIds = eventIds;
        this.gpsDeadlineEpochMs = gpsDeadlineEpochMs;
        this.serverTime = serverTime;
        this.deviceState = initialState;
        PhaseClock pendingClock = PhaseClock.anchoredAt(Phase.GPS_PENDING, startedAtEpochMs, clock.bootId(), serverTime);
        this.pendingTimeline = new PhaseTimeline(pendingClock, rules, sensorLatitude, sensorLongitude, distance,
                initialState, false);
    }

    /**
     * 시작 응답(201, status=GPS_PENDING)을 처음 적용한다. GPS_PENDING 기준점은 응답의 startedAt이다.
     *
     * @throws UnsupportedCoreRuleVersionException 세션의 coreRuleVersion이 rules.getVersion()과 다름
     * @throws IllegalArgumentException            응답에 필요한 값(sensorBinding·settings·serverNow·startedAt)이 없거나
     *                                             status가 GPS_PENDING이 아니거나 startedAt이 serverNow보다 늦음
     */
    public static FieldSessionEngine start(SessionViewDto view, MonotonicClock clock, CoreRules rules,
                                           DistanceCalculator distance, DeviceState initialState,
                                           ObservationQueue queue, CompletionEvidenceStore evidenceStore,
                                           EventIds eventIds) {
        if (view == null || clock == null || rules == null || distance == null || initialState == null
                || queue == null || evidenceStore == null || eventIds == null) {
            throw new IllegalArgumentException("필수 인자 누락");
        }
        if (!"GPS_PENDING".equals(view.status)) throw new IllegalArgumentException("시작 응답이 GPS_PENDING이 아니다");
        if (!rules.getVersion().equals(view.coreRuleVersion)) {
            throw new UnsupportedCoreRuleVersionException(view.coreRuleVersion);
        }
        SensorBindingDto b = view.sensorBinding;
        SettingsDto s = view.settings;
        if (b == null || b.labId == null || b.bleName == null || b.packetType == null
                || b.latitude == null || b.longitude == null) {
            throw new IllegalArgumentException("sensorBinding 누락");
        }
        if (s == null || s.version == null || s.ruleVersion == null || s.initialHp == null
                || s.miningDamageUnitsPerMs == null || s.minBleAnimationIntervalMs == null
                || s.pickaxeLevel == null) {
            throw new IllegalArgumentException("settings 누락");
        }
        if (view.sessionId == null || view.sensorId == null) throw new IllegalArgumentException("sessionId·sensorId");
        long now = clock.elapsedRealtimeNanos();
        ServerTimeReference ref = referenceOf(view, now, clock.bootId());
        if (ref == null) throw new IllegalArgumentException("serverNow 누락");
        Long startedAt = Rfc3339.parseEpochMs(view.startedAt);
        if (startedAt == null) throw new IllegalArgumentException("startedAt 누락");
        SessionContext ctx = new SessionContext(view.sessionId, view.sensorId, s.version, s.ruleVersion,
                view.coreRuleVersion);
        SensorTarget target = new SensorTarget(b.labId, b.bleName, PacketType.valueOf(b.packetType));
        MiningRules mining = MiningRules.fromSettings(s.initialHp, s.miningDamageUnitsPerMs,
                s.minBleAnimationIntervalMs, s.pickaxeLevel);
        return new FieldSessionEngine(clock, rules, distance, ctx, target, b.latitude, b.longitude, s, mining,
                queue, evidenceStore, eventIds, Rfc3339.parseEpochMs(view.gpsDeadlineAt), ref, startedAt, initialState);
    }

    // ---------------------------------------------------------------- 서버 응답

    /**
     * GPS 인증 성공 응답(status=ACTIVE)을 처음 적용한다. ACTIVE 기준점은 응답의 activeAt이다.
     * 이미 ACTIVE면 아무것도 바꾸지 않는다.
     *
     * @return 이번 호출로 ACTIVE를 시작했으면 true
     * @throws IllegalArgumentException activeAt이 없거나 serverNow보다 늦음. 이때 엔진 상태는 바뀌지 않는다
     */
    public boolean onActiveResponse(SessionViewDto view) {
        if (activeTimeline != null) return false;
        if (view == null || !context.getSessionId().equals(view.sessionId)) {
            throw new IllegalArgumentException("다른 세션의 응답");
        }
        if (!"ACTIVE".equals(view.status)) throw new IllegalArgumentException("ACTIVE 응답이 아니다");
        long now = clock.elapsedRealtimeNanos();
        String boot = clock.bootId();
        Long activeAt = Rfc3339.parseEpochMs(view.activeAt);
        if (activeAt == null) throw new IllegalArgumentException("activeAt 누락");
        ServerTimeReference ref = referenceOf(view, now, boot);
        if (ref == null) ref = serverTime;
        PhaseClock activeAnchor = PhaseClock.anchoredAt(Phase.ACTIVE, activeAt, boot, ref); // 검사가 끝난 뒤에 상태를 바꾼다
        serverTime = ref;
        activeClock = activeAnchor;
        activeTimeline = new PhaseTimeline(activeClock, rules, sensorLatitude, sensorLongitude, distance,
                deviceState, pendingTimeline.isSessionTargetObserved());
        mining = new MiningSession(activeTimeline, miningRules);
        final PhaseClock anchor = activeClock;
        freezer = new CompletionFreezer(context, rules, evidenceStore, new CompletionFreezer.ActiveOffsetClock() {
            @Override public Long nowOffsetMs() {
                return anchor.offsetMs(clock.elapsedRealtimeNanos(), clock.bootId());
            }
        });
        // GPS 인증에 쓴 표본은 ACTIVE 기준점 직전에 받은 것이다. 신선하면 첫 표본으로 쓴다
        // (API v1.3 §6 예시 f0: sampledOffsetMs=0, fixAgeMs=1000).
        if (lastSample != null) activeTimeline.applyLocation(lastSample, now, boot);
        return true;
    }

    /** 원세션 조회 등으로 새 serverNow를 받았을 때 서버 시각 기준점만 갱신한다. 단계 기준점은 바꾸지 않는다(§4). */
    public void onServerTime(String serverNow) {
        if (serverNow == null) return;
        long now = clock.elapsedRealtimeNanos();
        serverTime = new ServerTimeReference(Rfc3339.parseEpochMs(serverNow), now, clock.bootId());
    }

    // ---------------------------------------------------------------- 기기 입력

    /** 위치 표본. 활동이 끝났으면 null. */
    public PhaseTimeline.FixResult onLocation(LocationSample sample) {
        if (sample == null) throw new IllegalArgumentException("sample");
        if (activityEnded) return null;
        if (activeTimeline != null && endIfConditionMet()) return null;
        PhaseTimeline.FixResult r = current().applyLocation(sample, clock.elapsedRealtimeNanos(), clock.bootId());
        if (r == PhaseTimeline.FixResult.APPLIED) lastSample = sample;
        return r;
    }

    /** 기기 상태가 바뀌었을 때(Bluetooth·권한·전경·위치 서비스·스캔). */
    public void onDeviceState(DeviceState state) {
        if (state == null) throw new IllegalArgumentException("state");
        if (state.equals(deviceState)) return;
        if (activeTimeline != null && !activityEnded) endIfConditionMet();
        deviceState = state;
        if (activityEnded) return;
        current().applyDeviceState(state, clock.elapsedRealtimeNanos(), clock.bootId());
    }

    /**
     * BLE 광고 한 건. 대상 광고면 관측을 기록하고 관측 큐에 넣는다.
     *
     * @return 대상 광고가 아니거나, 시각을 정할 수 없거나, 활동이 끝났으면 null
     */
    public AdResult onAdvertisement(AdvertisementInput input) {
        if (input == null) throw new IllegalArgumentException("input");
        if (activityEnded) return null;
        long now = clock.elapsedRealtimeNanos();
        String boot = clock.bootId();
        Long reflectAtOffset = null;
        if (activeTimeline != null) {
            Long nowOffset = activeClock.offsetMs(now, boot);
            if (nowOffset == null) {
                activityEnded = true;
                return null;
            }
            MiningEvaluation ev = mining.evaluate(nowOffset);
            if (ev.isConditionMet()) {
                // 조건은 성립했지만 아직 동결 전이다(늦은 콜백을 기다리는 중).
                // 스캔 시각이 조건 성립 시각 이하인 광고만 반영한다. 그보다 늦게 스캔한 광고는 받지 않는다.
                Long adAt = activeClock.offsetMs(input.getElapsedRealtimeNanos(), boot);
                if (adAt == null || adAt > ev.getConditionMetOffsetMs()) {
                    evaluateAndMaybeFreeze(nowOffset);
                    return null;
                }
                reflectAtOffset = nowOffset;
            } else if (endIfConditionMet()) {
                return null; // 정지·300초 초과
            }
        }
        BleObservation obs = AdvertisementProcessor.process(target, input, serverTime.estimateServerNowMs(now, boot));
        if (!obs.isTargetObserved()) return null;
        String eventId = eventIds.next();
        if (activeTimeline == null) {
            ObservationContext ctx = pendingTimeline.recordTargetObservation(input.getElapsedRealtimeNanos(), boot);
            if (ctx == null) return null;
            lastTargetObservation = obs;
            enqueue(eventId, obs, ctx);
            return new AdResult(eventId, Phase.GPS_PENDING, null, null, obs.getMeasurement());
        }
        ObservationOutcome out = mining.onAdvertisement(eventId, obs, input.getElapsedRealtimeNanos(), boot);
        if (out == null || out.getContext() == null) return null;
        lastTargetObservation = obs;
        enqueue(eventId, obs, out.getContext());
        // 조건 성립 시각까지의 관측을 반영했으니 다시 판정한다. GHOST였다면 이 관측 때문에 제외될 수 있다.
        // 대기 시간이 끝났으면 여기서 동결하고, 아니면 다음 입력이나 tick()에서 동결한다.
        if (reflectAtOffset != null) evaluateAndMaybeFreeze(reflectAtOffset);
        return new AdResult(eventId, Phase.ACTIVE, out.getHitDecision(), out.getStrikeCue(), obs.getMeasurement());
    }

    // ---------------------------------------------------------------- 판단

    /**
     * GPS_PENDING에서 보낼 GPS 인증 요청. 최신 표본이 일반 GPS 조건을 만족할 때만 만든다(F3 FR-10 1항 "유효 위치 표본").
     * measuredAt은 표본 시각을 서버 시각 기준점으로 바꾼 값(추정 서버 시각 − 표본 나이)이다. 단말 벽시계를 쓰지 않는다(Core 결정).
     *
     * @return 조건을 만족하는 표본이 없거나 ACTIVE면 null
     */
    public GpsAuthRequest gpsAuthCandidate(String requestId) {
        if (activeTimeline != null || lastSample == null) return null;
        long now = clock.elapsedRealtimeNanos();
        Long ageMs = sampleAgeMs(now);
        if (ageMs == null) return null;
        double d = distance.distanceMeters(sensorLatitude, sensorLongitude, lastSample.getLatitude(),
                lastSample.getLongitude());
        if (!GpsJudge.isGeneral(rules, d, lastSample.getAccuracyMeters(), ageMs)) return null;
        Long serverNow = serverTime.estimateServerNowMs(now, clock.bootId());
        if (serverNow == null) return null;
        return new GpsAuthRequest(requestId, lastSample.getLatitude(), lastSample.getLongitude(),
                lastSample.getAccuracyMeters(), ApiFormats.rfc3339UtcMillis(serverNow - ageMs), ageMs);
    }

    /**
     * 화면 갱신 주기(예: 0.5초)마다 부른다. ACTIVE에서 완료 조건이 성립하고 대기 시간(BLE_CALLBACK_SETTLE_MS)이 지났으면 이 안에서 완료 근거를 동결한다.
     * 동결 결과는 getFreezeResult()로 읽는다.
     */
    public Display tick() {
        long now = clock.elapsedRealtimeNanos();
        String boot = clock.bootId();
        boolean validGps = currentGeneralGps(now);
        if (activeTimeline == null) {
            Long serverNow = serverTime.estimateServerNowMs(now, boot);
            Long remaining = gpsDeadlineEpochMs == null || serverNow == null ? null
                    : Math.max(0L, gpsDeadlineEpochMs - serverNow);
            return display(Phase.GPS_PENDING, miningRules.getInitialHp(), validGps,
                    pendingTimeline.isSessionTargetObserved(), remaining, null);
        }
        Long offset = activeClock.offsetMs(now, boot);
        if (offset == null) {
            // 다른 부팅: 이 세션에 새 근거를 이어 붙이지 않는다(§5 재실행과 재부팅)
            activityEnded = true;
            return display(Phase.ACTIVE, lastEvaluation == null ? miningRules.getInitialHp()
                    : lastEvaluation.getHp().getDisplayHp(), false, activeTimeline.isSessionTargetObserved(), null,
                    lastEvaluation == null ? null : lastEvaluation.getState());
        }
        if (!activityEnded) evaluateAndMaybeFreeze(offset);
        MiningEvaluation ev = lastEvaluation;
        long remaining = Math.max(0L, rules.getActiveLimitMs() - offset);
        return display(Phase.ACTIVE, ev.getHp().getDisplayHp(), validGps && !activityEnded,
                activeTimeline.isSessionTargetObserved(), remaining, ev.getState());
    }

    // ---------------------------------------------------------------- 조회

    public String getSessionId() { return context.getSessionId(); }
    public SessionContext getContext() { return context; }
    public SensorTarget getTarget() { return target; }
    public Phase getPhase() { return activeTimeline == null ? Phase.GPS_PENDING : Phase.ACTIVE; }
    public boolean isActivityEnded() { return activityEnded; }

    /**
     * 다음 tick()까지 기다릴 시간(ms)을 권한다.
     * ACTIVE이고 활동이 끝나지 않았으며 남은 시간이 FINAL_TICK_WINDOW_MS 이하이면 FINAL_TICK_INTERVAL_MS와 normalDelayMs 중 작은 값이다.
     * 그 밖에는 normalDelayMs를 그대로 돌려준다.
     * 왜 필요한지: 300초 한도 직전에는 동결 예정 시각과 한도 사이가 FREEZE_SAFETY_MARGIN_MS(200ms)뿐이다.
     *   tick이 0.5초마다만 오면 예정 시각을 지나쳐 저장이 300초를 넘을 수 있다.
     */
    public long recommendedTickDelayMs(long normalDelayMs) {
        if (activeTimeline == null || activityEnded) return normalDelayMs;
        Long offset = activeClock.offsetMs(clock.elapsedRealtimeNanos(), clock.bootId());
        if (offset == null) return normalDelayMs;
        if (rules.getActiveLimitMs() - offset > FINAL_TICK_WINDOW_MS) return normalDelayMs;
        return Math.min(normalDelayMs, FINAL_TICK_INTERVAL_MS);
    }
    public SettingsDto getSettings() { return settings; }

    /** 완료 근거 동결 결과. 아직 조건이 성립하지 않았으면 null. FROZEN이면 getSubmissionJson()을 그대로 제출한다. */
    public FreezeResult getFreezeResult() { return freezeResult; }

    /** 조건 성립 전에 활동이 멈춘 원인(실제 이탈·권한·Bluetooth·스캔·전경). 없으면 null. */
    public StopReason getStopReason() {
        return lastEvaluation == null ? null : lastEvaluation.getStopReason();
    }

    /**
     * 비정상 종료 보고 본문(TerminationJson). 보고할 정지가 아니면 null이다.
     *
     * 보고하는 경우: ACTIVE에서 완료 조건이 성립하기 전에 정지(STOPPED)했고, 정지 시각이 300초 한도 안이다.
     * 보고하지 않는 경우와 이유:
     *   - GPS_PENDING: Core는 이 단계에서 정지를 판단하지 않는다(센서로 걸어가는 중). 180초 기한은 서버가 관리한다.
     *   - 조건 성립·근거 동결: 종료가 아니라 기존 근거의 제출·복구로 간다(F3 FR-14 2항).
     *   - 300초 초과·다른 부팅: 서버가 기한으로 판정한다. 한도 뒤 시각은 서버가 받지 않는다.
     *   - 위치 서비스 OFF: Core는 종료가 아니라 누적 정지로 다룬다(StopReason에 없음).
     */
    public String terminationJson(String requestId) {
        if (activeTimeline == null || !activityEnded || freezeResult != null || lastEvaluation == null) return null;
        if (lastEvaluation.getState() != MiningEvaluation.State.STOPPED) return null;
        StopReason reason = lastEvaluation.getStopReason();
        Long stopOffset = lastEvaluation.getStopOffsetMs();
        if (reason == null || stopOffset == null || !activeTimeline.isWithinActiveLimit(stopOffset)) return null;
        return TerminationJson.write(requestId, reason, activeTimeline.contextAt(stopOffset));
    }

    // ---------------------------------------------------------------- 내부

    private PhaseTimeline current() {
        return activeTimeline != null ? activeTimeline : pendingTimeline;
    }

    /**
     * 조건 성립 시각 c에 대해 동결할 시각.
     * 보통은 c + BLE_CALLBACK_SETTLE_MS다. 다만 그 시각이 300초 한도에 너무 가까우면 한도 − 여유분(299,800ms)에서 동결한다.
     * c 자체가 이미 그보다 늦으면 기다리지 않는다(c에서 바로 동결). 그 뒤에 도착한 같은 밀리초 콜백은 반영할 수 없다.
     * 300초 직전에 도착한 콜백은 저장할 시간이 없으므로, 이 경계는 어떤 방식으로도 없앨 수 없다.
     */
    private long freezeDeadlineOffset(long conditionMetOffsetMs) {
        long latestSafe = rules.getActiveLimitMs() - FREEZE_SAFETY_MARGIN_MS;
        return Math.max(conditionMetOffsetMs, Math.min(conditionMetOffsetMs + BLE_CALLBACK_SETTLE_MS, latestSafe));
    }

    /**
     * 입력을 받기 전에 확인한다. 동결 시각이 지났으면 먼저 동결하고, 그 입력은 받지 않는다.
     * 조건이 성립했지만 아직 대기 중이면 false를 돌려준다. 그 입력은 조건 성립 뒤의 일이라 판정 결과를 바꾸지 않는다.
     */
    private boolean endIfConditionMet() {
        Long offset = activeClock.offsetMs(clock.elapsedRealtimeNanos(), clock.bootId());
        if (offset == null) {
            activityEnded = true;
            return true;
        }
        evaluateAndMaybeFreeze(offset);
        return activityEnded;
    }

    private void evaluateAndMaybeFreeze(long offset) {
        MiningEvaluation ev = mining.evaluate(offset);
        lastEvaluation = ev;
        switch (ev.getState()) {
            case CONDITION_MET:
                // 같은 밀리초 관측의 콜백이 아직 오지 않았을 수 있다. 대기 시간이 지나기 전에는 동결하지 않는다.
                if (offset < freezeDeadlineOffset(ev.getConditionMetOffsetMs())) break;
                activityEnded = true;
                freezeResult = freezer.freeze(mining, queue.pendingPhaseEventIds(context.getSessionId()),
                        researchStates == null ? Collections.<ResearchUploadState>emptyList()
                                : researchStates.forSession(context.getSessionId()));
                break;
            case STOPPED:
            case TIME_LIMIT_REACHED:
                activityEnded = true;
                break;
            default:
                break;
        }
    }

    private void enqueue(String eventId, BleObservation obs, ObservationContext ctx) {
        ObservationDto dto = SessionDtoMapper.toObservationDto(eventId, context.getSensorId(),
                context.getRuleVersion(), obs, ctx);
        queue.enqueue(context.getSessionId(), dto, ctx);
    }

    private boolean currentGeneralGps(long nowNanos) {
        if (lastSample == null) return false;
        Long age = sampleAgeMs(nowNanos);
        if (age == null) return false;
        double d = distance.distanceMeters(sensorLatitude, sensorLongitude, lastSample.getLatitude(),
                lastSample.getLongitude());
        return GpsJudge.isGeneral(rules, d, lastSample.getAccuracyMeters(), age);
    }

    /** 표본 나이(ms, 올림). 표본 시각이 지금보다 늦으면 null. */
    private Long sampleAgeMs(long nowNanos) {
        long diff = nowNanos - lastSample.getSampleElapsedRealtimeNanos();
        if (diff < 0) return null;
        return (diff + 999_999L) / 1_000_000L;
    }

    private Display display(Phase phase, int hp, boolean validGps, boolean targetObserved, Long remainingMs,
                            MiningEvaluation.State state) {
        boolean parsed = lastTargetObservation != null && lastTargetObservation.isPacketParsed();
        boolean valid = lastTargetObservation != null && lastTargetObservation.getMeasurement() != null
                && lastTargetObservation.getMeasurement().hasAllRequiredFieldsValid();
        return new Display(phase, hp, miningRules.getInitialHp(), miningRules.getPickaxeLevel(), validGps,
                targetObserved, parsed, valid, remainingMs, state, activityEnded);
    }

    private static ServerTimeReference referenceOf(SessionViewDto view, long nowNanos, String bootId) {
        Long serverNow = Rfc3339.parseEpochMs(view.serverNow);
        return serverNow == null ? null : new ServerTimeReference(serverNow, nowNanos, bootId);
    }
}
