package com.senseloop.core.integration.http;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import com.senseloop.core.integration.api.CancelRequest;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.integration.http.JsonReader.JsonFormatException;
import com.senseloop.core.session.queue.EventResult;

import org.junit.Test;

import java.util.List;

public class ApiJsonTest {

    // ------------------------------------------------------------------ 요청 만들기

    @Test public void startAttemptBodyMatchesSpecExample() {
        String json = ApiJson.startAttemptBody(new StartAttemptRequest("sensor 01",
                "09ce7a41-dd21-4ad2-876f-2c81895c2e37", "ghost-core-v2"));
        assertEquals("{\"sensorId\":\"sensor 01\",\"requestId\":\"09ce7a41-dd21-4ad2-876f-2c81895c2e37\","
                + "\"coreRuleVersion\":\"ghost-core-v2\"}", json);
    }

    @Test public void missionListIdIsSentWithSelectedMission() {
        String listId = "b3ebe2bd-933d-4074-98b2-7a8ba0961c7b";
        var missions = ApiJson.missions("""
                {"listId":"%s","items":[{"sensorId":"sensor 02","locationName":"Sample",
                    "participationMode":"RECOMMENDED","eligible":true,"cooldownRemainingMs":0}]}
                """.formatted(listId));
        assertEquals(listId, missions.get(0).listId);
        String start = ApiJson.startAttemptBody(new StartAttemptRequest("sensor 02",
                "09ce7a41-dd21-4ad2-876f-2c81895c2e37", "ghost-core-v2", missions.get(0).listId));
        assertTrue(start.contains("\"listId\":\"" + listId + "\""));
    }

    @Test public void gpsBodyHasAllSixKeysInOrder() {
        String json = ApiJson.gpsBody(new GpsAuthRequest("r1", 36.628, 127.457, 12.5,
                "2026-11-22T06:00:10.123Z", 1200));
        assertEquals("{\"requestId\":\"r1\",\"latitude\":36.628,\"longitude\":127.457,\"accuracyMeters\":12.5,"
                + "\"measuredAt\":\"2026-11-22T06:00:10.123Z\",\"fixAgeMs\":1200}", json);
    }

    @Test public void gpsBodyKeepsNegativeAndWholeNumbersReadable() {
        String json = ApiJson.gpsBody(new GpsAuthRequest("r1", -33.0, 0.0, 0.0, "2026-01-01T00:00:00Z", 0));
        assertTrue(json, json.contains("\"latitude\":-33.0,\"longitude\":0.0,\"accuracyMeters\":0.0"));
        // 서버가 읽을 수 있는 JSON이어야 한다
        JsonReader.parse(json);
    }

    @Test public void gpsBodyRejectsNonFiniteNumbers() {
        try {
            ApiJson.gpsBody(new GpsAuthRequest("r1", Double.NaN, 127.0, 5.0, "2026-01-01T00:00:00Z", 0));
            fail();
        } catch (IllegalArgumentException expected) {
            // NaN은 JSON에 쓸 수 없다
        }
    }

    @Test public void cancelBodyUsesUserCancelledReason() {
        assertEquals("{\"requestId\":\"c1\",\"reasonCode\":\"USER_CANCELLED\"}",
                ApiJson.cancelBody(new CancelRequest("c1")));
    }

    @Test public void registrationBody() {
        assertEquals("{\"registrationRequestId\":\"abc\"}", ApiJson.registrationBody("abc"));
    }

    @Test public void quoteEscapesSpecialCharactersAndRoundTrips() {
        String raw = "a\"b\\c\nd\te\u0001f 한글 😀";
        String quoted = ApiJson.quote(raw);
        assertFalse(quoted.contains("\n"));
        assertEquals(raw, JsonReader.parse(quoted));
    }

    // ------------------------------------------------------------------ 응답 읽기

    /** 실제 Backend(main)의 session_view가 돌려주는 모양. 서버 시각은 마이크로초 6자리 + "+00:00"이다. */
    static final String BACKEND_START_RESPONSE = "{\"sessionId\":\"0b9c\",\"sensorId\":\"sensor 07\","
            + "\"status\":\"GPS_PENDING\",\"reasonCode\":null,"
            + "\"startedAt\":\"2026-12-03T01:53:53.123000+00:00\",\"gpsDeadlineAt\":\"2026-12-03T01:56:53.123000+00:00\","
            + "\"gpsReceivedAt\":null,\"activeAt\":null,\"activeDeadlineAt\":null,\"submissionDeadlineAt\":null,"
            + "\"receivedAt\":null,\"storedAt\":null,\"verifiedAt\":null,\"completedAt\":null,"
            + "\"reconciliationDeadlineAt\":null,\"reward\":null,\"researchUploads\":[],"
            + "\"coreRuleVersion\":\"ghost-core-v2\",\"serverNow\":\"2026-12-03T01:53:53.123000+00:00\","
            + "\"sensorBinding\":{\"labId\":\"sensor 07\",\"bleName\":\"opensrc1\",\"packetType\":\"OPENSRC\","
            + "\"latitude\":36.628895,\"longitude\":127.457839},"
            + "\"settings\":{\"version\":\"cfg-2\",\"ruleVersion\":\"rule-2\",\"gpsDeadlineMs\":180000,"
            + "\"activeLimitMs\":300000,\"submissionGraceMs\":600000,\"startRadiusMeters\":50,"
            + "\"startAccuracyMeters\":30,\"maxFixAgeMs\":30000,\"minScanMs\":30000,\"initialHp\":75,"
            + "\"pickaxeLevel\":3,\"miningDamageUnitsPerMs\":14,\"minBleAnimationIntervalMs\":5000}}";

