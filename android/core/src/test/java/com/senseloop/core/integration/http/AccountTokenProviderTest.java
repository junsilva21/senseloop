package com.senseloop.core.integration.http;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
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

    /** 이 서버(server)의 계정 값으로 저장된 것. */
    private String stored(String name) {
        return store.get(provider().key(name));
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
        assertEquals("tok-abc", stored(AccountTokenProvider.KEY_TOKEN));
        assertEquals("u1", stored(AccountTokenProvider.KEY_USER_ID));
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
        assertEquals("보내기 전에 저장했어야 한다", "reg-1", stored(AccountTokenProvider.KEY_REGISTRATION_ID));
        assertNull(stored(AccountTokenProvider.KEY_TOKEN));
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
        assertNull(stored(AccountTokenProvider.KEY_TOKEN));
    }

    @Test public void unreadableRegistrationResponseGivesNull() {
        server.enqueue(201, "{\"userId\":\"u1\"}"); // accessToken 없음
        AccountTokenProvider p = provider();
        assertNull(p.accessToken());
        assertNotNull(p.lastFailure());
        assertNull(stored(AccountTokenProvider.KEY_TOKEN));
    }

    @Test public void eachServerKeepsItsOwnAccount() throws Exception {
        FakeServer other = new FakeServer();
        try {
            server.enqueue(201, ACCOUNT);
            other.enqueue(201, "{\"userId\":\"u9\",\"accessToken\":\"tok-other\",\"createdAt\":\"x\"}");
            assertEquals("tok-abc", provider().accessToken());
            AccountTokenProvider second = new AccountTokenProvider(other.baseUrl(), store, ids, 1000, 1000);
            assertEquals("다른 서버에서는 이전 토큰을 쓰지 않고 새로 등록한다", "tok-other", second.accessToken());
            assertEquals(1, other.received().size());
            assertEquals("{\"registrationRequestId\":\"reg-2\"}", other.last().bodyText());
            assertEquals("돌아가면 그 서버의 계정을 다시 쓴다", "tok-abc", provider().accessToken());
            assertEquals(1, server.received().size());
        } finally {
            other.close();
        }
    }

    @Test public void equivalentAddressesShareAccount() {
        assertEquals(AccountTokenProvider.serverKey("http://localhost:8000"),
                AccountTokenProvider.serverKey(HttpCoreServerApi.normalizeBaseUrl("HTTP://LOCALHOST:8000/")));
        assertEquals(AccountTokenProvider.serverKey("http://10.0.2.2"), AccountTokenProvider.serverKey("http://10.0.2.2:80"));
        assertFalse(AccountTokenProvider.serverKey("http://127.0.0.1:8000")
                .equals(AccountTokenProvider.serverKey("http://127.0.0.1:8001")));
    }

    @Test public void resetForgetsAccount() {
        server.enqueue(201, ACCOUNT);
        server.enqueue(201, "{\"userId\":\"u2\",\"accessToken\":\"tok-new\",\"createdAt\":\"x\"}");
        AccountTokenProvider p = provider();
        assertEquals("tok-abc", p.accessToken());

        p.reset();
        assertNull(stored(AccountTokenProvider.KEY_TOKEN));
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
