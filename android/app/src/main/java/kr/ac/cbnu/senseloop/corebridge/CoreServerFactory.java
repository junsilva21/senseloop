package kr.ac.cbnu.senseloop.corebridge;

import android.content.Context;

import com.senseloop.core.integration.CoreSessionController;
import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.http.AccountTokenProvider;
import com.senseloop.core.integration.http.HttpCoreServerApi;

import java.util.UUID;

import kr.ac.cbnu.senseloop.BuildConfig;

/**
 * SenseLoop 서버와 통신하는 CoreServerApi를 만든다.
 *
 * 무엇인지: HTTP 구현(HttpCoreServerApi), 사용자 등록·토큰 저장(AccountTokenProvider), 서버 주소(BuildConfig)를 하나로 묶는다.
 * 왜 필요한지: CoreIntegration.install()이 CoreServerApi를 받는다. 이 클래스가 그 값을 만들어 준다.
 * 어떻게 쓰는지(MainActivity.onCreate 끝에서 한 줄):
 * <pre>
 *   CoreIntegration.install(this, CoreServerFactory.create(this), null);
 * </pre>
 * 동작
 *   - 서버 주소는 빌드 설정 senseloopServerUrl이다. 기본값은 http://127.0.0.1:8000이다(app/build.gradle).
 *   - 첫 서버 호출 때 자동으로 사용자 등록을 하고 토큰을 저장한다. 토큰 파일은 Core 상태 파일과 다르다("senseloop_auth").
 *   - 서버 호출은 동기다. CoreUiAdapter가 전용 스레드("senseloop-core")에서 부르므로 UI 스레드를 막지 않는다.
 */
public final class CoreServerFactory {

    static final String AUTH_PREFS_FILE = "senseloop_auth";

    private CoreServerFactory() {}

    public static CoreServerApi create(Context context) {
        return create(context, BuildConfig.SENSELOOP_SERVER_URL);
    }

    public static CoreServerApi create(Context context, String baseUrl) {
        KeyValueStore authStore = new PrefsKeyValueStore(context, AUTH_PREFS_FILE);
        AccountTokenProvider tokens = new AccountTokenProvider(baseUrl, authStore, new CoreSessionController.Ids() {
            @Override public String newUuid() { return UUID.randomUUID().toString(); }
        });
        return new HttpCoreServerApi(baseUrl, tokens);
    }
}