    @Test public void readsStartResponseWithAllSettings() {
        SessionViewDto d = ApiJson.sessionView(BACKEND_START_RESPONSE);
        assertEquals("0b9c", d.sessionId);
        assertEquals("GPS_PENDING", d.status);
        assertNull(d.reasonCode);
        assertEquals("2026-12-03T01:53:53.123000+00:00", d.startedAt);
        assertEquals("2026-12-03T01:53:53.123000+00:00", d.serverNow);
        assertEquals("ghost-core-v2", d.coreRuleVersion);
        assertEquals("opensrc1", d.sensorBinding.bleName);
        assertEquals("OPENSRC", d.sensorBinding.packetType);
        assertEquals(Double.valueOf(36.628895), d.sensorBinding.latitude);
        assertEquals(Long.valueOf(180000), d.settings.gpsDeadlineMs);
        assertEquals(Integer.valueOf(75), d.settings.initialHp);
        assertEquals(Integer.valueOf(14), d.settings.miningDamageUnitsPerMs);
        assertEquals(Long.valueOf(5000), d.settings.minBleAnimationIntervalMs);
        assertTrue(d.researchUploads.isEmpty());
        assertNull(d.reward);
    }

    @Test public void missingMinBleAnimationIntervalStaysNull() {
        // 현재 main의 Backend는 이 키를 보내지 않는다. null로 남아야 Core가 "settings 누락"으로 거절한다.
        String withoutKey = BACKEND_START_RESPONSE.replace(",\"minBleAnimationIntervalMs\":5000", "");
        assertFalse(withoutKey.contains("minBleAnimationIntervalMs"));
        SessionViewDto d = ApiJson.sessionView(withoutKey);
        assertNull(d.settings.minBleAnimationIntervalMs);
        assertEquals(Integer.valueOf(14), d.settings.miningDamageUnitsPerMs);
    }

    @Test public void readsCompletedSessionWithReward() {
        String json = "{\"sessionId\":\"s1\",\"status\":\"COMPLETED\",\"completedAt\":\"2026-12-03T02:00:00.000000+00:00\","
                + "\"reward\":{\"monster\":{\"instanceId\":\"i1\",\"speciesId\":\"fire-1\",\"grade\":\"EPIC\","
                + "\"element\":\"FIRE\",\"isNew\":true},"
                + "\"grants\":[{\"type\":\"COLLECTION_SUCCESS\",\"amountUnits\":1200000},{\"type\":\"FIELD_GAP\",\"amountUnits\":0}],"
                + "\"cooldownUntil\":\"2026-12-03T08:00:00.000000+00:00\"},\"researchUploads\":["
                + "{\"clientUploadId\":\"u1\",\"measurementId\":\"m1\",\"measuredAt\":\"2026-12-03T01:59:00Z\","
                + "\"statusRevision\":2,\"status\":\"UPLOADED\",\"reportedAt\":\"2026-12-03T02:00:01Z\",\"recordId\":null}]}";
        SessionViewDto d = ApiJson.sessionView(json);
        assertEquals("COMPLETED", d.status);
        assertEquals("EPIC", d.reward.monster.grade);
        assertEquals(Boolean.TRUE, d.reward.monster.isNew);
        assertEquals(2, d.reward.grants.size());
        assertEquals(Long.valueOf(1200000), d.reward.grants.get(0).amountUnits);
        assertEquals("FIELD_GAP", d.reward.grants.get(1).type);
        assertEquals(1, d.researchUploads.size());
        assertEquals(2L, d.researchUploads.get(0).statusRevision);
        assertEquals("UPLOADED", d.researchUploads.get(0).status);
        assertNull(d.researchUploads.get(0).recordId);
    }

    @Test public void ignoresUnknownKeys() {
        SessionViewDto d = ApiJson.sessionView("{\"sessionId\":\"s1\",\"status\":\"ACTIVE\",\"futureField\":{\"x\":[1,2]}}");
        assertEquals("ACTIVE", d.status);
        assertNull(d.settings);
        assertNull(d.researchUploads);
    }

