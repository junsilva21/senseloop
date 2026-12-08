package com.senseloop.core.integration.http;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import com.senseloop.core.integration.CoreSessionController;
import com.senseloop.core.integration.InMemoryKeyValueStore;
import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.GameStateDto;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

public class AccountTokenProviderTest {

    private FakeServer server;
    private InMemoryKeyValueStore store;
    private int uuidCount;

    private final CoreSessionController.Ids ids = new CoreSessionController.Ids() {
        @Override public String newUuid() { return "reg-" + (++uuidCount); }
    };

    private static final String ACCOUNT = "{\"userId\":\"u1\",\"accessToken\":\"tok-abc\",\"createdAt\":\"2026-12-03T01:00:00+00:00\"}";

    @Before public void setUp() throws Exception {
        server = new FakeServer();
        store = new InMemoryKeyValueStore();
        uuidCount = 0;
    }

    @After public void tearDown() {
        server.close();
    }

    private AccountTokenProvider provider() {
        return new AccountTokenProvider(server.baseUrl(), store, ids, 1000, 1000);
    }

    @Test public void registersOnceAndReusesStoredToken() {
        server.enqueue(201, ACCOUNT);
        AccountTokenProvider p = provider();

        assertEquals("tok-abc", p.accessToken());
        assertEquals("tok-abc", p.accessToken());

        assertEquals(1, server.received().size());
        FakeServer.Received q = server.last();
        assertEquals("POST", q.method);
        assertEquals("/api/v1/users", q.path);
        assertNull("등록 요청에는 토큰이 없다", q.authorization);
        assertEquals("{\"registrationRequestId\":\"reg-1\"}", q.bodyText());
        assertEquals("tok-abc", store.get(AccountTokenProvider.KEY_TOKEN));
        assertEquals("u1", store.get(AccountTokenProvider.KEY_USER_ID));
        assertNull(p.lastFailure());
    }

    @Test public void newInstanceWithSameStoreDoesNotRegisterAgain() {
        server.enqueue(201, ACCOUNT);
        assertEquals("tok-abc", provider().accessToken());
        assertEquals("tok-abc", provider().accessToken());
        assertEquals(1, server.received().size());
    }

    @Test public void registrationIdIsSavedBeforeSendingAndReusedAfterFailure() {
        server.enqueue(FakeServer.Reply.drop(), FakeServer.Reply.of(201, ACCOUNT));
        AccountTokenProvider p = provider();

        assertNull(p.accessToken());
        assertEquals("보내기 전에 저장했어야 한다", "reg-1", store.get(AccountTokenProvider.KEY_REGISTRATION_ID));
        assertNull(store.get(AccountTokenProvider.KEY_TOKEN));
        assertNotNull(p.lastFailure());

        assertEquals("tok-abc", p.accessToken());
        assertEquals("재시도는 같은 ID를 쓴다", 1, uuidCount);
        assertEquals("{\"registrationRequestId\":\"reg-1\"}", server.received().get(0).bodyText());
        assertEquals("{\"registrationRequestId\":\"reg-1\"}", server.received().get(1).bodyText());
        assertNull(p.lastFailure());
    }

    @Test public void serverNotConfiguredGivesNullAndReason() {
        server.enqueue(503, "{\"error\":{\"code\":\"SERVER_NOT_CONFIGURED\",\"message\":\"m\",\"details\":null}}");
        AccountTokenProvider p = provider();
        assertNull(p.accessToken());
        assertTrue(p.lastFailure(), p.lastFailure().contains("503 SERVER_NOT_CONFIGURED"));
        assertNull(store.get(AccountTokenProvider.KEY_TOKEN));
    }

    @Test public void unreadableRegistrationResponseGivesNull() {
        server.enqueue(201, "{\"userId\":\"u1\"}"); // accessToken 없음
        AccountTokenProvider p = provider();
        assertNull(p.accessToken());
        assertNotNull(p.lastFailure());
        assertNull(store.get(AccountTokenProvider.KEY_TOKEN));
    }

    @Test public void resetForgetsAccount() {
        server.enqueue(201, ACCOUNT);
        server.enqueue(201, "{\"userId\":\"u2\",\"accessToken\":\"tok-new\",\"createdAt\":\"x\"}");
        AccountTokenProvider p = provider();
        assertEquals("tok-abc", p.accessToken());

        p.reset();
        assertNull(store.get(AccountTokenProvider.KEY_TOKEN));
        assertEquals("tok-new", p.accessToken());
        assertEquals("{\"registrationRequestId\":\"reg-2\"}", server.last().bodyText());
    }

    @Test public void worksAsTokenSourceForApi() {
        server.enqueue(201, ACCOUNT);
        server.enqueue(200, "{\"userId\":\"u1\",\"balanceUnits\":0,\"activeSessionId\":null}");
        HttpCoreServerApi api = new HttpCoreServerApi(server.baseUrl(), provider(), 1000, 1000);

        ApiResult<GameStateDto> r = api.getGame();

        assertTrue(r.isSuccess());
        assertEquals(2, server.received().size());
        assertEquals("/api/v1/users", server.received().get(0).path);
        assertEquals("/api/v1/me/game", server.received().get(1).path);
        assertEquals("Bearer tok-abc", server.received().get(1).authorization);
    }

    @Test public void apiSendsNothingWhenRegistrationFails() {
        server.enqueue(503, "{\"error\":{\"code\":\"SERVER_NOT_CONFIGURED\",\"message\":\"m\",\"details\":null}}");
        HttpCoreServerApi api = new HttpCoreServerApi(server.baseUrl(), provider(), 1000, 1000);

        ApiResult<GameStateDto> r = api.getGame();

        assertEquals(ApiResult.Kind.TRANSPORT_FAILURE, r.getKind());
        assertEquals("등록 요청 한 번뿐이다", 1, server.received().size());
    }
}
