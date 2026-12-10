package kr.ac.cbnu.senseloop.corebridge;

import android.os.Handler;
import android.os.HandlerThread;
import android.widget.Toast;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.integration.CoreSessionController;
import com.senseloop.core.integration.FieldSessionEngine;
import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.MonotonicClock;
import com.senseloop.core.integration.ServerTimeTracker;
import com.senseloop.core.integration.SessionStageMapper;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.api.RewardDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.DistanceCalculator;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;

import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;
import kr.ac.cbnu.senseloop.UiSessionPolicy;

/**
 * UiIntegrationContract의 Core(01) 몫 구현.
 *
 * 무엇인지: UI 이벤트를 CoreSessionController로 넘기고, Core 결과를 MainActivity의 apply*() 메서드로 돌려준다.
 *   Core 이벤트가 아닌 것(미션 목록·지갑·도감·곡괭이 등)은 Backend 담당 어댑터(backendDelegate)로 그대로 넘긴다.
 * Core 이벤트: START_MISSION, REQUEST_GPS_AUTH, REFRESH_ORIGINAL_SESSION, SUBMIT_ORIGINAL_PROOF,
 *   CANCEL_ORIGINAL_SESSION, RESTORE_SESSIONS (docs/ANDROID_UI_INTEGRATION.md 1절 표).
 * 스레드: Core 작업은 전용 스레드 "senseloop-core" 하나에서 한다. 서버 호출이 동기라서 UI 스레드에서 하면 안 되기 때문이다.
 *   관측 A 전송만 별도 스레드 "senseloop-net"에서 한다. 관측 요청이 느려도 tick·BLE 입력·완료 근거 동결이 밀리지 않게 하려는 것이다.
 *   결과는 Core 스레드가 다음 tick에서 큐에 반영한다(CoreSessionController.pumpObservations).
 *   MainActivity의 apply*() 메서드는 안에서 runOnUiThread를 쓰므로 이 스레드에서 바로 불러도 된다.
 * 주기: 0.5초마다 tick(화면 값, GPS 인증 자동 전송, 완료 제출, 관측 큐 전송, 재시도).
 *   ACTIVE 300초 한도 직전(마지막 3초)에는 50ms마다 부른다(controller.nextTickDelayMs). 완료 근거 동결 시각을 놓치지 않기 위해서다.
 */
