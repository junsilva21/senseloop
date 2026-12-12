package com.senseloop.core.research;

import com.senseloop.core.integration.InMemoryKeyValueStore;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Pattern;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

/**
 * 연구실 API2 HTTP 구현을 로컬 Mock 서버로 시험한다(실서버로 보내지 않는다).
 * 요청 형식(센서 공용 API v4 §2)과 결과 판정(F3 FR-78~81)을 확인한다.
 */
public class HttpResearchApiTest {

    HttpServer server;
    String base;
    final List<String> requests = Collections.synchronizedList(new ArrayList<String>());
    final List<String> authHeaders = Collections.synchronizedList(new ArrayList<String>());
    volatile int status = 200;
    volatile String body = "{\"status\": \"success\", \"message\": \"Data received\", \"id\": 123}";
    volatile long delayMs = 0;

    static final String SENDER = "6f1c2b9e-1111-4a2b-9c3d-000000000001";

    @Before
    public void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", new HttpHandler() {
            @Override
            public void handle(HttpExchange ex) throws IOException {
                requests.add(ex.getRequestMethod() + " " + ex.getRequestURI().getRawPath() + "?"
                        + ex.getRequestURI().getRawQuery());
                String auth = ex.getRequestHeaders().getFirst("Authorization");
                if (auth != null) authHeaders.add(auth);
                if (delayMs > 0) {
                    try { Thread.sleep(delayMs); } catch (InterruptedException ignored) { }
                }
                byte[] b = body.getBytes(StandardCharsets.UTF_8);
                ex.sendResponseHeaders(status, b.length == 0 ? -1 : b.length);
                if (b.length > 0) {
                    OutputStream os = ex.getResponseBody();
                    os.write(b);
                    os.close();
                }
                ex.close();
            }
        });
        server.start();
        base = "http://127.0.0.1:" + server.getAddress().getPort();
    }

    @After
    public void stopServer() {
        server.stop(0);
    }

    static ResearchUpload entry(Integer rssi) {
        return new ResearchUpload("upl-1", "sensor 07@1795498417", 0, "s1", "sensor 07", "AA:BB:CC:DD:EE:01", "-0.05",
                612, 1_795_498_417L, rssi, 1_795_498_417_000L, ResearchUpload.State.SENDING, 0, 1, null, null, null);
    }

    @Test
    public void request_followsApiV4Format() {
        ResearchResult r = new HttpResearchApi(base + "/").send(entry(-71), SENDER);
        assertEquals(ResearchResult.Kind.STORED, r.getKind());
        assertEquals("123", r.getRecordId());
        assertEquals(1, requests.size());
        assertEquals("GET /sensor/sensing/?mac=AA%3ABB%3ACC%3ADD%3AEE%3A01&sensor=sensor%2007&sender=" + SENDER
                + "&mode=mobile&temp=-0.05&co2=612&time=1795498417&rssi=-71", requests.get(0));
        assertTrue("연구실에는 인증 헤더를 보내지 않는다", authHeaders.isEmpty());
    }

    @Test
    public void rssiIsOptional_andNoTrailingSlash() {
        new HttpResearchApi(base).send(entry(null), SENDER);
        String q = requests.get(0);
        assertTrue(q, q.endsWith("&time=1795498417"));
        assertTrue(q, Pattern.compile("^GET /sensor/sensing/\\?").matcher(q).find());
    }

    @Test
    public void ok200WithoutSuccessOrId_isUnknown() {
        body = "{\"status\": \"success\", \"message\": \"Data received\"}";
        assertEquals(ResearchResult.Kind.UNKNOWN, new HttpResearchApi(base).send(entry(-71), SENDER).getKind());
        body = "{\"status\": \"error\", \"id\": 5}";
        assertEquals(ResearchResult.Kind.UNKNOWN, new HttpResearchApi(base).send(entry(-71), SENDER).getKind());
        body = "<html>proxy</html>";
        assertEquals(ResearchResult.Kind.UNKNOWN, new HttpResearchApi(base).send(entry(-71), SENDER).getKind());
    }

    @Test
    public void http400_isRejectedWithErrorAndMissing() {
        status = 400;
        body = "{\"error\": \"Missing required parameters\", \"missing\": [\"mac\"]}";
        ResearchResult r = new HttpResearchApi(base).send(entry(-71), SENDER);
        assertEquals(ResearchResult.Kind.REJECTED, r.getKind());
        assertEquals("HTTP 400 error=Missing required parameters missing=[mac]", r.getDetail());
        assertNull(r.getRecordId());
    }

    @Test
    public void redirect_isRejectedAndNotFollowed() {
        status = 301;
        body = "";
        ResearchResult r = new HttpResearchApi(base).send(entry(-71), SENDER);
        assertEquals(ResearchResult.Kind.REJECTED, r.getKind());
        assertEquals(1, requests.size());
    }

    @Test
    public void serverError5xx_isUnknown() {
        status = 502;
        body = "bad gateway";
        assertEquals(ResearchResult.Kind.UNKNOWN, new HttpResearchApi(base).send(entry(-71), SENDER).getKind());
    }

    @Test
    public void responseTimeout_afterRequestSent_isUnknown() {
        delayMs = 1_500;
        ResearchResult r = new HttpResearchApi(base, 1_000, 300).send(entry(-71), SENDER);
        assertEquals(ResearchResult.Kind.UNKNOWN, r.getKind());
        assertTrue(r.getDetail(), r.getDetail().startsWith("RESPONSE"));
    }

    @Test
    public void connectionRefused_isNotSent() throws IOException {
        int closedPort;
        ServerSocket s = new ServerSocket(0);
        closedPort = s.getLocalPort();
        s.close();
        ResearchResult r = new HttpResearchApi("http://127.0.0.1:" + closedPort).send(entry(-71), SENDER);
        assertEquals(ResearchResult.Kind.NOT_SENT, r.getKind());
        assertTrue(r.getDetail(), r.getDetail().startsWith("CONNECT"));
    }

    @Test
    public void interpret_numericIdForms() {
        assertEquals("123", HttpResearchApi.interpret(200, "{\"status\":\"success\",\"id\":123}").getRecordId());
        assertEquals("123", HttpResearchApi.interpret(200, "{\"status\":\"success\",\"id\":123.0}").getRecordId());
        assertEquals("abc", HttpResearchApi.interpret(200, "{\"status\":\"success\",\"id\":\"abc\"}").getRecordId());
        assertEquals(ResearchResult.Kind.UNKNOWN,
                HttpResearchApi.interpret(200, "{\"status\":\"success\",\"id\":\"\"}").getKind());
    }

    // ---------------------------------------------------------------- 전송 계층 재시도 없음

    /**
     * 요청 줄을 받을 때마다 count를 올리고 reply(빈 문자열이면 응답 없이)를 보낸 뒤 연결을 닫는 원시 TCP 서버.
     * HttpServer와 달리 응답 유실·잘린 응답을 그대로 만들 수 있다.
     */
    static final class RawServer implements AutoCloseable {
        final ServerSocket ss;
        final AtomicInteger requests = new AtomicInteger();
        final Thread thread;

        RawServer(final String reply) throws IOException {
            ss = new ServerSocket(0, 50, java.net.InetAddress.getByName("127.0.0.1"));
            thread = new Thread(new Runnable() {
                @Override public void run() {
                    while (!ss.isClosed()) {
                        try (Socket c = ss.accept()) {
                            BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(),
                                    StandardCharsets.US_ASCII));
                            String line = r.readLine();
                            if (line == null) continue;
                            requests.incrementAndGet();
                            while ((line = r.readLine()) != null && !line.isEmpty()) { }
                            if (!reply.isEmpty()) {
                                c.getOutputStream().write(reply.getBytes(StandardCharsets.UTF_8));
                                c.getOutputStream().flush();
                            }
                        } catch (IOException ignored) {
                            // 닫힘
                        }
                    }
                }
            });
            thread.setDaemon(true);
            thread.start();
        }

        String base() { return "http://127.0.0.1:" + ss.getLocalPort(); }

        @Override public void close() throws IOException { ss.close(); }
    }

    @Test
    public void responseLost_afterRequest_isUnknown_andSentExactlyOnce() throws Exception {
        try (RawServer raw = new RawServer("")) {
            ResearchResult r = new HttpResearchApi(raw.base(), 1_000, 1_000).send(entry(-71), SENDER);
            assertEquals(ResearchResult.Kind.UNKNOWN, r.getKind());
            assertTrue(r.getDetail(), r.getDetail().startsWith("RESPONSE"));
            Thread.sleep(300); // 재시도가 있었다면 도착할 시간을 준다
            assertEquals("전송 계층이 GET을 다시 보내면 안 된다", 1, raw.requests.get());
        }
    }

    @Test
    public void truncatedBody_isUnknown_andSentOnce() throws Exception {
        try (RawServer raw = new RawServer("HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{\"status\":")) {
            ResearchResult r = new HttpResearchApi(raw.base(), 1_000, 1_000).send(entry(-71), SENDER);
            assertEquals(ResearchResult.Kind.UNKNOWN, r.getKind());
            Thread.sleep(300);
            assertEquals(1, raw.requests.get());
        }
    }

    @Test
    public void chunkedAndUntilCloseBodies_areRead() throws Exception {
        String chunked = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                + "10\r\n{\"status\": \"succ\r\n11\r\ness\", \"id\": 4567}\r\n0\r\n\r\n";
        try (RawServer raw = new RawServer(chunked)) {
            ResearchResult r = new HttpResearchApi(raw.base()).send(entry(-71), SENDER);
            assertEquals(ResearchResult.Kind.STORED, r.getKind());
            assertEquals("4567", r.getRecordId());
        }
        String untilClose = "HTTP/1.1 100 Continue\r\n\r\nHTTP/1.0 200 OK\r\n\r\n{\"status\":\"success\",\"id\":8}";
        try (RawServer raw = new RawServer(untilClose)) {
            assertEquals("8", new HttpResearchApi(raw.base()).send(entry(-71), SENDER).getRecordId());
        }
    }

    @Test(expected = IllegalArgumentException.class)
    public void unsupportedScheme_isRejectedAtConstruction() {
        new HttpResearchApi("ftp://127.0.0.1:21");
    }

    @Test
    public void senderId_isCreatedOnceAndKept() {
        InMemoryKeyValueStore kv = new InMemoryKeyValueStore();
        String first = ResearchSenderId.get(kv);
        assertEquals(first, ResearchSenderId.get(kv));
        assertTrue(first, first.matches("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"));
    }

    @Test
    public void queueAndHttp_endToEndAgainstMockServer() {
        ResearchUploadQueueTest.FakeClock clock = new ResearchUploadQueueTest.FakeClock();
        InMemoryResearchUploadStore store = new InMemoryResearchUploadStore();
        ResearchUploadQueue q = new ResearchUploadQueue(store, clock);
        q.offer(ResearchUploadQueueTest.ok(ResearchUploadQueueTest.TS), ResearchUploadQueueTest.MAC, -71, "s1");
        HttpResearchApi api = new HttpResearchApi(base);
        ResearchUpload e = q.next();
        q.onResult(e, api.send(e, SENDER));
        assertEquals(ResearchUpload.State.SUCCEEDED, q.get(e.getMeasurementId()).getState());
        assertEquals("123", q.get(e.getMeasurementId()).getRecordId());
        assertEquals(1, requests.size());
    }
}
