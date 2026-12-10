package kr.ac.cbnu.senseloop.corebridge;

import com.senseloop.core.integration.InMemoryKeyValueStore;
import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.http.HttpCoreServerApi;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;

import kr.ac.cbnu.senseloop.UiIntegrationContract.ActionRequest;
import kr.ac.cbnu.senseloop.UiIntegrationContract.ArtworkKey;
import kr.ac.cbnu.senseloop.UiIntegrationContract.Event;

/** Exercises the shared HTTP client and the economy write replay boundary without Android. */
public final class GameEconomySmokeTest {
    private final Queue<Reply> replies = new ConcurrentLinkedQueue<>();
    private final Queue<String> requests = new ConcurrentLinkedQueue<>();

    public static void main(String[] args) throws IOException {
        GameEconomySmokeTest test = new GameEconomySmokeTest();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/api/v1/me/", test::respond);
        server.start();
        try {
            test.verify("http://127.0.0.1:" + server.getAddress().getPort());
        } finally {
            server.stop(0);
        }
        System.out.println("Game economy HTTP and idempotency checks passed");
    }

    private void verify(String url) {
        HttpCoreServerApi api = new HttpCoreServerApi(url, () -> "fixture");
        InMemoryKeyValueStore storage = new InMemoryKeyValueStore();
        GameEconomyActions actions = new GameEconomyActions(api, storage, url);

        reply(200, """
                {"slots":[{"slotId":"slot-10","visibility":"HIDDEN","discovered":false,
                "ownedCount":0,"speciesId":"normal-ghost","displayName":"hidden"}]}
                """);
        var hidden = api.getCollection().getBody().get(0);
        check(!hidden.discovered && hidden.speciesId == null && hidden.displayName == null, "hidden slot");
        expect("GET", "/collection", "");

        reply(200, """
                {"items":[{"instanceId":"old monster","speciesId":"epic-earth","grade":"EPIC",
                "element":"EARTH","displayName":"이끼돌","productionRateUnitsPerMs":3}],
                "reservedCount":1,"capacity":20}
                """);
        var inventory = api.getInventory().getBody();
        check(inventory.items.size() == 1 && inventory.reservedCount == 1 && inventory.capacity == 20,
                "inventory, reservation and capacity");
        check(ArtworkKey.forSpecies(inventory.items.get(0).speciesId, inventory.items.get(0).grade,
                inventory.items.get(0).element) == ArtworkKey.EARTH_EPIC, "owned artwork");
        expect("GET", "/monsters", "");

        reply(200, """
                {"balanceUnits":1200000000,"estimatedPendingUnits":3000,"lastSettledAt":"stamp"}
                """);
        var wallet = api.getWallet().getBody();
        check(wallet.balanceUnits == 1200000000L && wallet.estimatedPendingUnits == 3000, "wallet");
        expect("GET", "/wallet", "");

        reply(200, """
                {"level":3,"miningDamageUnitsPerMs":14,"nextUpgradeCostUnits":null}
                """);
        var pickaxe = api.getPickaxe().getBody();
        check(pickaxe.level == 3 && pickaxe.miningDamageUnitsPerMs == 14
                && pickaxe.nextUpgradeCostUnits == null, "max level");
        expect("GET", "/pickaxe", "");

        reply(200, """
                {"instanceId":"old monster","releasedAt":"stamp","ownedCount":0,
                "balanceUnits":1200000000,"lastSettledAt":"stamp"}
                """);
        check(actions.submit(new ActionRequest(Event.RELEASE_INSTANCE, "old monster", "release-id")).isSuccess(),
                "release acknowledged");
        expect("POST", "/monsters/old%20monster/release", "{\"requestId\":\"release-id\"}");

        reply(200, "{}");
        check(actions.submit(new ActionRequest(Event.SETTLE_PRODUCTION, "", "settle-id")).isOutcomeUnknown(),
                "incomplete success is ambiguous");
        expect("POST", "/wallet/settlements", "{\"requestId\":\"settle-id\"}");
        reply(200, """
                {"creditedUnits":3000,"balanceUnits":1200003000,"settledAt":"stamp"}
                """);
        check(actions.submit(new ActionRequest(Event.SETTLE_PRODUCTION, "", "different-id")).isSuccess(),
                "settlement replay");
        expect("POST", "/wallet/settlements", "{\"requestId\":\"settle-id\"}");

        reply(503, "{}");
        check(actions.submit(new ActionRequest(Event.UPGRADE_PICKAXE, "2", "upgrade-id")).isOutcomeUnknown(),
                "temporary failure preserves upgrade");
        expect("POST", "/pickaxe/upgrades", "{\"requestId\":\"upgrade-id\",\"expectedLevel\":2}");

        GameEconomyActions reopened = new GameEconomyActions(api, storage, url + "/");
        reply(200, """
                {"level":2,"miningDamageUnitsPerMs":12,"chargedUnits":300000000,
                "balanceUnits":900003000,"lastSettledAt":"stamp"}
                """);
        check(reopened.submit(new ActionRequest(Event.UPGRADE_PICKAXE, "3", "changed-id")).isSuccess(),
                "reopen replays the previous request and level");
        expect("POST", "/pickaxe/upgrades", "{\"requestId\":\"upgrade-id\",\"expectedLevel\":2}");

        reply(409, "{\"error\":{\"code\":\"INSUFFICIENT_BALANCE\"}}");
        ApiResult<Boolean> rejected = reopened.submit(new ActionRequest(Event.UPGRADE_PICKAXE, "3", "new-id"));
        check(!rejected.isOutcomeUnknown() && "INSUFFICIENT_BALANCE".equals(rejected.getErrorCode()),
                "definitive rejection");
        expect("POST", "/pickaxe/upgrades", "{\"requestId\":\"new-id\",\"expectedLevel\":3}");

        reply(409, "{\"error\":{\"code\":\"INSUFFICIENT_BALANCE\"}}");
        reopened.submit(new ActionRequest(Event.UPGRADE_PICKAXE, "3", "next-id"));
        expect("POST", "/pickaxe/upgrades", "{\"requestId\":\"next-id\",\"expectedLevel\":3}");
        check(requests.isEmpty() && replies.isEmpty(), "requests and fixtures consumed");
    }

    private void respond(HttpExchange exchange) throws IOException {
        try (exchange) {
            requests.add(exchange.getRequestMethod() + " " + exchange.getRequestURI().getRawPath() + " "
                    + exchange.getRequestHeaders().getFirst("Authorization") + " "
                    + new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            Reply reply = replies.remove();
            byte[] bytes = reply.body().getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(reply.status(), bytes.length);
            exchange.getResponseBody().write(bytes);
        }
    }

    private void reply(int status, String body) {
        replies.add(new Reply(status, body));
    }

    private void expect(String method, String path, String body) {
        String expected = method + " /api/v1/me" + path + " Bearer fixture " + body;
        String received = requests.poll();
        check(expected.equals(received), "expected " + expected + ", received " + received);
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private record Reply(int status, String body) {}
}
