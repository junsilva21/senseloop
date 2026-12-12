package com.senseloop.core.integration.http;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.CancelRequest;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.integration.api.GameEconomyDto;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.MissionDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.integration.http.JsonReader.JsonFormatException;
import com.senseloop.core.session.api.ResearchUploadDto;
import com.senseloop.core.session.api.SubmissionJson;
import com.senseloop.core.session.queue.EventResult;

import java.io.IOException;
import java.net.MalformedURLException;
import java.net.URL;
import java.util.List;

/**
 * CoreServerApi의 HTTP 구현 (Backend API v1.3 경로 기준).
 *
 * 무엇인지: Core와 게임 UI가 부르는 서버 요청에 JDK HttpURLConnection을 사용한다.
 * 왜 필요한지: 지금까지 서버 호출은 가짜 서버로만 시험했다. 실서버와 연동하려면 인터페이스 뒤에 진짜 구현이 있어야 한다.
 *   Retrofit을 쓰지 않은 이유: Core는 외부 라이브러리 없이 JVM에서 시험하는 규칙이다. 이 구현도 같은 방식으로 시험할 수 있다.
 * 어떻게 동작하는지
 *   - 결과는 항상 ApiResult로 돌려준다. 예외는 던지지 않는다.
 *     · 2xx이고 본문을 읽었다 → SUCCESS
 *     · 2xx가 아니다 → HTTP_ERROR (본문 error.code와 error.details.sessionId를 담는다)
 *     · 연결 실패, 시간 초과, 응답 중간 끊김 → TRANSPORT_FAILURE
 *     · 2xx인데 본문을 읽을 수 없다 → TRANSPORT_FAILURE. 서버는 처리했을 수 있지만 앱은 결과를 모른다.
 *       그래서 같은 requestId·같은 본문으로 다시 보내게 한다. 서버가 멱등으로 같은 결과를 돌려준다(API §1).
 *   - 관측 A와 완료 근거는 받은 JSON 문자열을 UTF-8 바이트 그대로 보낸다.
 *   - 인증 토큰을 얻지 못하면 요청을 보내지 않고 TRANSPORT_FAILURE로 돌려준다.
 * 스레드: 모든 호출이 동기다. UI 스레드에서 부르면 안 된다(CoreServerApi 규칙).
 */
public final class HttpCoreServerApi implements CoreServerApi {

    /** 기본 연결 시간 제한(ms). 이 시간 동안 서버에 연결하지 못하면 TRANSPORT_FAILURE다. */
    public static final int DEFAULT_CONNECT_TIMEOUT_MS = 3000;
    /** 기본 응답 대기 시간(ms) */
    public static final int DEFAULT_READ_TIMEOUT_MS = 10000;

    /** 요청마다 붙일 액세스 토큰을 준다. */
    public interface TokenSource {
        /** 토큰을 돌려준다. 얻을 수 없으면 null(요청을 보내지 않는다). 작업 스레드에서 불리므로 블로킹해도 된다. */
        String accessToken();
    }

    private interface Parser<T> {
        T parse(String json);
    }

    private final String baseUrl;
    private final TokenSource tokens;
    private final int connectTimeoutMs;
    private final int readTimeoutMs;

    public HttpCoreServerApi(String baseUrl, TokenSource tokens) {
        this(baseUrl, tokens, DEFAULT_CONNECT_TIMEOUT_MS, DEFAULT_READ_TIMEOUT_MS);
    }

    /**
     * @param baseUrl 예: "http://127.0.0.1:8000". 끝의 "/"는 지운다. http 또는 https여야 한다.
     * @param tokens  null이면 Authorization 헤더 없이 보낸다
     */
    public HttpCoreServerApi(String baseUrl, TokenSource tokens, int connectTimeoutMs, int readTimeoutMs) {
        this.baseUrl = normalizeBaseUrl(baseUrl);
        if (connectTimeoutMs <= 0 || readTimeoutMs <= 0) throw new IllegalArgumentException("timeout");
        this.tokens = tokens;
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
    }

    static String normalizeBaseUrl(String baseUrl) {
        if (baseUrl == null) throw new IllegalArgumentException("baseUrl");
        String b = baseUrl.trim();
        while (b.endsWith("/")) b = b.substring(0, b.length() - 1);
        try {
            URL u = new URL(b);
            String p = u.getProtocol();
            if (!"http".equals(p) && !"https".equals(p)) throw new IllegalArgumentException("http/https만 쓴다: " + b);
            if (u.getHost() == null || u.getHost().isEmpty()) throw new IllegalArgumentException("호스트가 없다: " + b);
        } catch (MalformedURLException e) {
            throw new IllegalArgumentException("주소 형식 오류: " + b);
        }
        return b;
    }

    // ------------------------------------------------------------------ CoreServerApi

    @Override public ApiResult<GameStateDto> getGame() {
        return call("GET", "/api/v1/me/game", null, new Parser<GameStateDto>() {
            @Override public GameStateDto parse(String json) { return ApiJson.gameState(json); }
        });
    }

    @Override public ApiResult<ResearchUploadDto> reportResearchUpload(
            String sessionId, String reportId, ResearchUploadDto upload) {
        return call("POST", attemptPath(sessionId) + "/research-upload-status",
                SubmissionJson.researchStatusReport(reportId, upload), ApiJson::currentResearchUpload);
    }

