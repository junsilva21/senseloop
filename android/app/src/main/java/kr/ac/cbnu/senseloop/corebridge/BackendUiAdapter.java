package kr.ac.cbnu.senseloop.corebridge;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.GameEconomyDto;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.MissionDto;
import com.senseloop.core.integration.http.HttpCoreServerApi;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.EnumSet;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Supplier;

import kr.ac.cbnu.senseloop.MainActivity;
import kr.ac.cbnu.senseloop.UiIntegrationContract;

/** Connects exploration, collection and shop screens to the shared backend client. */
final class BackendUiAdapter implements UiIntegrationContract {
    private final MainActivity activity;
    private static final List<ArtworkKey> SILHOUETTES = Arrays.asList(
            ArtworkKey.ICE_NORMAL, ArtworkKey.ICE_EPIC, ArtworkKey.ICE_LEGEND,
            ArtworkKey.EARTH_NORMAL, ArtworkKey.EARTH_EPIC, ArtworkKey.EARTH_LEGEND,
            ArtworkKey.FIRE_NORMAL, ArtworkKey.FIRE_EPIC, ArtworkKey.FIRE_LEGEND);

    private final HttpCoreServerApi api;
    private final GameEconomyActions actions;
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final EnumSet<Event> loading = EnumSet.noneOf(Event.class);
    private boolean closed;

    BackendUiAdapter(MainActivity activity, HttpCoreServerApi api, GameEconomyActions actions) {
        this.activity = activity;
        this.api = api;
        this.actions = actions;
    }

    @Override public void dispatch(Event event, String identifier) {
        dispatch(new ActionRequest(event, identifier, null));
    }

    @Override public void dispatch(ActionRequest request) {
        if (closed) return;
        Event event = request.event;
        switch (event) {
            case LOAD_GAME:
                enqueue(event, this::loadGame);
                break;
            case LOAD_RECOMMENDED:
            case LOAD_MANUAL:
                enqueue(event, () -> loadMissions(event));
                break;
            case LOAD_COLLECTION:
                enqueue(event, this::loadCollection);
                break;
            case LOAD_INVENTORY:
                enqueue(event, this::loadInventory);
                break;
            case LOAD_WALLET:
                enqueue(event, this::loadWallet);
                break;
            case LOAD_PICKAXE:
                enqueue(event, this::loadPickaxe);
                break;
            case RELEASE_INSTANCE:
            case SETTLE_PRODUCTION:
            case UPGRADE_PICKAXE:
                enqueue(event, () -> mutate(request));
                break;
            default:
                break;
        }
    }

    private void enqueue(Event event, Supplier<Runnable> operation) {
        if (!loading.add(event)) return;
        network.execute(() -> {
            Runnable result = operation.get();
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

    private Runnable loadCollection() {
        ApiResult<List<GameEconomyDto.CollectionSlot>> response = api.getCollection();
        if (!response.isSuccess()) return loadFailure(Surface.COLLECTION);
        List<CollectionSlot> slots = new ArrayList<>(response.getBody().size());
        for (GameEconomyDto.CollectionSlot slot : response.getBody()) {
            ArtworkKey artwork = slot.discovered
                    ? ArtworkKey.forSpecies(slot.speciesId, slot.grade, slot.element)
                    : silhouette(slot.slotId, slot.visibility);
            slots.add(new CollectionSlot(slot.slotId, slot.speciesId, slot.displayName,
                    slot.grade, slot.element, artwork, slot.discovered, slot.ownedCount,
                    slot.productionRateUnitsPerMs == null ? 0 : slot.productionRateUnitsPerMs));
        }
        return () -> activity.applyCollectionSnapshot(new CollectionSnapshot(slots));
    }

    private static ArtworkKey silhouette(String slotId, String visibility) {
        if ("HIDDEN".equals(visibility)) return ArtworkKey.GHOST_UNKNOWN;
        if (!"SILHOUETTE".equals(visibility)) return null;
        for (int i = 0; i < SILHOUETTES.size(); i++) {
            if (("slot-0" + (i + 1)).equals(slotId)) return SILHOUETTES.get(i);
        }
        return null;
    }

    private Runnable loadInventory() {
        ApiResult<GameEconomyDto.Inventory> response = api.getInventory();
        if (!response.isSuccess()) return loadFailure(Surface.INVENTORY);
        GameEconomyDto.Inventory inventory = response.getBody();
        List<MonsterInstance> monsters = new ArrayList<>(inventory.items.size());
        for (GameEconomyDto.Monster monster : inventory.items) {
            // reservedCount is a slot for an active mission, separate from acquired instances.
            monsters.add(new MonsterInstance(monster.instanceId, monster.speciesId,
                    monster.displayName, monster.grade, monster.element,
                    ArtworkKey.forSpecies(monster.speciesId, monster.grade, monster.element),
                    monster.productionRateUnitsPerMs, false));
        }
        return () -> activity.applyInventorySnapshot(
                new InventorySnapshot(monsters, inventory.reservedCount, inventory.capacity));
    }

    private Runnable loadWallet() {
        ApiResult<GameEconomyDto.Wallet> response = api.getWallet();
        if (!response.isSuccess()) return loadFailure(Surface.WALLET);
        GameEconomyDto.Wallet wallet = response.getBody();
        return () -> activity.applyWalletSummary(
                new WalletSummary(wallet.balanceUnits, wallet.estimatedPendingUnits, wallet.lastSettledAt));
    }

    private Runnable loadPickaxe() {
        ApiResult<GameEconomyDto.Pickaxe> response = api.getPickaxe();
        if (!response.isSuccess()) return loadFailure(Surface.PICKAXE);
        GameEconomyDto.Pickaxe pickaxe = response.getBody();
        return () -> activity.applyPickaxeSummary(
                new PickaxeSummary(pickaxe.level, pickaxe.miningDamageUnitsPerMs, pickaxe.nextUpgradeCostUnits));
    }

    private Runnable mutate(ActionRequest request) {
        ApiResult<Boolean> response = actions.submit(request);
        String error = response.isOutcomeUnknown() ? "OUTCOME_UNKNOWN" : response.getErrorCode();
        return () -> activity.applyMutationResult(new MutationResult(request.event, response.isSuccess(),
                error, null));
    }

    private Runnable loadFailure(Surface surface) {
        return () -> activity.applySurfaceState(surface, LoadState.ERROR, "잠시 후 다시 시도해 주세요.");
    }

    void close() {
        closed = true;
        network.shutdownNow();
    }
}
