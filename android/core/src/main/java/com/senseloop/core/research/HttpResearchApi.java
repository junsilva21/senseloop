package com.senseloop.core.research;

import com.senseloop.core.integration.http.JsonReader;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.UnsupportedEncodingException;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.URLEncoder;
import java.net.UnknownHostException;
import java.nio.charset.Charset;
import java.util.List;
import java.util.Map;

/**
 * 연구실 API2 HTTP 구현 (센서 공용 API v4 §2, F3 FR-72~81).
 *
 * 요청: GET {baseUrl}/sensor/sensing/?mac=&sensor=&sender=&mode=mobile&temp=&co2=&time=[&rssi=]
 *   - sensing 뒤의 /를 지킨다(빠지면 301). 마지막 값 뒤에 /를 붙이지 않는다(rssi에 섞여 저장 실패).
 *   - 값은 UTF-8로 퍼센트 인코딩한다. 공백은 %20으로 보낸다("sensor 07" → sensor%2007).
 *   - 인증 헤더는 보내지 않는다. SenseLoop 토큰을 연구실로 보내면 안 된다.
 *
 * 결과 판정
 *   - 연결 단계에서 실패(연결 거절·주소 해석 실패·연결 시간 초과·경로 없음): NOT_SENT. 요청이 나가지 않았다.
 *   - 연결 뒤 응답을 받지 못함(응답 시간 초과·끊김): UNKNOWN. 연구실이 이미 저장했을 수 있다.
 *   - 200이고 status=success이며 id가 있음: STORED(id).
 *   - 200인데 본문이 다르거나 읽을 수 없음: UNKNOWN(FR-78 2항, 정상 저장을 확정하지 않는다).
 *   - 400: REJECTED(error, missing). 3xx: REJECTED(주소 설정 오류). 그 밖(5xx 등): UNKNOWN.
 *
 * 알려진 한계: Android의 HttpURLConnection(OkHttp 기반)은 연결 문제에서 GET을 스스로 다시 보낼 수 있다.
 *   재사용한 연결에서 생기는 경우를 줄이려고 "Connection: close"를 보낸다. 완전히 막을 방법은 이 API에 없다.
 */
public final class HttpResearchApi implements ResearchApi {
    static final Charset UTF_8 = Charset.forName("UTF-8");
    static final int MAX_BODY_BYTES = 64 * 1024;

    private final String baseUrl;
    private final int connectTimeoutMs;
    private final int readTimeoutMs;

    /** @param baseUrl 예: http://203.255.81.72:10021 (끝의 /는 있어도 없어도 된다) */
    public HttpResearchApi(String baseUrl, int connectTimeoutMs, int readTimeoutMs) {
        if (baseUrl == null || baseUrl.isEmpty()) throw new IllegalArgumentException("baseUrl");
        this.baseUrl = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
    }

    public HttpResearchApi(String baseUrl) {
        this(baseUrl, 3_000, 10_000);
    }

    /** 요청 URL. 시험에서 형식을 확인하려고 공개한다. */
    public String requestUrl(ResearchUpload e, String sender) {
        StringBuilder sb = new StringBuilder(baseUrl).append("/sensor/sensing/?");
        sb.append("mac=").append(enc(e.getMac()));
        sb.append("&sensor=").append(enc(e.getSensor()));
        sb.append("&sender=").append(enc(sender));
        sb.append("&mode=mobile");
        sb.append("&temp=").append(enc(e.getTemp()));
        sb.append("&co2=").append(e.getCo2());
        sb.append("&time=").append(e.getTimeUnix());
        if (e.getRssi() != null) sb.append("&rssi=").append(e.getRssi());
        return sb.toString();
    }

    @Override
    public ResearchResult send(ResearchUpload e, String sender) {
        if (sender == null || sender.isEmpty()) throw new IllegalArgumentException("sender");
        HttpURLConnection c;
        try {
            c = (HttpURLConnection) new URL(requestUrl(e, sender)).openConnection();
            c.setRequestMethod("GET");
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setConnectTimeout(connectTimeoutMs);
            c.setReadTimeout(readTimeoutMs);
            c.setRequestProperty("Accept", "application/json");
            c.setRequestProperty("Connection", "close");
        } catch (IOException ex) {
            return ResearchResult.notSent("SETUP " + ex.getClass().getSimpleName());
        }
        try {
            try {
                c.connect();
            } catch (ConnectException | UnknownHostException | NoRouteToHostException | SocketTimeoutException ex) {
                return ResearchResult.notSent("CONNECT " + ex.getClass().getSimpleName());
            } catch (IOException ex) {
                // 연결 단계의 그 밖의 실패(TLS 등). 요청 줄을 쓰기 전이므로 나가지 않았다.
                return ResearchResult.notSent("CONNECT " + ex.getClass().getSimpleName());
            }
            int status;
            String body;
            try {
                status = c.getResponseCode();
                InputStream in = status >= 400 ? c.getErrorStream() : c.getInputStream();
                body = readBody(in);
            } catch (IOException ex) {
                return ResearchResult.unknown("RESPONSE " + ex.getClass().getSimpleName());
            }
            return interpret(status, body);
        } finally {
            c.disconnect();
        }
    }

    /** 상태 코드와 본문을 결과로 바꾼다. 시험에서 직접 확인하려고 패키지 범위로 둔다. */
    static ResearchResult interpret(int status, String body) {
        if (status == 200) {
            Map<?, ?> obj = parseObject(body);
            if (obj != null && "success".equals(obj.get("status"))) {
                String id = idText(obj.get("id"));
                if (id != null) return ResearchResult.stored(id);
            }
            return ResearchResult.unknown("HTTP 200 본문 확인 불가");
        }
        if (status == 400) {
            Map<?, ?> obj = parseObject(body);
            StringBuilder sb = new StringBuilder("HTTP 400");
            if (obj != null && obj.get("error") != null) sb.append(" error=").append(obj.get("error"));
            if (obj != null && obj.get("missing") instanceof List) sb.append(" missing=").append(obj.get("missing"));
            return ResearchResult.rejected(sb.toString());
        }
        if (status >= 300 && status < 400) return ResearchResult.rejected("HTTP " + status + " 주소 확인 필요");
        return ResearchResult.unknown("HTTP " + status);
    }

    private static Map<?, ?> parseObject(String body) {
        if (body == null || body.isEmpty()) return null;
        try {
            Object o = JsonReader.parse(body);
            return o instanceof Map ? (Map<?, ?>) o : null;
        } catch (RuntimeException ex) {
            return null;
        }
    }

    /** id는 숫자로 온다(예: 123). 정수면 소수점 없이 문자열로 바꾼다. */
    static String idText(Object id) {
        if (id == null) return null;
        if (id instanceof Number) {
            double d = ((Number) id).doubleValue();
            if (d == Math.rint(d) && !Double.isInfinite(d)) return Long.toString((long) d);
            return id.toString();
        }
        String s = id.toString();
        return s.isEmpty() ? null : s;
    }

    private static String readBody(InputStream in) throws IOException {
        if (in == null) return "";
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
                if (out.size() > MAX_BODY_BYTES) throw new IOException("본문이 너무 큼");
            }
            return new String(out.toByteArray(), UTF_8);
        } finally {
            in.close();
        }
    }

    static String enc(String v) {
        try {
            return URLEncoder.encode(v, "UTF-8").replace("+", "%20");
        } catch (UnsupportedEncodingException ex) {
            throw new IllegalStateException(ex);
        }
    }
}
