package kr.ac.cbnu.senseloop.corebridge;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.MissionDto;
import com.senseloop.core.integration.http.HttpCoreServerApi;

import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;

/** Connects the game's initial state and mission screens to the shared backend client. */
final class BackendUiAdapter implements UiIntegrationContract {
    private final MainActivity activity;
    private final HttpCoreServerApi api;
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final EnumSet<Event> loading = EnumSet.noneOf(Event.class);
    private boolean closed;

    BackendUiAdapter(MainActivity activity, HttpCoreServerApi api) {
        this.activity = activity;
        this.api = api;
    }

    @Override public void dispatch(Event event, String identifier) {
        if (closed) return;
        switch (event) {
            case LOAD_GAME:
            case LOAD_RECOMMENDED:
            case LOAD_MANUAL:
                load(event);
                break;
            case LOAD_COLLECTION:
                showUnavailable(Surface.COLLECTION, "도감");
                break;
            case LOAD_INVENTORY:
                showUnavailable(Surface.INVENTORY, "보관함");
                break;
            case LOAD_WALLET:
            case LOAD_PICKAXE:
                showUnavailable(Surface.WALLET, "상점");
                break;
            default:
                break;
        }
    }

    private void load(Event event) {
        if (!loading.add(event)) return;
        network.execute(() -> {
            Runnable result = event == Event.LOAD_GAME ? loadGame() : loadMissions(event);
            activity.runOnUiThread(() -> {
                loading.remove(event);
                if (!closed && !activity.isDestroyed()) result.run();
            });
        });
    }

    private Runnable loadGame() {
        ApiResult<GameStateDto> response = api.getGame();
        GameStateDto game = response.getBody();
        if (!response.isSuccess() || game == null || game.balanceUnits == null
                || game.ownedCount == null || game.reservedCount == null) {
            return () -> activity.applyExplorationLoadFailure(Event.LOAD_GAME);
        }
        GameSummary summary = new GameSummary(game.balanceUnits, game.ownedCount,
                game.reservedCount, game.activeSessionId);
        return () -> activity.applyGameSummary(summary);
    }

    private Runnable loadMissions(Event event) {
        boolean manual = event == Event.LOAD_MANUAL;
        ApiResult<List<MissionDto>> response = api.getMissions(manual);
        if (!response.isSuccess()) return () -> activity.applyExplorationLoadFailure(event);
        List<MissionItem> missions = new ArrayList<>(response.getBody().size());
        for (MissionDto mission : response.getBody()) {
            missions.add(new MissionItem(mission.sensorId, mission.locationName, mission.participationMode,
                    mission.unavailableReason, mission.recommendationScore, mission.eligible,
                    mission.cooldownRemainingMs, mission.listId));
        }
        return () -> activity.applyMissionList(manual, missions);
    }

    private void showUnavailable(Surface surface, String name) {
        activity.applySurfaceState(surface, LoadState.EMPTY, name + " 서버 연동을 준비 중이에요.");
    }

    void close() {
        closed = true;
        network.shutdownNow();
    }
}
