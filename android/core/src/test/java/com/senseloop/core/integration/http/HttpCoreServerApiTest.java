package com.senseloop.core.integration.http;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.CancelRequest;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.MissionDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.research.InMemoryResearchUploadStore;
import com.senseloop.core.research.ResearchStatusReporter;
import com.senseloop.core.research.ResearchUpload;
import com.senseloop.core.research.ResearchUploadQueue;
import com.senseloop.core.research.ResearchUploader;
import com.senseloop.core.session.queue.EventResult;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

public class HttpCoreServerApiTest {

    private FakeServer server;

    private static final HttpCoreServerApi.TokenSource TOKEN = new HttpCoreServerApi.TokenSource() {
        @Override public String accessToken() { return "tok-1"; }
    };

    @Before public void setUp() throws Exception {
        server = new FakeServer();
    }

    @After public void tearDown() {
        server.close();
    }

    private HttpCoreServerApi api() {
        return new HttpCoreServerApi(server.baseUrl(), TOKEN, 1000, 1000);
    }

    private static final StartAttemptRequest START = new StartAttemptRequest("sensor 07",
            "09ce7a41-dd21-4ad2-876f-2c81895c2e37", "ghost-core-v2");

    private static final class ReportStore implements ResearchStatusReporter.Store {
        ResearchUpload entry;
        long finished = -1L;
        String rejection;

        @Override public ResearchUpload nextUnreported() {
            return entry != null && entry.getStatusRevision() > finished ? entry : null;
        }

        @Override public void finishReport(ResearchUpload sent, String error) {
            finished = sent.getStatusRevision();
            rejection = error;
        }
    }

    private static ResearchUpload reportEntry(long revision, ResearchUpload.State state, String recordId) {
        return new ResearchUpload("upload-1", "sensor 07@1796530000", 0L, "old/session",
                "sensor 07", "00:00:00:00:00:00", "23.0", 800L, 1796530000L, null, 1796530000000L,
                state, 0, revision, 1796530000001L, recordId, null);
    }

    @Test public void researchReportReplaysAfterRestartAndSendsLaterStatusSeparately() {
        ReportStore store = new ReportStore();
        store.entry = reportEntry(1, ResearchUpload.State.SENDING, null);
        AtomicLong clock = new AtomicLong();
        server.enqueue(FakeServer.Reply.drop());
        ResearchStatusReporter first = new ResearchStatusReporter(store, api(), Runnable::run, clock::get);
        ResearchUploadQueue queue = new ResearchUploadQueue(new InMemoryResearchUploadStore(),
                new ResearchUploadQueue.Clock() {
                    @Override public long nowElapsedMs() { return clock.get(); }
                    @Override public Long nowTrustedEpochMs() { return null; }
                });
        ResearchUploader uploader = new ResearchUploader(queue, (item, sender) -> {
            throw new AssertionError("Reporting an existing state cannot send to Research");
        }, "mock-sender", Runnable::run, first);
        uploader.pump();
        uploader.pump();
        assertEquals(1, server.received().size());
        assertEquals(-1L, store.finished);

        String identity = "\"clientUploadId\":\"upload-1\",\"measurementId\":\"sensor 07@1796530000\"";
        server.enqueue(200, "{\"currentResearchUpload\":{" + identity
                + ",\"measuredAt\":\"2026-12-06T04:06:40Z\",\"statusRevision\":1,\"status\":\"PENDING\","
                + "\"reportedAt\":\"2026-12-06T04:06:40.001Z\",\"recordId\":null}}");
        ResearchStatusReporter restarted = new ResearchStatusReporter(store, api(), Runnable::run, clock::get);
        restarted.pump();
        assertEquals(1L, store.finished);
        assertArrayEquals(server.received().get(0).body, server.last().body);
        assertEquals("/api/v1/attempts/old%2Fsession/research-upload-status", server.last().path);
        assertEquals("Bearer tok-1", server.last().authorization);
        assertEquals("POST", server.last().method);
        String pending = server.last().bodyText();
        assertTrue(pending.matches("\\{\"reportId\":\"[0-9a-f-]{36}\",\"researchUpload\":\\{.*\\}\\}"));
        assertTrue(pending.contains(identity));
        assertTrue(pending.contains("\"statusRevision\":1,\"status\":\"PENDING\""));

        store.entry = reportEntry(2, ResearchUpload.State.SUCCEEDED, "lab-record-1");
        server.enqueue(200, "{\"currentResearchUpload\":{" + identity
                + ",\"measuredAt\":\"2026-12-06T04:06:40Z\",\"statusRevision\":2,\"status\":\"SUCCEEDED\","
                + "\"reportedAt\":\"2026-12-06T04:06:40.001Z\",\"recordId\":\"lab-record-1\"}}");
        clock.addAndGet(1000L);
        restarted.pump();
        assertEquals(2L, store.finished);
        assertNull(store.rejection);
        assertTrue(server.last().bodyText().contains("\"recordId\":\"lab-record-1\""));
        assertFalse(pending.substring(0, pending.indexOf(",")).equals(
                server.last().bodyText().substring(0, server.last().bodyText().indexOf(","))));
        clock.addAndGet(1000L);
        restarted.pump();
        assertEquals(3, server.received().size());
    }