    public ApiResult<List<MissionDto>> getMissions(boolean manual) {
        String view = manual ? "manual" : "recommended";
        return call("GET", "/api/v1/missions?view=" + view, null, ApiJson::missions);
    }

    public ApiResult<List<GameEconomyDto.CollectionSlot>> getCollection() {
        return call("GET", "/api/v1/me/collection", null, ApiJson::collection);
    }

    public ApiResult<GameEconomyDto.Inventory> getInventory() {
        return call("GET", "/api/v1/me/monsters", null, ApiJson::inventory);
    }

    public ApiResult<GameEconomyDto.Wallet> getWallet() {
        return call("GET", "/api/v1/me/wallet", null, ApiJson::wallet);
    }

    public ApiResult<GameEconomyDto.Pickaxe> getPickaxe() {
        return call("GET", "/api/v1/me/pickaxe", null, ApiJson::pickaxe);
    }

    public ApiResult<Boolean> releaseMonster(String instanceId, String requestId) {
        return call("POST", "/api/v1/me/monsters/" + encodeSegment(instanceId) + "/release",
                ApiJson.economyRequest(requestId, null), json -> ApiJson.releaseResult(json, instanceId));
    }

    public ApiResult<Boolean> settleProduction(String requestId) {
        return call("POST", "/api/v1/me/wallet/settlements", ApiJson.economyRequest(requestId, null),
                ApiJson::settlementResult);
    }

    public ApiResult<Boolean> upgradePickaxe(String requestId, int expectedLevel) {
        return call("POST", "/api/v1/me/pickaxe/upgrades", ApiJson.economyRequest(requestId, expectedLevel),
                json -> ApiJson.upgradeResult(json, expectedLevel));
    }

    @Override public ApiResult<SessionViewDto> startAttempt(StartAttemptRequest request) {
        return call("POST", "/api/v1/attempts", ApiJson.startAttemptBody(request), SESSION_VIEW);
    }

    @Override public ApiResult<SessionViewDto> authenticateGps(String sessionId, GpsAuthRequest request) {
        return call("POST", attemptPath(sessionId) + "/gps", ApiJson.gpsBody(request), SESSION_VIEW);
    }

    @Override public ApiResult<List<EventResult>> postObservations(String sessionId, String requestJson) {
        return call("POST", attemptPath(sessionId) + "/observations", requestJson, new Parser<List<EventResult>>() {
            @Override public List<EventResult> parse(String json) { return ApiJson.eventResults(json); }
        });
    }

    @Override public ApiResult<SessionViewDto> submitCompletion(String sessionId, String submissionJson) {
        return call("POST", attemptPath(sessionId) + "/submissions", submissionJson, SESSION_VIEW);
    }

    @Override public ApiResult<SessionViewDto> getAttempt(String sessionId) {
        return call("GET", attemptPath(sessionId), null, SESSION_VIEW);
    }

    @Override public ApiResult<SessionViewDto> cancel(String sessionId, CancelRequest request) {
        return call("POST", attemptPath(sessionId) + "/cancel", ApiJson.cancelBody(request), SESSION_VIEW);
    }

    @Override public ApiResult<SessionViewDto> terminate(String sessionId, String terminationJson) {
        return call("POST", attemptPath(sessionId) + "/terminations", terminationJson, SESSION_VIEW);
    }

    // ------------------------------------------------------------------ 내부

    private static final Parser<SessionViewDto> SESSION_VIEW = new Parser<SessionViewDto>() {
        @Override public SessionViewDto parse(String json) { return ApiJson.sessionView(json); }
    };

    private <T> ApiResult<T> call(String method, String path, String body, Parser<T> parser) {
        String token;
        try {
            token = tokens == null ? null : tokens.accessToken();
            if (tokens != null && token == null) return ApiResult.transportFailure(); // 토큰 없이는 보내지 않는다
        } catch (RuntimeException tokenFailure) {
            return ApiResult.transportFailure();
        }
        HttpCall.Response r;
        try {
            r = HttpCall.execute(method, new URL(baseUrl + path), token, body, connectTimeoutMs, readTimeoutMs);
        } catch (IOException e) {
            return ApiResult.transportFailure();
        }
        if (r.status >= 200 && r.status <= 299) {
            try {
                return ApiResult.success(r.status, parser.parse(r.body));
            } catch (JsonFormatException unreadable) {
                return ApiResult.transportFailure();
            }
        }
        ApiJson.ErrorInfo e = ApiJson.errorInfo(r.body);
        return ApiResult.httpError(r.status, e.code, e.sessionId);
    }

    private static String attemptPath(String sessionId) {
        if (sessionId == null || sessionId.isEmpty()) throw new IllegalArgumentException("sessionId");
        return "/api/v1/attempts/" + encodeSegment(sessionId);
    }

    /** URL 경로의 한 조각을 퍼센트 인코딩한다. 영문·숫자와 - . _ ~ 만 그대로 둔다. */
    static String encodeSegment(String segment) {
        StringBuilder sb = new StringBuilder();
        byte[] bytes = segment.getBytes(HttpCall.UTF_8);
        for (byte b : bytes) {
            int c = b & 0xff;
            boolean plain = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
                    || c == '-' || c == '.' || c == '_' || c == '~';
            if (plain) sb.append((char) c);
            else sb.append('%').append(Character.toUpperCase(Character.forDigit(c >> 4, 16)))
                    .append(Character.toUpperCase(Character.forDigit(c & 0xf, 16)));
        }
        return sb.toString();
    }
}
