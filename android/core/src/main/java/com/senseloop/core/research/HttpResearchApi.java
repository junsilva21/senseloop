package com.senseloop.core.research;

import com.senseloop.core.integration.http.JsonReader;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.UnsupportedEncodingException;
import java.net.ConnectException;
import java.net.InetSocketAddress;
import java.net.MalformedURLException;
import java.net.NoRouteToHostException;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.URLEncoder;
import java.net.UnknownHostException;
import java.nio.charset.Charset;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * 연구실 API2 HTTP 구현 (센서 공용 API v4 §2, F3 FR-72~81).
 *
 * 요청: GET {baseUrl}/sensor/sensing/?mac=&sensor=&sender=&mode=mobile&temp=&co2=&time=[&rssi=]
 *   - sensing 뒤의 /를 지킨다(빠지면 301). 마지막 값 뒤에 /를 붙이지 않는다(rssi에 섞여 저장 실패).
 *   - 값은 UTF-8로 퍼센트 인코딩한다. 공백은 %20으로 보낸다("sensor 07" → sensor%2007).
 *   - 인증 헤더는 보내지 않는다. SenseLoop 토큰을 연구실로 보내면 안 된다.
 *
 * 결과 판정
 *   - 연결 단계에서 실패(연결 거절·주소 해석 실패·연결 시간 초과·경로 없음·TLS 실패): NOT_SENT. 요청이 나가지 않았다.
 *   - 요청을 쓰기 시작한 뒤의 실패(쓰기 실패·응답 시간 초과·끊김): UNKNOWN. 연구실이 이미 저장했을 수 있다.
 *   - 200이고 status=success이며 id가 있음: STORED(id).
 *   - 200인데 본문이 다르거나 읽을 수 없음: UNKNOWN(FR-78 2항, 정상 저장을 확정하지 않는다).
 *   - 400: REJECTED(error, missing). 3xx: REJECTED(주소 설정 오류). 그 밖(5xx 등): UNKNOWN.
 *
 * 전송 방식: 소켓에 HTTP/1.1 요청을 직접 한 번 쓴다.
 *   HttpURLConnection은 JDK(응답 없이 끊기면 GET을 한 번 더 보냄)와 Android(OkHttp의 연결 실패 재시도) 모두
 *   전송 계층에서 GET을 다시 보낼 수 있고, 이를 끄는 API가 없다. 연구실 서버는 중복을 지우지 않으므로
 *   한 번의 send()가 요청을 정확히 한 번만 쓰도록 소켓을 직접 다룬다. 연결은 매번 새로 열고(Connection: close)
 *   리다이렉트를 따라가지 않으며 프록시를 쓰지 않는다.
 *   주의: 소켓을 직접 쓰므로 Android의 cleartext 정책(network_security_config)이 적용되지 않는다.
 *   연구실 주소 외의 곳으로 보내지 않도록 baseUrl은 앱 설정에서만 정한다.
 */
public final class HttpResearchApi implements ResearchApi {
    static final Charset UTF_8 = Charset.forName("UTF-8");
    static final Charset ASCII = Charset.forName("US-ASCII");
    static final int MAX_BODY_BYTES = 64 * 1024;
    static final int MAX_HEADER_BYTES = 16 * 1024;

    private final String baseUrl;
    private final boolean https;
    private final String host;
    private final int port;
    private final int connectTimeoutMs;
    private final int readTimeoutMs;