    @Test public void researchReportPersistsDefinitiveConflictWithoutChangingLabStatus() {
        ReportStore store = new ReportStore();
        store.entry = reportEntry(2, ResearchUpload.State.UNKNOWN, null);
        AtomicLong clock = new AtomicLong();
        server.enqueue(409, "{\"error\":{\"code\":\"IDEMPOTENCY_CONFLICT\"}}");
        ResearchStatusReporter reporter = new ResearchStatusReporter(store, api(), Runnable::run, clock::get);
        reporter.pump();
        assertEquals("IDEMPOTENCY_CONFLICT", store.rejection);
        assertEquals(2L, store.finished);
        assertEquals(ResearchUpload.State.UNKNOWN, store.entry.getState());
        clock.addAndGet(5000L);
        reporter.pump();
        assertEquals(1, server.received().size());
    }

    // ------------------------------------------------------------------ 요청 모양

    @Test public void startAttempt_sendsPostWithBearerTokenAndExactJson() {
        server.enqueue(201, ApiJsonTest.BACKEND_START_RESPONSE);
        ApiResult<SessionViewDto> r = api().startAttempt(START);

        assertTrue(r.isSuccess());
        assertEquals(201, r.getHttpStatus());
        assertEquals("GPS_PENDING", r.getBody().status);
        assertEquals(Long.valueOf(5000), r.getBody().settings.minBleAnimationIntervalMs);

        FakeServer.Received q = server.last();
        assertEquals("POST", q.method);
        assertEquals("/api/v1/attempts", q.path);
        assertEquals("Bearer tok-1", q.authorization);
        assertEquals("application/json; charset=utf-8", q.contentType);
        assertEquals("{\"sensorId\":\"sensor 07\",\"requestId\":\"09ce7a41-dd21-4ad2-876f-2c81895c2e37\","
                + "\"coreRuleVersion\":\"ghost-core-v2\"}", q.bodyText());
    }