public final class CoreUiAdapter implements UiIntegrationContract, CoreSessionController.Sink,
        CoreSessionController.FieldIo {

    static final long TICK_MS = 500L;

    private final MainActivity activity;
    private final UiIntegrationContract backendDelegate;
    private final HandlerThread thread;
    private final Handler handler;
    private final DeviceStateMonitor monitor;
    private final BleScannerManager scanner;
    private final FusedLocationSource location;
    private final CoreSessionController controller;
    private final ExecutorService observationSender = Executors.newSingleThreadExecutor(new ThreadFactory() {
        @Override public Thread newThread(Runnable r) { return new Thread(r, "senseloop-net"); }
    });
    private volatile boolean running;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (!running) return;
            long delay = TICK_MS;
            try {
                controller.tick();
                delay = controller.nextTickDelayMs(TICK_MS); // 300초 한도 직전에는 50ms
            } finally {
                handler.postDelayed(this, delay);
            }
        }
    };

    /**
     * @param backendDelegate Backend 담당 어댑터. 아직 없으면 null(Core 이벤트만 처리한다)
     */
    CoreUiAdapter(MainActivity activity, CoreServerApi api, UiIntegrationContract backendDelegate,
                  ObservationQueue queue, CompletionEvidenceStore evidence, KeyValueStore keyValues,
                  MonotonicClock clock, ServerTimeTracker serverTime) {
        this.activity = activity;
        this.backendDelegate = backendDelegate;
        this.thread = new HandlerThread("senseloop-core");
        thread.start();
        this.handler = new Handler(thread.getLooper());
        this.monitor = new DeviceStateMonitor(activity, handler, new DeviceStateMonitor.Listener() {
            @Override public void onDeviceState(DeviceState state) { controller.onDeviceState(state); }
        });
        this.scanner = new BleScannerManager(activity, new BleScannerManager.Listener() {
            @Override public void onAdvertisement(final AdvertisementInput input) {
                handler.post(new Runnable() {
                    @Override public void run() { controller.onAdvertisement(input); }
                });
            }

            @Override public void onScanStateChanged(boolean scanning, Integer failureCode) {
                monitor.setScanRunning(scanning);
            }
        });
        this.location = new FusedLocationSource(activity, new FusedLocationSource.Listener() {
            @Override public void onLocation(LocationSample sample) { controller.onLocation(sample); }
        });
        this.controller = new CoreSessionController(api, this, this, new CoreSessionController.Ids() {
            @Override public String newUuid() { return UUID.randomUUID().toString(); }
        }, clock, CoreRules.defaults(), DistanceCalculator.HAVERSINE, queue, evidence, keyValues, serverTime,
                observationSender);
    }

    void start() {
        running = true;
        monitor.register(activity.getApplication());
        monitor.refresh();
        handler.post(tick);
    }

    /** 현장 입력과 주기 작업을 멈춘다. 저장된 근거·큐·원세션 ID는 지우지 않는다. */
    public void shutdown() {
        running = false;
        handler.post(new Runnable() {
            @Override public void run() {
                scanner.stop();
                location.stop();
                controller.close(); // 응답을 기다리던 관측 묶음은 다음 어댑터가 다시 보낸다(큐는 CoreIntegration이 계속 쓴다)
                observationSender.shutdown();
                thread.quitSafely();
            }
        });
        monitor.unregister(activity.getApplication());
    }

    // ---------------------------------------------------------------- UiIntegrationContract

    @Override public void dispatch(final Event event, final String identifier) {
        dispatch(new ActionRequest(event, identifier, null));
    }

    @Override public void dispatch(final ActionRequest request) {
        if (request == null || request.event == null) return;
        switch (request.event) {
            case START_MISSION:
                if (!readyToStart()) return;
                final String requestId = request.requestId == null ? UUID.randomUUID().toString() : request.requestId;
                post(new Runnable() {
                    @Override public void run() { controller.startMission(request.identifier, requestId); }
                });
                return;
            case REQUEST_GPS_AUTH:
                post(new Runnable() {
                    @Override public void run() { controller.requestGpsAuth(); }
                });
                return;
            case REFRESH_ORIGINAL_SESSION:
                post(new Runnable() {
                    @Override public void run() { controller.refresh(request.identifier); }
                });
                return;
            case SUBMIT_ORIGINAL_PROOF:
                post(new Runnable() {
                    @Override public void run() { controller.submitOriginal(request.identifier); }
                });
                return;
            case CANCEL_ORIGINAL_SESSION:
                post(new Runnable() {
                    @Override public void run() { controller.cancel(request.identifier); }
                });
                return;
            case RESTORE_SESSIONS:
                post(new Runnable() {
                    @Override public void run() { controller.restore(); }
                });
                return;
            default:
                if (backendDelegate != null) backendDelegate.dispatch(request);
        }
    }

    /**
     * 시작 전 확인(F3 FR-13·14, TC-14 "사전 안내"). 권한이나 Bluetooth가 없으면 서버에 시작을 요청하지 않는다.
     * 그 상태로 시작하면 ACTIVE 첫 순간부터 스캔 불능으로 미완료가 되기 때문이다.
     */
    private boolean readyToStart() {
        if (!CorePermissions.granted(activity)) {
            CorePermissions.requestIfMissing(activity);
            notifyStartBlocked("PERMISSION_REQUIRED", "위치(정밀)·근처 기기 권한을 허용한 뒤 다시 시작해 주세요.");
            return false;
        }
        DeviceState s = monitor.current();
        if (!s.isBluetoothEnabled()) {
            notifyStartBlocked("BLUETOOTH_OFF", "Bluetooth를 켠 뒤 다시 시작해 주세요.");
            return false;
        }
        if (!s.isLocationServiceEnabled()) {
            notifyStartBlocked("LOCATION_SERVICE_OFF", "위치 서비스를 켠 뒤 다시 시작해 주세요.");
            return false;
        }
        return true;
    }

    private void notifyStartBlocked(String code, final String message) {
        activity.runOnUiThread(new Runnable() {
            @Override public void run() { Toast.makeText(activity, message, Toast.LENGTH_LONG).show(); }
        });
        activity.showStartError(code); // 시작 버튼을 다시 켠다
    }

    private void post(Runnable r) {
        if (running) handler.post(r);
    }

    // ---------------------------------------------------------------- CoreSessionController.FieldIo (Core 스레드)

    @Override public void startFieldInputs(SensorTarget target) {
        location.start(handler.getLooper());
        scanner.start(target.getBleName());
        monitor.refresh();
    }

    @Override public void stopFieldInputs() {
        scanner.stop();
        location.stop();
        monitor.refresh();
    }

    @Override public DeviceState currentDeviceState() {
        return monitor.current();
    }

    // ---------------------------------------------------------------- CoreSessionController.Sink (Core 스레드)

    /**
     * stage에는 Core 검증 상태(HP_ZERO_VERIFYING)가 이미 반영돼 있다. liveField=false면 재실행 복원 조회처럼
     * 이 단말이 현장 입력을 받지 않는 세션이므로, UI가 GPS·채굴 화면 대신 상태 조회 화면을 연다.
     */
    @Override public void onSession(String sessionId, SessionStageMapper.Stage stage, SessionStageMapper.Storage storage,
                                    boolean hasTimelyProof, String reasonCode, SessionViewDto view, boolean liveField) {
        activity.applySessionPresentation(new SessionPresentation(sessionId,
                UiSessionPolicy.Stage.valueOf(stage.name()), StorageBoundary.valueOf(storage.name()), hasTimelyProof,
                reasonCode,
                view != null && "RECEIVING".equals(view.processingPhase) ? ProcessingPhase.RECEIVING : ProcessingPhase.NONE,
                view == null ? null : view.gpsDeadlineAt,
                view == null ? null : view.activeDeadlineAt,
                view == null ? null : view.submissionDeadlineAt,
                view == null ? null : view.receivedAt,
                view == null ? null : view.storedAt,
                liveField));
    }

    @Override public void onMiningDisplay(String sessionId, FieldSessionEngine.Display d) {
        String remaining = d.remainingMs == null ? null
                : (d.phase == Phase.ACTIVE ? "ACTIVE 활동 남은 시간 · " : "GPS 인증 남은 시간 · ") + mmss(d.remainingMs);
        String gpsBle = "GPS " + (d.validGps ? "유효" : "확인 중") + " · BLE 스캔 "
                + (scanner.isRunning() ? "실행 중" : "중지");
        activity.applyCoreMiningDisplay(new MiningPresentation(d.hp, d.maxHp, d.pickaxeLevel, d.validGps,
                d.targetObserved, d.packetParsed, d.measurementValid, remaining, gpsBle,
                "연구실 업로드 · 아직 연결 전(Core 7단계)"));
    }

    @Override public void onStartError(String errorCode) {
        activity.showStartError(errorCode);
    }

    @Override public void onReward(SessionViewDto view, Long committedBalanceUnits) {
        RewardDto r = view.reward;
        RewardDto.Monster m = r == null ? null : r.monster;
        long fieldGap = 0, collection = 0;
        if (r != null && r.grants != null) {
            for (RewardDto.Grant g : r.grants) {
                if (g == null || g.amountUnits == null) continue;
                if ("FIELD_GAP".equals(g.type)) fieldGap += g.amountUnits;
                if ("COLLECTION_SUCCESS".equals(g.type)) collection += g.amountUnits;
            }
        }
        // displayName: speciesId ↔ 이름 매핑표가 아직 팀에서 정해지지 않았다(android/README.md 필수 남은 작업 3).
        // 그래서 임시로 speciesId를 그대로 보낸다. 매핑이 정해지면 Backend/UI 어댑터에서 바꾼다.
        activity.applyCommittedReward(new RewardSummary(view.sessionId,
                m == null ? null : m.speciesId,
                m == null ? null : m.speciesId,
                m == null ? null : m.grade,
                m == null ? null : m.element,
                m != null && Boolean.TRUE.equals(m.isNew),
                fieldGap, collection,
                // 잔액 조회 실패(null)를 0으로 바꾸지 않는다. 서버가 실제로 준 0과 구분해 "미확인"으로 보낸다
                committedBalanceUnits == null ? 0L : committedBalanceUnits,
                committedBalanceUnits != null,
                view.completedAt,
                r == null ? null : r.cooldownUntil));
    }

    private static String mmss(long ms) {
        long s = (ms + 999L) / 1000L;
        return String.format(Locale.ROOT, "%d:%02d", s / 60, s % 60);
    }
}