    @Test public void sessionViewWithoutSessionIdOrStatusIsUnreadable() {
        for (String bad : new String[]{"{}", "{\"sessionId\":\"s1\"}", "{\"status\":\"ACTIVE\"}", "[]", "\"x\""}) {
            try {
                ApiJson.sessionView(bad);
                fail("읽혀서는 안 된다: " + bad);
            } catch (JsonFormatException expected) {
                // 기대한 오류
            }
        }
    }

    @Test public void wrongTypesAreUnreadable() {
        String[] bad = {
                "{\"sessionId\":1,\"status\":\"ACTIVE\"}",
                "{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"settings\":{\"initialHp\":\"75\"}}",
                "{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"settings\":{\"initialHp\":75.5}}",
                "{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"settings\":[]}",
                "{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"researchUploads\":{}}",
        };
        for (String s : bad) {
            try {
                ApiJson.sessionView(s);
                fail("읽혀서는 안 된다: " + s);
            } catch (JsonFormatException expected) {
                // 기대한 오류
            }
        }
    }

    @Test public void integralDoubleIsAcceptedAsInteger() {
        SessionViewDto d = ApiJson.sessionView(
                "{\"sessionId\":\"s\",\"status\":\"ACTIVE\",\"settings\":{\"initialHp\":75.0,\"gpsDeadlineMs\":1.8e5}}");
        assertEquals(Integer.valueOf(75), d.settings.initialHp);
        assertEquals(Long.valueOf(180000), d.settings.gpsDeadlineMs);
    }

    @Test public void readsGameStateWithNullActiveSession() {
        GameStateDto g = ApiJson.gameState("{\"userId\":\"u1\",\"balanceUnits\":0,\"pickaxeLevel\":1,\"ownedCount\":0,"
                + "\"reservedCount\":0,\"activeSessionId\":null,\"lastSettledAt\":\"2026-12-03T00:00:00+00:00\","
                + "\"serverNow\":\"2026-12-03T01:00:00.000000+00:00\"}");
        assertEquals("u1", g.userId);
        assertNull(g.activeSessionId);
        assertEquals(Long.valueOf(0), g.balanceUnits);
        assertEquals("2026-12-03T01:00:00.000000+00:00", g.serverNow);
    }

    @Test public void readsEventResults() {
        List<EventResult> r = ApiJson.eventResults("{\"results\":["
                + "{\"eventId\":\"ev-1\",\"status\":\"STORED\",\"reasonCode\":null,\"qualification\":\"ACTIVE_QUALIFIED\"},"
                + "{\"eventId\":\"ev-2\",\"status\":\"REJECTED\",\"reasonCode\":\"OBSERVATION_TIME_INVALID\",\"qualification\":null}]}");
        assertEquals(2, r.size());
        assertEquals("ev-1", r.get(0).getEventId());
        assertEquals(EventResult.STORED, r.get(0).getStatus());
        assertEquals("ACTIVE_QUALIFIED", r.get(0).getQualification());
        assertEquals(EventResult.REJECTED, r.get(1).getStatus());
        assertEquals("OBSERVATION_TIME_INVALID", r.get(1).getReasonCode());
        assertNull(r.get(1).getQualification());
    }

    @Test public void eventResultsNeedResultsArray() {
        for (String bad : new String[]{"{}", "{\"results\":[{\"status\":\"STORED\"}]}", "{\"results\":[1]}"}) {
            try {
                ApiJson.eventResults(bad);
                fail("읽혀서는 안 된다: " + bad);
            } catch (JsonFormatException expected) {
                // 기대한 오류
            }
        }
    }

    @Test public void readsErrorCodeAndSessionId() {
        ApiJson.ErrorInfo e = ApiJson.errorInfo("{\"error\":{\"code\":\"SESSION_ALREADY_OCCUPIED\","
                + "\"message\":\"진행 중인 세션이 있습니다.\",\"details\":{\"sessionId\":\"s1\"}}}");
        assertEquals("SESSION_ALREADY_OCCUPIED", e.code);
        assertEquals("s1", e.sessionId);
    }

    @Test public void errorWithNullDetails() {
        ApiJson.ErrorInfo e = ApiJson.errorInfo("{\"error\":{\"code\":\"VALIDATION_ERROR\",\"message\":\"m\",\"details\":null}}");
        assertEquals("VALIDATION_ERROR", e.code);
        assertNull(e.sessionId);
    }

    @Test public void unreadableErrorBodiesGiveNulls() {
        for (String body : new String[]{"", "not json", "[]", "{}", "{\"error\":\"x\"}", "{\"detail\":\"Not Found\"}"}) {
            ApiJson.ErrorInfo e = ApiJson.errorInfo(body);
            assertNull(body, e.code);
            assertNull(body, e.sessionId);
        }
    }

    @Test public void readsAccount() {
        ApiJson.AccountInfo a = ApiJson.account("{\"userId\":\"u9\",\"accessToken\":\"tok\",\"createdAt\":\"x\"}");
        assertEquals("u9", a.userId);
        assertEquals("tok", a.accessToken);
    }
}
