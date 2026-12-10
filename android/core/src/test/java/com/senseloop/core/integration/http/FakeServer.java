package com.senseloop.core.integration.http;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedList;
import java.util.List;
import java.util.Queue;

/**
 * 테스트용 HTTP 서버. 127.0.0.1의 빈 포트에서 돌고, 받은 요청을 기록하고, 미리 정해 둔 응답을 차례로 돌려준다.
 * 응답을 다 쓰면 500을 돌려준다.
 */
final class FakeServer implements AutoCloseable {

    static final Charset UTF_8 = Charset.forName("UTF-8");

    /** 서버가 받은 요청 하나 */
    static final class Received {
        final String method;
        final String path;
        final String query;
        final String authorization;
        final String contentType;
        final byte[] body;

        Received(String method, String path, String query, String authorization, String contentType, byte[] body) {
            this.method = method;
            this.path = path;
            this.query = query;
            this.authorization = authorization;
            this.contentType = contentType;
            this.body = body;
        }

        String bodyText() {
            return new String(body, UTF_8);
        }
    }

    /** 돌려줄 응답 하나 */
    static final class Reply {
        final int status;
        final String body;
        final long delayMs;
        final boolean dropConnection;
        final String location;

        Reply(int status, String body, long delayMs, boolean dropConnection, String location) {
            this.status = status;
            this.body = body;
            this.delayMs = delayMs;
            this.dropConnection = dropConnection;
            this.location = location;
        }

        static Reply of(int status, String body) { return new Reply(status, body, 0, false, null); }
        static Reply slow(int status, String body, long delayMs) { return new Reply(status, body, delayMs, false, null); }
        static Reply drop() { return new Reply(0, "", 0, true, null); }
        static Reply redirect(String location) { return new Reply(302, "", 0, false, location); }
    }

    private final HttpServer server;
    private final Queue<Reply> replies = new LinkedList<Reply>();
    private final List<Received> received = Collections.synchronizedList(new ArrayList<Received>());

    FakeServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        server.createContext("/", new HttpHandler() {
            @Override public void handle(HttpExchange ex) throws IOException {
                byte[] body = readAll(ex.getRequestBody());
                received.add(new Received(ex.getRequestMethod(), ex.getRequestURI().getRawPath(),
                        ex.getRequestURI().getRawQuery(),
                        ex.getRequestHeaders().getFirst("Authorization"),
                        ex.getRequestHeaders().getFirst("Content-Type"), body));
                Reply reply;
                synchronized (replies) {
                    reply = replies.poll();
                }
                if (reply == null) reply = Reply.of(500, "");
                if (reply.dropConnection) {
                    ex.close(); // 응답 없이 연결을 끊는다
                    return;
                }
                if (reply.delayMs > 0) {
                    try { Thread.sleep(reply.delayMs); } catch (InterruptedException ignored) { }
                }
                byte[] out = reply.body.getBytes(UTF_8);
                ex.getResponseHeaders().add("Content-Type", "application/json");
                if (reply.location != null) ex.getResponseHeaders().add("Location", reply.location);
                ex.sendResponseHeaders(reply.status, out.length == 0 ? -1 : out.length);
                if (out.length > 0) {
                    OutputStream os = ex.getResponseBody();
                    os.write(out);
                    os.close();
                }
                ex.close();
            }
        });
        server.start();
    }

    String baseUrl() {
        return "http://127.0.0.1:" + server.getAddress().getPort();
    }

    int port() {
        return server.getAddress().getPort();
    }

    void enqueue(Reply... r) {
        synchronized (replies) {
            for (Reply x : r) replies.add(x);
        }
    }

    void enqueue(int status, String body) {
        enqueue(Reply.of(status, body));
    }

    List<Received> received() {
        synchronized (received) {
            return new ArrayList<Received>(received);
        }
    }

    Received last() {
        List<Received> all = received();
        return all.get(all.size() - 1);
    }

    @Override public void close() {
        server.stop(0);
    }

    private static byte[] readAll(InputStream in) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) >= 0) buf.write(chunk, 0, n);
        return buf.toByteArray();
    }
}