    @Test public void resendingSameStartRequestSendsIdenticalBytes() {
        server.enqueue(FakeServer.Reply.drop(), FakeServer.Reply.of(201, ApiJsonTest.BACKEND_START_RESPONSE));
        ApiResult<SessionViewDto> first = api().startAttempt(START);
        ApiResult<SessionViewDto> second = api().startAttempt(START);

        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, first.getKind());
        assertTrue(first.isOutcomeUnknown());
        assertTrue(second.isSuccess());
        List<FakeServer.Received> all = server.received();
        assertEquals(2, all.size());
        assertArrayEquals(all.get(0).body, all.get(1).body);
    }

    @Test public void getGame_sendsGetWithoutBody() {
        server.enqueue(200, "{\"userId\":\"u1\",\"balanceUnits\":5,\"pickaxeLevel\":1,\"ownedCount\":0,\"reservedCount\":0,"
                + "\"activeSessionId\":\"s7\",\"lastSettledAt\":\"x\",\"serverNow\":\"2026-12-03T01:00:00.000000+00:00\"}");
        ApiResult<GameStateDto> r = api().getGame();

        assertTrue(r.isSuccess());
        assertEquals("s7", r.getBody().activeSessionId);
        FakeServer.Received q = server.last();
        assertEquals("GET", q.method);
        assertEquals("/api/v1/me/game", q.path);
        assertEquals(0, q.body.length);
        assertNull(q.contentType);
    }

    @Test public void getAttempt_putsSessionIdInPathAndEncodesIt() {
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"ACTIVE\"}");
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"ACTIVE\"}");
        assertTrue(api().getAttempt("s1").isSuccess());
        assertEquals("/api/v1/attempts/s1", server.last().path);

        assertTrue(api().getAttempt("a b/c?d#e한").isSuccess());
        assertEquals("/api/v1/attempts/a%20b%2Fc%3Fd%23e%ED%95%9C", server.last().path);
    }

    @Test public void getMissions_sendsSelectedViewAndMapsAvailability() {
        server.enqueue(200, """
                {"view":"manual","items":[{"sensorId":"sensor 07","locationName":"도서관 뒤편",
                "participationMode":"MANUAL_ONLY","eligible":false,
                "unavailableReason":"MISSION_COOLDOWN","recommendationScore":null,"cooldownRemainingMs":60000}]}
                """);
        server.enqueue(200, "{\"view\":\"recommended\",\"items\":[]}");
        HttpCoreServerApi client = api();

        ApiResult<List<MissionDto>> manual = client.getMissions(true);
        assertTrue(manual.isSuccess());
        MissionDto mission = manual.getBody().get(0);
        assertEquals("sensor 07", mission.sensorId);
        assertEquals("도서관 뒤편", mission.locationName);
        assertEquals("MANUAL_ONLY", mission.participationMode);
        assertFalse(mission.eligible);
        assertEquals("MISSION_COOLDOWN", mission.unavailableReason);
        assertNull(mission.recommendationScore);
        assertEquals(60_000L, mission.cooldownRemainingMs);
        FakeServer.Received request = server.last();
        assertEquals("GET", request.method);
        assertEquals("/api/v1/missions", request.path);
        assertEquals("view=manual", request.query);
        assertEquals("Bearer tok-1", request.authorization);

        ApiResult<List<MissionDto>> recommended = client.getMissions(false);
        assertTrue(recommended.isSuccess());
        assertTrue(recommended.getBody().isEmpty());
        assertEquals("view=recommended", server.last().query);
    }

    @Test public void getMissions_rejectsResponseWithoutEligibility() {
        server.enqueue(200, """
                {"items":[{"sensorId":"sensor 07","locationName":"도서관 뒤편",
                "participationMode":"MANUAL_ONLY","cooldownRemainingMs":0}]}
                """);

        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, api().getMissions(true).getKind());
    }

    @Test public void authenticateGps_postsToGpsPath() {
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"ACTIVE\",\"activeAt\":\"2026-12-03T01:54:00.000000+00:00\"}");
        ApiResult<SessionViewDto> r = api().authenticateGps("s1",
                new GpsAuthRequest("g1", 36.628, 127.457, 8.0, "2026-12-03T01:53:59.500Z", 400));

        assertTrue(r.isSuccess());
        assertEquals("ACTIVE", r.getBody().status);
        assertEquals("2026-12-03T01:54:00.000000+00:00", r.getBody().activeAt);
        FakeServer.Received q = server.last();
        assertEquals("POST", q.method);
        assertEquals("/api/v1/attempts/s1/gps", q.path);
        assertEquals("{\"requestId\":\"g1\",\"latitude\":36.628,\"longitude\":127.457,\"accuracyMeters\":8.0,"
                + "\"measuredAt\":\"2026-12-03T01:53:59.500Z\",\"fixAgeMs\":400}", q.bodyText());
    }

    @Test public void postObservations_sendsGivenJsonUnchangedAsUtf8() {
        server.enqueue(200, "{\"results\":[{\"eventId\":\"ev-1\",\"status\":\"STORED\",\"reasonCode\":null,"
                + "\"qualification\":\"ACTIVE_QUALIFIED\"}]}");
        // 공백·키 순서·한글·이모지를 그대로 보내야 한다(다시 직렬화하면 안 된다).
        String json = "{ \"events\" : [ {\"eventId\":\"ev-1\", \"note\":\"한글 😀\"} ] }";
        ApiResult<List<EventResult>> r = api().postObservations("s1", json);

        assertTrue(r.isSuccess());
        assertEquals(1, r.getBody().size());
        assertEquals("ev-1", r.getBody().get(0).getEventId());
        assertEquals(EventResult.STORED, r.getBody().get(0).getStatus());
        FakeServer.Received q = server.last();
        assertEquals("/api/v1/attempts/s1/observations", q.path);
        assertArrayEquals(json.getBytes(FakeServer.UTF_8), q.body);
    }

    @Test public void submitCompletion_acceptsBoth202And200() {
        server.enqueue(202, "{\"sessionId\":\"s1\",\"status\":\"COMPLETION_PENDING\"}");
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"COMPLETED\"}");
        String json = "{\"claim\":\"x\"}";

        ApiResult<SessionViewDto> pending = api().submitCompletion("s1", json);
        ApiResult<SessionViewDto> done = api().submitCompletion("s1", json);

        assertTrue(pending.isSuccess());
        assertEquals(202, pending.getHttpStatus());
        assertEquals("COMPLETION_PENDING", pending.getBody().status);
        assertTrue(done.isSuccess());
        assertEquals(200, done.getHttpStatus());
        assertEquals("/api/v1/attempts/s1/submissions", server.last().path);
        assertEquals(json, server.last().bodyText());
    }

    @Test public void cancel_postsReasonCode() {
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"CANCELLED\",\"reasonCode\":\"USER_CANCELLED\"}");
        ApiResult<SessionViewDto> r = api().cancel("s1", new CancelRequest("c1"));

        assertTrue(r.isSuccess());
        assertEquals("CANCELLED", r.getBody().status);
        assertEquals("/api/v1/attempts/s1/cancel", server.last().path);
        assertEquals("{\"requestId\":\"c1\",\"reasonCode\":\"USER_CANCELLED\"}", server.last().bodyText());
    }

    @Test public void terminate_postsCoreJsonAsIs() {
        server.enqueue(200, "{\"sessionId\":\"s1\",\"status\":\"FAILED\",\"reasonCode\":\"BLUETOOTH_OFF\"}");
        String json = "{\"requestId\":\"t1\",\"reasonCode\":\"BLUETOOTH_OFF\",\"offsetMs\":10000}";
        ApiResult<SessionViewDto> r = api().terminate("s1", json);

        assertTrue(r.isSuccess());
        assertEquals("FAILED", r.getBody().status);
        assertEquals("BLUETOOTH_OFF", r.getBody().reasonCode);
        assertEquals("POST", server.last().method);
        assertEquals("/api/v1/attempts/s1/terminations", server.last().path);
        assertEquals("재전송 때 같은 바이트가 되도록 Core 본문을 그대로 보낸다", json, server.last().bodyText());
    }

    @Test public void terminateEvidenceRejectedIsNotUnknown() {
        server.enqueue(422, "{\"error\":{\"code\":\"TERMINATION_EVIDENCE_INVALID\",\"message\":\"m\",\"details\":null}}");
        ApiResult<SessionViewDto> r = api().terminate("s1", "{}");
        assertEquals(422, r.getHttpStatus());
        assertEquals("TERMINATION_EVIDENCE_INVALID", r.getErrorCode());
        assertFalse("거절은 결과를 아는 응답이라 다시 보내지 않는다", r.isOutcomeUnknown());
    }

    // ------------------------------------------------------------------ 오류 응답

    @Test public void httpErrorCarriesCodeAndSessionId() {
        server.enqueue(409, "{\"error\":{\"code\":\"SESSION_ALREADY_OCCUPIED\",\"message\":\"m\",\"details\":{\"sessionId\":\"s9\"}}}");
        ApiResult<SessionViewDto> r = api().startAttempt(START);

        assertEquals(ApiResult.Kind.HTTP_ERROR, r.getKind());
        assertEquals(409, r.getHttpStatus());
        assertEquals("SESSION_ALREADY_OCCUPIED", r.getErrorCode());
        assertEquals("s9", r.getErrorSessionId());
        assertFalse(r.isOutcomeUnknown());
    }

    @Test public void validationErrorHasNoSessionId() {
        server.enqueue(422, "{\"error\":{\"code\":\"VALIDATION_ERROR\",\"message\":\"m\",\"details\":null}}");
        ApiResult<SessionViewDto> r = api().authenticateGps("s1",
                new GpsAuthRequest("g1", 1, 2, 3, "2026-12-03T01:53:59Z", 0));
        assertEquals(422, r.getHttpStatus());
        assertEquals("VALIDATION_ERROR", r.getErrorCode());
        assertNull(r.getErrorSessionId());
        assertFalse(r.isOutcomeUnknown());
    }

    @Test public void errorWithoutBodyStillGivesStatus() {
        server.enqueue(401, "");
        ApiResult<GameStateDto> r = api().getGame();
        assertEquals(ApiResult.Kind.HTTP_ERROR, r.getKind());
        assertEquals(401, r.getHttpStatus());
        assertNull(r.getErrorCode());
    }

    @Test public void errorBodyThatIsNotJsonStillGivesStatus() {
        server.enqueue(404, "<html>Not Found</html>");
        ApiResult<SessionViewDto> r = api().getAttempt("nope");
        assertEquals(404, r.getHttpStatus());
        assertNull(r.getErrorCode());
    }

    @Test public void serverErrorsAndRateLimitMeanOutcomeUnknown() {
        server.enqueue(503, "{\"error\":{\"code\":\"STORAGE_UNAVAILABLE\",\"message\":\"m\",\"details\":null}}");
        server.enqueue(429, "");
        server.enqueue(500, "");
        for (int i = 0; i < 3; i++) {
            ApiResult<SessionViewDto> r = api().submitCompletion("s1", "{}");
            assertEquals(ApiResult.Kind.HTTP_ERROR, r.getKind());
            assertTrue("status " + r.getHttpStatus(), r.isOutcomeUnknown());
        }
    }

    @Test public void redirectIsNotFollowed() {
        // 따라가면 Authorization 헤더와 본문이 다른 주소로 간다. 다른 주소에 정상 응답을 준비해 두고 요청이 한 번뿐인지 본다.
        server.enqueue(FakeServer.Reply.redirect(server.baseUrl() + "/elsewhere"),
                FakeServer.Reply.of(200, "{\"userId\":\"u\"}"));
        ApiResult<GameStateDto> r = api().getGame();
        assertEquals(ApiResult.Kind.HTTP_ERROR, r.getKind());
        assertEquals(302, r.getHttpStatus());
        assertEquals(1, server.received().size());
    }

    @Test public void postRedirectIsNotFollowedEither() {
        server.enqueue(FakeServer.Reply.redirect(server.baseUrl() + "/elsewhere"),
                FakeServer.Reply.of(201, ApiJsonTest.BACKEND_START_RESPONSE));
        ApiResult<SessionViewDto> r = api().startAttempt(START);
        assertEquals(302, r.getHttpStatus());
        assertEquals(1, server.received().size());
    }

    // ------------------------------------------------------------------ 전송 실패

    @Test public void successStatusWithUnreadableBodyIsTransportFailure() {
        server.enqueue(201, "this is not json");
        server.enqueue(200, "{\"sessionId\":\"s1\"}"); // status 없음
        server.enqueue(200, "");
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, api().startAttempt(START).getKind());
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, api().getAttempt("s1").getKind());
        ApiResult<GameStateDto> empty = api().getGame();
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, empty.getKind());
        assertTrue(empty.isOutcomeUnknown());
    }

    @Test public void connectionRefusedIsTransportFailure() {
        int port = server.port();
        server.close();
        HttpCoreServerApi dead = new HttpCoreServerApi("http://127.0.0.1:" + port, TOKEN, 500, 500);
        ApiResult<GameStateDto> r = dead.getGame();
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, r.getKind());
        assertTrue(r.isOutcomeUnknown());
    }

    @Test public void droppedConnectionIsTransportFailure() {
        // JDK의 HttpURLConnection은 GET이 응답 없이 끊기면 한 번 더 보낸다. 두 번 다 끊어서 최종 결과를 본다.
        server.enqueue(FakeServer.Reply.drop(), FakeServer.Reply.drop());
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, api().getGame().getKind());
    }

    @Test public void readTimeoutIsTransportFailure() {
        server.enqueue(FakeServer.Reply.slow(200, "{\"userId\":\"u\"}", 1500));
        HttpCoreServerApi quick = new HttpCoreServerApi(server.baseUrl(), TOKEN, 500, 300);
        long t0 = System.nanoTime();
        ApiResult<GameStateDto> r = quick.getGame();
        long ms = (System.nanoTime() - t0) / 1_000_000;
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, r.getKind());
        assertTrue("시간 제한이 지켜져야 한다: " + ms + "ms", ms < 1400);
    }

    @Test public void oversizedResponseIsTransportFailure() {
        StringBuilder big = new StringBuilder("{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"x\":\"");
        for (int i = 0; i < HttpCall.MAX_BODY_BYTES + 10; i++) big.append('a');
        big.append("\"}");
        server.enqueue(200, big.toString());
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, api().getAttempt("s").getKind());
    }

    // ------------------------------------------------------------------ 토큰

    @Test public void noTokenSourceSendsNoAuthorizationHeader() {
        server.enqueue(401, "{\"error\":{\"code\":\"AUTH_REQUIRED\",\"message\":\"m\",\"details\":null}}");
        ApiResult<GameStateDto> r = new HttpCoreServerApi(server.baseUrl(), null).getGame();
        assertNull(server.last().authorization);
        assertEquals(401, r.getHttpStatus());
        assertEquals("AUTH_REQUIRED", r.getErrorCode());
    }

    @Test public void tokenSourceReturningNullSendsNothing() {
        HttpCoreServerApi noToken = new HttpCoreServerApi(server.baseUrl(), new HttpCoreServerApi.TokenSource() {
            @Override public String accessToken() { return null; }
        });
        ApiResult<GameStateDto> r = noToken.getGame();
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, r.getKind());
        assertEquals(0, server.received().size());
    }

    @Test public void tokenSourceThatThrowsSendsNothing() {
        HttpCoreServerApi broken = new HttpCoreServerApi(server.baseUrl(), new HttpCoreServerApi.TokenSource() {
            @Override public String accessToken() { throw new IllegalStateException("저장 실패"); }
        });
        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, broken.getGame().getKind());
        assertEquals(0, server.received().size());
    }

    // ------------------------------------------------------------------ 주소

    @Test public void baseUrlTrailingSlashIsRemoved() {
        server.enqueue(200, "{\"userId\":\"u\"}");
        new HttpCoreServerApi(server.baseUrl() + "//", TOKEN, 1000, 1000).getGame();
        assertEquals("/api/v1/me/game", server.last().path);
    }

    @Test public void badBaseUrlsAreRejected() {
        String[] bad = {null, "", "ftp://example.com", "127.0.0.1:8000", "http://", "not a url", "file:///etc/passwd"};
        for (String b : bad) {
            try {
                new HttpCoreServerApi(b, TOKEN);
                fail("거절해야 한다: " + b);
            } catch (IllegalArgumentException expected) {
                // 기대한 오류
            }
        }
    }

    @Test public void sessionIdMustNotBeEmpty() {
        try {
            api().getAttempt("");
            fail();
        } catch (IllegalArgumentException expected) {
            assertNotNull(expected.getMessage());
        }
    }
}
