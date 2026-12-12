package kr.ac.cbnu.senseloop.corebridge;

import android.os.SystemClock;

import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.ServerTimeTracker;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.http.HttpCoreServerApi;
import com.senseloop.core.session.queue.InMemoryObservationQueueStore;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.InMemoryCompletionEvidenceStore;

import kr.ac.cbnu.senseloop.BuildConfig;
import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;

/**
 * Core 어댑터를 MainActivity에 연결하는 진입점.
 *
 * Core와 게임 UI가 같은 서버 주소 및 계정 토큰을 공유한다.
 *
 * 관측 큐와 완료 근거는 앱 프로세스가 실행 중인 동안 메모리에 저장한다.
 * F3 FR-63·FR-95의 프로세스 종료 후 복구에는 영속 저장소가 필요하다.
 * 시작 requestId와 미확인 원세션 ID는 SharedPreferences에 저장한다.
 */
public final class CoreIntegration {
    private static ObservationQueue queue;
    private static CompletionEvidenceStore evidence;
    private static AndroidClock clock;
    private static ServerTimeTracker serverTime;
    private static CoreUiAdapter current;
    private static BackendUiAdapter currentBackend;

    private CoreIntegration() {}

    public static synchronized CoreUiAdapter install(MainActivity activity) {
        HttpCoreServerApi api = CoreServerFactory.createHttp(activity, BuildConfig.SENSELOOP_SERVER_URL);
        GameEconomyActions actions = new GameEconomyActions(api,
                new PrefsKeyValueStore(activity, "senseloop_economy"), BuildConfig.SENSELOOP_SERVER_URL);
        BackendUiAdapter backend = new BackendUiAdapter(activity, api, actions);
        CoreUiAdapter adapter = install(activity, api, backend);
        currentBackend = backend;
        return adapter;
    }

    public static synchronized CoreUiAdapter install(MainActivity activity, CoreServerApi api,
                                                     UiIntegrationContract backendDelegate) {
        if (activity == null || api == null) throw new IllegalArgumentException("activity·api");
        uninstall(current);
        if (clock == null) {
            clock = new AndroidClock(activity);
            serverTime = new ServerTimeTracker(clock);
            evidence = new InMemoryCompletionEvidenceStore();
            queue = new ObservationQueue(new InMemoryObservationQueueStore(), new ObservationQueue.Clock() {
                @Override public long nowElapsedMs() { return SystemClock.elapsedRealtime(); }
                @Override public Long nowTrustedEpochMs() { return serverTime.nowEpochMs(); }
            });
        }
        KeyValueStore keyValues = new PrefsKeyValueStore(activity);
        CoreUiAdapter adapter = new CoreUiAdapter(activity, api, backendDelegate, queue, evidence, keyValues, clock,
                serverTime);
        adapter.start();
        current = adapter;
        activity.setIntegration(adapter); // UI가 LOAD_GAME·RESTORE_SESSIONS 등을 보낸다
        return adapter;
    }

    public static synchronized void uninstall(CoreUiAdapter adapter) {
        if (adapter == null || adapter != current) return;
        if (currentBackend != null) currentBackend.close();
        currentBackend = null;
        current = null;
        adapter.shutdown();
    }
}
