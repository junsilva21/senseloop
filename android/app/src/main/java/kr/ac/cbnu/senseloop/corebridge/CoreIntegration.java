package kr.ac.cbnu.senseloop.corebridge;

import android.os.SystemClock;

import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.ServerTimeTracker;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.session.queue.InMemoryObservationQueueStore;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.InMemoryCompletionEvidenceStore;

import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;

/**
 * Core 어댑터를 MainActivity에 연결하는 진입점.
 *
 * 사용법(서버 클라이언트가 준비된 뒤, MainActivity.onCreate 끝에서 한 줄):
 * <pre>
 *   CoreIntegration.install(this, coreServerApi, backendAdapter);
 * </pre>
 * - coreServerApi: CoreServerApi의 Retrofit 구현(아직 없음, Core 다음 작업)
 * - backendAdapter: 미션 목록·지갑·도감 등을 처리하는 Backend 담당 어댑터(없으면 null)
 * 이 클래스는 MainActivity를 고치지 않고도 연결할 수 있게 만든 것이다. 지금은 아무 곳에서도 부르지 않으므로 앱은 기존 MOCK UI 그대로 실행된다.
 *
 * 저장소 주의: 관측 큐와 완료 근거 저장소는 아직 메모리 구현이다. 앱 프로세스가 끝나면 사라진다.
 *   F3 FR-63·FR-95는 프로세스 종료 뒤에도 남아야 한다고 요구하므로, 실서버 연동 전에 Room/SQLite 구현으로 바꿔야 한다(6단계 ④, 필수).
 *   시작 requestId와 미확인 원세션 ID는 이미 SharedPreferences(commit)에 저장한다.
 */
public final class CoreIntegration {
    private static ObservationQueue queue;
    private static CompletionEvidenceStore evidence;
    private static AndroidClock clock;
    private static ServerTimeTracker serverTime;
    private static CoreUiAdapter current;

    private CoreIntegration() {}

    public static synchronized CoreUiAdapter install(MainActivity activity, CoreServerApi api,
                                                     UiIntegrationContract backendDelegate) {
        if (activity == null || api == null) throw new IllegalArgumentException("activity·api");
        if (current != null) current.shutdown();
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
        CorePermissions.requestIfMissing(activity);
        activity.setIntegration(adapter); // UI가 LOAD_GAME·RESTORE_SESSIONS 등을 보낸다
        return adapter;
    }
}
