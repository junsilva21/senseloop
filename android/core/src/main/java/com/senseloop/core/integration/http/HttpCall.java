package com.senseloop.core.integration.http;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.Charset;

/**
 * HTTP 요청 한 번을 보내고 상태 코드와 본문 문자열을 돌려준다.
 *
 * 무엇인지: java.net.HttpURLConnection을 감싼 가장 낮은 층이다. JSON 의미는 모른다.
 * 왜 필요한지: 서버 호출 7개와 사용자 등록이 모두 같은 방식으로 보내야 한다. 그래서 한곳에 둔다.
 * 어떻게 동작하는지
 *   - 요청 본문은 받은 문자열을 UTF-8 바이트 그대로 보낸다. 다시 만들거나 바꾸지 않는다(API §6, 재제출 본문 동일).
 *   - 리다이렉트는 따라가지 않는다. 따라가면 Authorization 헤더와 본문이 다른 주소로 가거나 POST가 GET으로 바뀔 수 있다.
 *   - 응답 본문은 1 MiB까지만 읽는다. 넘으면 IOException이다.
 *   - 연결 실패·시간 초과·중간 끊김은 IOException으로 올라간다. 호출한 쪽이 "서버가 처리했는지 모름"으로 다룬다.
 */
final class HttpCall {

    static final Charset UTF_8 = Charset.forName("UTF-8");
    static final int MAX_BODY_BYTES = 1024 * 1024;

    private HttpCall() {}

    /** 상태 코드와 본문. 본문이 없으면 빈 문자열이다. */
    static final class Response {
        final int status;
        final String body;

        Response(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    /**
     * @param method "GET" 또는 "POST"
     * @param token  null이면 Authorization 헤더를 붙이지 않는다
     * @param body   null이면 본문 없이 보낸다(GET)
     */
    static Response execute(String method, URL url, String token, String body, int connectTimeoutMs,
                            int readTimeoutMs) throws IOException {
        HttpURLConnection c = (HttpURLConnection) url.openConnection();
        try {
            c.setRequestMethod(method);
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setConnectTimeout(connectTimeoutMs);
            c.setReadTimeout(readTimeoutMs);
            c.setRequestProperty("Accept", "application/json");
            if (token != null) c.setRequestProperty("Authorization", "Bearer " + token);
            if (body != null) {
                byte[] bytes = body.getBytes(UTF_8);
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                c.setFixedLengthStreamingMode(bytes.length);
                OutputStream out = c.getOutputStream();
                try {
                    out.write(bytes);
                    out.flush();
                } finally {
                    out.close();
                }
            }
            int status = c.getResponseCode();
            InputStream in = status >= 400 ? c.getErrorStream() : c.getInputStream();
            return new Response(status, in == null ? "" : readAll(in));
        } finally {
            c.disconnect();
        }
    }

    private static String readAll(InputStream in) throws IOException {
        try {
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            int n;
            while ((n = in.read(chunk)) >= 0) {
                buf.write(chunk, 0, n);
                if (buf.size() > MAX_BODY_BYTES) throw new IOException("응답 본문이 너무 크다");
            }
            return new String(buf.toByteArray(), UTF_8);
        } finally {
            in.close();
        }
    }
}
