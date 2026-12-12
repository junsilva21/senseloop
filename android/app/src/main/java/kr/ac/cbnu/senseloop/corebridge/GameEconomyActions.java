package kr.ac.cbnu.senseloop.corebridge;

import com.senseloop.core.integration.KeyValueStore;
import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.http.HttpCoreServerApi;

import java.util.UUID;

import kr.ac.cbnu.senseloop.UiIntegrationContract.ActionRequest;
import kr.ac.cbnu.senseloop.UiIntegrationContract.Event;

/** Persists economy writes before making a request, so an interrupted action can be replayed. */
final class GameEconomyActions {
    private final HttpCoreServerApi api;
    private final KeyValueStore store;
    private final String scope;

    GameEconomyActions(HttpCoreServerApi api, KeyValueStore store, String serverUrl) {
        this.api = api;
        this.store = store;
        this.scope = serverUrl.trim().replaceAll("/+$", "");
    }

    ApiResult<Boolean> submit(ActionRequest request) {
        // A replacement Activity may be created while its predecessor still has a write in flight.
        synchronized (GameEconomyActions.class) {
            try {
                return submitPersisted(request);
            } catch (IllegalStateException storageFailure) {
                return ApiResult.transportFailure();
            }
        }
    }

    private ApiResult<Boolean> submitPersisted(ActionRequest request) {
        Event event = request.event;
        boolean release = event == Event.RELEASE_INSTANCE;
        if (release && request.identifier.isEmpty()) {
            return ApiResult.httpError(400, "MONSTER_NOT_FOUND", null);
        }
        String key = scope + "|" + event.name() + (release ? "|" + request.identifier : "");
        String saved = store.get(key);
        String requestId = saved == null ? request.requestId : saved.substring(0, saved.indexOf('|'));
        String level = saved == null ? request.identifier : saved.substring(saved.indexOf('|') + 1);
        if (event == Event.UPGRADE_PICKAXE && !"2".equals(level) && !"3".equals(level)) {
            return ApiResult.httpError(409, "LEVEL_CONFLICT", null);
        }
        if (saved == null) {
            if (requestId == null) requestId = UUID.randomUUID().toString();
            store.put(key, requestId + "|" + (event == Event.UPGRADE_PICKAXE ? level : ""));
        }
        ApiResult<Boolean> result;
        switch (event) {
            case RELEASE_INSTANCE: result = api.releaseMonster(request.identifier, requestId); break;
            case SETTLE_PRODUCTION: result = api.settleProduction(requestId); break;
            case UPGRADE_PICKAXE: result = api.upgradePickaxe(requestId, Integer.parseInt(level)); break;
            default: throw new IllegalArgumentException(event.name());
        }
        if (!result.isOutcomeUnknown()) store.remove(key);
        return result;
    }
}
