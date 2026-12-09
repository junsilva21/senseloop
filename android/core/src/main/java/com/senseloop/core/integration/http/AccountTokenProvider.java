package com.senseloop.core.integration.http;

import com.senseloop.core.integration.CoreSessionController;
import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.http.JsonReader.JsonFormatException;

import java.io.IOException;
import java.net.MalformedURLException;
import java.net.URL;
import java.util.Locale;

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
 *   - 토큰·사용자 ID·등록 요청 ID는 서버 주소별로 따로 저장한다(키 앞에 "서버키|"를 붙인다).
 *     서버마다 DB가 따로라서 한 서버의 토큰을 다른 서버에 보내면 401이 나기 때문이다(PR #11 리뷰 P2).
 *     서버키는 프로토콜·호스트를 소문자로, 포트를 숫자로 적은 값이다. 그래서 http://LOCALHOST:8000/과 http://localhost:8000은 같다.
 *     다만 127.0.0.1과 localhost처럼 이름이 다르면 같은 서버여도 다른 계정으로 본다.
 *   - 토큰은 KeyValueStore에 평문으로 들어간다. 앱은 이 용도로 PrefsKeyValueStore와 다른 저장소(다른 파일)를 넘겨야 한다.
 *   - 서버 DB를 지우거나 계정이 사라지면 저장된 토큰이 401을 받는다. 이때는 reset()을 부르거나 앱 데이터를 지운다.
 *     자동으로 다시 등록하지 않는다. 새 계정이 만들어지면 이전 계정의 진행 상황을 잃기 때문이다.
 */
public final class AccountTokenProvider implements HttpCoreServerApi.TokenSource {

    static final String KEY_REGISTRATION_ID = "registrationRequestId";
    static final String KEY_TOKEN = "accessToken";
    static final String KEY_USER_ID = "userId";

    private final String baseUrl;
    private final String keyPrefix;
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
        this.keyPrefix = serverKey(this.baseUrl) + "|";
        this.store = store;
        this.ids = ids;
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
    }

    @Override public synchronized String accessToken() {
        String token = store.get(key(KEY_TOKEN));
        if (token != null && !token.isEmpty()) return token;

        String registrationId = store.get(key(KEY_REGISTRATION_ID));
        if (registrationId == null || registrationId.isEmpty()) {
            registrationId = ids.newUuid();
            store.put(key(KEY_REGISTRATION_ID), registrationId); // 보내기 전에 저장한다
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
        store.put(key(KEY_USER_ID), account.userId);
        store.put(key(KEY_TOKEN), account.accessToken);
        lastFailure = null;
        return account.accessToken;
    }

    /** 이 서버의 계정 값을 저장하는 키. */
    String key(String name) {
        return keyPrefix + name;
    }

    /** 같은 서버를 가리키는 주소를 같은 문자열로 만든다. 예: http://LOCALHOST/ → http://localhost:80 */
    static String serverKey(String normalizedBaseUrl) {
        try {
            URL u = new URL(normalizedBaseUrl);
            int port = u.getPort() == -1 ? u.getDefaultPort() : u.getPort();
            return u.getProtocol().toLowerCase(Locale.ROOT) + "://" + u.getHost().toLowerCase(Locale.ROOT) + ":" + port
                    + u.getPath();
        } catch (MalformedURLException e) {
            throw new IllegalArgumentException("주소 형식 오류: " + normalizedBaseUrl); // normalizeBaseUrl이 이미 검사했다
        }
    }

    /** 마지막 등록 시도가 실패한 이유. 성공했거나 아직 시도하지 않았으면 null이다. 진단용이다. */
    public String lastFailure() {
        return lastFailure;
    }

    /** 저장된 토큰·사용자 ID·등록 요청 ID를 지운다. 다음 호출 때 새 계정으로 등록한다. */
    public synchronized void reset() {
        store.remove(key(KEY_TOKEN));
        store.remove(key(KEY_USER_ID));
        store.remove(key(KEY_REGISTRATION_ID));
        lastFailure = null;
    }
}