    /** @param baseUrl 예: http://203.255.81.72:10021 (끝의 /는 있어도 없어도 된다). http·https만 받는다 */
    public HttpResearchApi(String baseUrl, int connectTimeoutMs, int readTimeoutMs) {
        if (baseUrl == null || baseUrl.isEmpty()) throw new IllegalArgumentException("baseUrl");
        this.baseUrl = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        URL u;
        try {
            u = new URL(this.baseUrl);
        } catch (MalformedURLException ex) {
            throw new IllegalArgumentException("baseUrl: " + baseUrl, ex);
        }
        String scheme = u.getProtocol().toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) throw new IllegalArgumentException("baseUrl scheme");
        if (u.getHost() == null || u.getHost().isEmpty()) throw new IllegalArgumentException("baseUrl host");
        this.https = scheme.equals("https");
        this.host = u.getHost();
        this.port = u.getPort() != -1 ? u.getPort() : (https ? 443 : 80);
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
        byte[] request;
        try {
            request = requestBytes(new URL(requestUrl(e, sender)));
        } catch (IOException ex) {
            return ResearchResult.notSent("SETUP " + ex.getClass().getSimpleName());
        }
        Socket socket = null;
        try {
            // 1. 연결: 여기까지의 실패는 요청을 한 바이트도 쓰지 않았으므로 NOT_SENT다.
            try {
                socket = connect();
            } catch (ConnectException | UnknownHostException | NoRouteToHostException | SocketTimeoutException ex) {
                return ResearchResult.notSent("CONNECT " + ex.getClass().getSimpleName());
            } catch (IOException ex) {
                return ResearchResult.notSent("CONNECT " + ex.getClass().getSimpleName());
            }
            // 2. 요청을 한 번만 쓴다. 쓰기 시작한 뒤의 실패는 서버가 받았을 수 있으므로 UNKNOWN이다.
            try {
                OutputStream out = socket.getOutputStream();
                out.write(request);
                out.flush();
            } catch (IOException ex) {
                return ResearchResult.unknown("REQUEST " + ex.getClass().getSimpleName());
            }
            // 3. 응답을 읽는다. 다시 보내지 않는다.
            int status;
            String body;
            try {
                InputStream in = new BufferedInputStream(socket.getInputStream());
                int[] statusOut = new int[1];
                body = readResponse(in, statusOut);
                status = statusOut[0];
            } catch (IOException ex) {
                return ResearchResult.unknown("RESPONSE " + ex.getClass().getSimpleName());
            }
            return interpret(status, body);
        } finally {
            if (socket != null) {
                try { socket.close(); } catch (IOException ignored) { }
            }
        }
    }

    private Socket connect() throws IOException {
        Socket plain = new Socket(java.net.Proxy.NO_PROXY);
        try {
            InetSocketAddress addr = new InetSocketAddress(host, port);
            if (addr.isUnresolved()) throw new UnknownHostException(host);
            plain.connect(addr, connectTimeoutMs);
            plain.setSoTimeout(readTimeoutMs);
            plain.setTcpNoDelay(true);
            if (!https) return plain;
            SSLSocket tls = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault())
                    .createSocket(plain, host, port, true);
            SSLParameters params = tls.getSSLParameters();
            params.setEndpointIdentificationAlgorithm("HTTPS");
            tls.setSSLParameters(params);
            tls.setSoTimeout(connectTimeoutMs);
            tls.startHandshake(); // 핸드셰이크까지는 요청을 쓰기 전이다
            tls.setSoTimeout(readTimeoutMs);
            return tls;
        } catch (IOException | RuntimeException ex) {
            try { plain.close(); } catch (IOException ignored) { }
            throw ex;
        }
    }

    private byte[] requestBytes(URL url) {
        String target = url.getFile(); // 경로 + ?쿼리. 값은 이미 인코딩되어 있다
        boolean defaultPort = port == (https ? 443 : 80);
        String hostHeader = (host.indexOf(':') >= 0 ? "[" + host + "]" : host) + (defaultPort ? "" : ":" + port);
        String req = "GET " + target + " HTTP/1.1\r\n"
                + "Host: " + hostHeader + "\r\n"
                + "Accept: application/json\r\n"
                + "User-Agent: SenseLoop-Core\r\n"
                + "Connection: close\r\n"
                + "\r\n";
        return req.getBytes(ASCII);
    }

    /** 상태 줄·헤더·본문을 읽는다(Content-Length, chunked, 연결 종료까지). 1xx 중간 응답은 건너뛴다. */
    static String readResponse(InputStream in, int[] statusOut) throws IOException {
        int status;
        long contentLength;
        boolean chunked;
        while (true) {
            String statusLine = readLine(in);
            if (statusLine == null) throw new IOException("응답 없음");
            String[] parts = statusLine.split(" ", 3);
            if (parts.length < 2 || !parts[0].startsWith("HTTP/")) throw new IOException("상태 줄 형식 오류");
            try {
                status = Integer.parseInt(parts[1]);
            } catch (NumberFormatException ex) {
                throw new IOException("상태 코드 형식 오류");
            }
            contentLength = -1;
            chunked = false;
            int headerBytes = 0;
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                headerBytes += line.length();
                if (headerBytes > MAX_HEADER_BYTES) throw new IOException("헤더가 너무 큼");
                int colon = line.indexOf(':');
                if (colon <= 0) continue;
                String name = line.substring(0, colon).trim().toLowerCase(Locale.ROOT);
                String value = line.substring(colon + 1).trim();
                if (name.equals("content-length")) {
                    try {
                        contentLength = Long.parseLong(value);
                    } catch (NumberFormatException ex) {
                        throw new IOException("Content-Length 형식 오류");
                    }
                } else if (name.equals("transfer-encoding")
                        && value.toLowerCase(Locale.ROOT).contains("chunked")) {
                    chunked = true;
                }
            }
            if (line == null) throw new IOException("헤더 도중 끊김");
            if (status >= 100 && status < 200) continue;
            break;
        }
        statusOut[0] = status;
        if (status == 204 || status == 304) return "";
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        if (chunked) {
            while (true) {
                String sizeLine = readLine(in);
                if (sizeLine == null) throw new IOException("chunk 도중 끊김");
                int semi = sizeLine.indexOf(';');
                long size;
                try {
                    size = Long.parseLong((semi >= 0 ? sizeLine.substring(0, semi) : sizeLine).trim(), 16);
                } catch (NumberFormatException ex) {
                    throw new IOException("chunk 크기 형식 오류");
                }
                if (size == 0) break;
                copy(in, body, size);
                if (readLine(in) == null) throw new IOException("chunk 도중 끊김");
            }
        } else if (contentLength >= 0) {
            copy(in, body, contentLength);
        } else {
            copy(in, body, -1);
        }
        return new String(body.toByteArray(), UTF_8);
    }

    /** n바이트(음수면 끝까지)를 옮긴다. n바이트가 오기 전에 끊기면 IOException. */
    private static void copy(InputStream in, ByteArrayOutputStream out, long n) throws IOException {
        byte[] buf = new byte[4096];
        long left = n;
        while (n < 0 || left > 0) {
            int want = n < 0 ? buf.length : (int) Math.min(buf.length, left);
            int r = in.read(buf, 0, want);
            if (r == -1) {
                if (n < 0) return;
                throw new IOException("본문 도중 끊김");
            }
            out.write(buf, 0, r);
            if (out.size() > MAX_BODY_BYTES) throw new IOException("본문이 너무 큼");
            left -= r;
        }
    }

    /** CRLF(또는 LF)로 끝나는 한 줄. 아무것도 읽기 전에 끝나면 null. */
    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int b;
        boolean any = false;
        while ((b = in.read()) != -1) {
            any = true;
            if (b == '\n') break;
            if (b != '\r') line.write(b);
            if (line.size() > MAX_HEADER_BYTES) throw new IOException("줄이 너무 김");
        }
        if (!any) return null;
        if (b == -1) throw new IOException("줄 도중 끊김");
        return new String(line.toByteArray(), ASCII);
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

    static String enc(String v) {
        try {
            return URLEncoder.encode(v, "UTF-8").replace("+", "%20");
        } catch (UnsupportedEncodingException ex) {
            throw new IllegalStateException(ex);
        }
    }
}
