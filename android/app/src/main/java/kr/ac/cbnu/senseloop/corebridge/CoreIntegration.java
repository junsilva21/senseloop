package kr.ac.cbnu.senseloop.corebridge;

import android.os.SystemClock;
import android.util.Log;

import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.ServerTimeTracker;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.http.HttpCoreServerApi;
import com.senseloop.core.research.HttpResearchApi;
import com.senseloop.core.research.ResearchSenderId;
import com.senseloop.core.research.ResearchStatusReporter;
import com.senseloop.core.research.ResearchUploadQueue;
import com.senseloop.core.research.ResearchUploader;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;

import kr.ac.cbnu.senseloop.BuildConfig;
import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;

import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * Core 어댑터를 MainActivity에 연결하는 진입점.
 *
 * Core와 게임 UI가 같은 서버 주소 및 계정 토큰을 공유한다.
 *
 * 관측 큐와 완료 근거는 SQLite(senseloop_core.db, CoreDatabase)에 영속 저장한다(F3 FR-63·FR-95).
 * 그래서 앱 프로세스가 끝나도 다음 실행에서 보내지 못한 관측을 다시 보내고, 동결한 완료 근거를 같은 본문으로 다시 제출한다.
 * 시작 requestId와 미확인 원세션 ID는 SharedPreferences에 저장한다.
 *
 * Research 업로드는 연구실 주소(BuildConfig.SENSELOOP_RESEARCH_URL)를 준 빌드에서만 켠다. 큐는 같은 SQLite 파일에 있고,
 * 요청은 별도 스레드 "senseloop-research"에서 보낸다. sender UUID는 SharedPreferences "senseloop_research"에 저장한다.
 */
public final class CoreIntegration {
    private static ObservationQueue queue;
    private static ResearchUploader research;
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
            CoreDatabase database = CoreDatabase.get(activity);
            evidence = new SqliteCompletionEvidenceStore(database);
            queue = new ObservationQueue(new SqliteObservationQueueStore(database), new ObservationQueue.Clock() {
                @Override public long nowElapsedMs() { return SystemClock.elapsedRealtime(); }
                @Override public Long nowTrustedEpochMs() { return serverTime.nowEpochMs(); }
            });
            research = createResearch(activity, database, api);
        }
        KeyValueStore keyValues = new PrefsKeyValueStore(activity);
        CoreUiAdapter adapter = new CoreUiAdapter(activity, api, backendDelegate, queue, evidence, keyValues, clock,
                serverTime, research);
        adapter.start();
        current = adapter;
        activity.setIntegration(adapter); // UI가 LOAD_GAME·RESTORE_SESSIONS 등을 보낸다
        return adapter;
    }

    /** 연구실 주소가 없으면 null(Research 업로드 꺼짐). */
    private static ResearchUploader createResearch(MainActivity activity, CoreDatabase database, CoreServerApi api) {
        String url = BuildConfig.SENSELOOP_RESEARCH_URL;
        if (url == null || url.trim().isEmpty()) return null;
        SqliteResearchUploadStore store = new SqliteResearchUploadStore(database);
        ResearchUploadQueue researchQueue = new ResearchUploadQueue(store,
                new ResearchUploadQueue.Clock() {
                    @Override public long nowElapsedMs() { return SystemClock.elapsedRealtime(); }
                    @Override public Long nowTrustedEpochMs() { return serverTime.nowEpochMs(); }
                });
        String sender = ResearchSenderId.get(new PrefsKeyValueStore(activity, "senseloop_research"));
        // 실서버 시험 전에 이 값을 조장에게 전달한다(adb logcat -s SenseLoopResearch).
        Log.i("SenseLoopResearch", "Research 업로드 켜짐: url=" + url.trim() + " sender=" + sender);
        ResearchStatusReporter statusReporter = new ResearchStatusReporter(store, api,
                Executors.newSingleThreadExecutor(r -> new Thread(r, "senseloop-research-status")),
                SystemClock::elapsedRealtime);
        return new ResearchUploader(researchQueue, new HttpResearchApi(url.trim()), sender,
                Executors.newSingleThreadExecutor(new ThreadFactory() {
                    @Override public Thread newThread(Runnable r) { return new Thread(r, "senseloop-research"); }
                }), statusReporter);
    }

    /** Research 업로드를 켠 빌드에서 이 설치의 sender UUID. 꺼져 있으면 null. 조교에게 알릴 값이다. */
    public static synchronized String researchSenderId() {
        return research == null ? null : research.getSender();
    }

    public static synchronized void uninstall(CoreUiAdapter adapter) {
        if (adapter == null || adapter != current) return;
        if (currentBackend != null) currentBackend.close();
        currentBackend = null;
        current = null;
        adapter.shutdown();
    }
}
