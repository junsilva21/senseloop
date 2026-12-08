package com.senseloop.core.integration.http;

import com.senseloop.core.integration.CoreSessionController;
import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.http.JsonReader.JsonFormatException;

import java.io.IOException;
import java.net.URL;

/**
 * 사용자 등록(POST /api/v1/users)을 한 번 하고, 받은 액세스 토큰을 저장해 요청마다 내준다.
 *
 * 무엇인지: HttpCoreServerApi.TokenSource의 구현이다. 토큰이 없으면 처음 부를 때 서버에 등록한다.
 * 왜 필요한지: 서버의 /me/game·미션 시작 같은 호출은 모두 Authorization: Bearer 토큰이 있어야 한다(없으면 401 AUTH_REQUIRED).
 *   토큰은 서버가 등록 요청 ID(registrationRequestId)로 계산해서 준다.
 * 어떻게 동작하는지
 *   1. 저장소에 토큰이 있으면 그것을 돌려준다.
 *   2. 없으면 registrationRequestId를 만든다. 요청을 **보내기 전에** 저장소에 먼저 저장한다.
 *      그래서 응답이 유실돼도 다음에 같은 ID로 다시 등록하면 서버가 같은 계정과 같은 토큰을 돌려준다.
 *   3. 등록에 성공하면 userId와 토큰을 저장한다.
 *   4. 실패하면 null을 돌려준다. 요청은 보내지지 않고, 다음 호출 때 다시 등록을 시도한다. 이유는 lastFailure()로 본다.
 * 주의
 *   - 토큰은 KeyValueStore에 평문으로 들어간다. 앱은 이 용도로 PrefsKeyValueStore와 다른 저장소(다른 파일)를 넘겨야 한다.
 *   - 서버 DB를 지우거나 계정이 사라지면 저장된 토큰이 401을 받는다. 이때는 reset()을 부르거나 앱 데이터를 지운다.
 *     자동으로 다시 등록하지 않는다. 새 계정이 만들어지면 이전 계정의 진행 상황을 잃기 때문이다.
 */
public final class AccountTokenProvider implements HttpCoreServerApi.TokenSource {

    static final String KEY_REGISTRATION_ID = "registrationRequestId";
    static final String KEY_TOKEN = "accessToken";
    static final String KEY_USER_ID = "userId";

    private final String baseUrl;
    private final KeyValueStore store;
    private final CoreSessionController.Ids ids;
    private final int connectTimeoutMs;
    private final int readTimeoutMs;
    private volatile String lastFailure;

    public AccountTokenProvider(String baseUrl, KeyValueStore store, CoreSessionController.Ids ids) {
        this(baseUrl, store, ids, HttpCoreServerApi.DEFAULT_CONNECT_TIMEOUT_MS, HttpCoreServerApi.DEFAULT_READ_TIMEOUT_MS);
    }

    public AccountTokenProvider(String baseUrl, KeyValueStore store, CoreSessionController.Ids ids,
                                int connectTimeoutMs, int readTimeoutMs) {
        if (store == null || ids == null) throw new IllegalArgumentException("store·ids");
        this.baseUrl = HttpCoreServerApi.normalizeBaseUrl(baseUrl);
        this.store = store;
        this.ids = ids;
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
    }

    @Override public synchronized String accessToken() {
        String token = store.get(KEY_TOKEN);
        if (token != null && !token.isEmpty()) return token;

        String registrationId = store.get(KEY_REGISTRATION_ID);
        if (registrationId == null || registrationId.isEmpty()) {
            registrationId = ids.newUuid();
            store.put(KEY_REGISTRATION_ID, registrationId); // 보내기 전에 저장한다
        }
        HttpCall.Response r;
        try {
            r = HttpCall.execute("POST", new URL(baseUrl + "/api/v1/users"), null,
                    ApiJson.registrationBody(registrationId), connectTimeoutMs, readTimeoutMs);
        } catch (IOException e) {
            lastFailure = "등록 요청 전송 실패: " + e.getClass().getSimpleName();
            return null;
        }
        if (r.status < 200 || r.status > 299) {
            ApiJson.ErrorInfo e = ApiJson.errorInfo(r.body);
            lastFailure = "등록 거절: HTTP " + r.status + (e.code == null ? "" : " " + e.code);
            return null;
        }
        ApiJson.AccountInfo account;
        try {
            account = ApiJson.account(r.body);
        } catch (JsonFormatException unreadable) {
            lastFailure = "등록 응답을 읽을 수 없다";
            return null;
        }
        store.put(KEY_USER_ID, account.userId);
        store.put(KEY_TOKEN, account.accessToken);
        lastFailure = null;
        return account.accessToken;
    }

    /** 마지막 등록 시도가 실패한 이유. 성공했거나 아직 시도하지 않았으면 null이다. 진단용이다. */
    public String lastFailure() {
        return lastFailure;
    }

    /** 저장된 토큰·사용자 ID·등록 요청 ID를 지운다. 다음 호출 때 새 계정으로 등록한다. */
    public synchronized void reset() {
        store.remove(KEY_TOKEN);
        store.remove(KEY_USER_ID);
        store.remove(KEY_REGISTRATION_ID);
        lastFailure = null;
    }
}
