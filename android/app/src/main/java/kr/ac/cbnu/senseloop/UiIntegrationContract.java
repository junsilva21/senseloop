package kr.ac.cbnu.senseloop;

import java.util.Collections;
import java.util.List;
import java.util.Locale;

/**
 * Cross-team UI interface. Core/Backend implementations own real network,
 * timers, BLE/GPS proofs, server commits and idempotency.
 */
public interface UiIntegrationContract {
    enum Event {
        LOAD_GAME, RESTORE_SESSIONS, LOAD_RECOMMENDED, LOAD_MANUAL, LOAD_MISSION_DETAIL,
        START_MISSION, REQUEST_GPS_AUTH, REFRESH_ORIGINAL_SESSION,
        SUBMIT_ORIGINAL_PROOF, CANCEL_ORIGINAL_SESSION,
        LOAD_COLLECTION, LOAD_INVENTORY, RELEASE_INSTANCE,
        LOAD_WALLET, SETTLE_PRODUCTION, LOAD_PICKAXE, UPGRADE_PICKAXE
    }

    /** Metadata identifiers are NOT proof, token, secret, or request body. */
    void dispatch(Event event, String identifier);

    /**
     * Optional richer request boundary. Adapters may override this to preserve requestId and
     * idempotency metadata. The default keeps compatibility with the simple UI shell callback.
     */
    default void dispatch(ActionRequest request) {
        dispatch(request.event, request.identifier);
    }

    final class ActionRequest {
        public final Event event;
        public final String identifier;
        public final String requestId;
        public final String listId;

        public ActionRequest(Event event, String identifier, String requestId) {
            this(event, identifier, requestId, null);
        }

        public ActionRequest(Event event, String identifier, String requestId, String listId) {
            this.event = event;
            this.identifier = identifier == null ? "" : identifier;
            this.requestId = requestId;
            this.listId = listId;
        }
    }

    enum Surface { MISSIONS, MISSION_DETAIL, SESSION, COLLECTION, INVENTORY, WALLET, PICKAXE }
    enum LoadState { IDLE, LOADING, CONTENT, EMPTY, ERROR }
    enum ProcessingPhase { NONE, RECEIVING }

    /** Fixed design resources. Backend speciesId/slotId must be mapped by an adapter. */
    enum ArtworkKey {
        ICE_NORMAL, ICE_EPIC, ICE_LEGEND,
        EARTH_NORMAL, EARTH_EPIC, EARTH_LEGEND,
        FIRE_NORMAL, FIRE_EPIC, FIRE_LEGEND,
        GHOST_NORMAL, GHOST_EPIC, GHOST_LEGEND,
        GHOST_UNKNOWN;

        public static ArtworkKey forSpecies(String speciesId, String grade, String element) {
            if (speciesId == null || grade == null || element == null) return null;
            String gradeKey = grade.toUpperCase(Locale.ROOT);
            String elementKey = element.toUpperCase(Locale.ROOT);
            if (!speciesId.equals((gradeKey + "-" + elementKey).toLowerCase(Locale.ROOT))) return null;
            try {
                return valueOf(elementKey + "_" + gradeKey);
            } catch (IllegalArgumentException unknownArtwork) {
                return null;
            }
        }
    }

    /** Storage boundary is three-way. UNKNOWN must never enable cancel. */
    enum StorageBoundary { UNKNOWN, CONFIRMED_NOT_STORED, CONFIRMED_STORED }

    /** Validated Core/Backend session response, never a user-entered choice. */
    final class SessionPresentation {
        public final String sessionId;
        public final UiSessionPolicy.Stage uiStage;
        public final StorageBoundary storageBoundary;
        public final boolean persistedTimelyProof;
        public final String reasonCode;
        public final ProcessingPhase processingPhase;
        public final String gpsDeadlineAt, activeDeadlineAt, submissionDeadlineAt;
        public final String receivedAt, storedAt;
        /**
         * True only while this device's Core is collecting field input (BLE/GPS) for this session.
         * False for restore lookups, sessions without a field engine, or after the field activity ended.
         * When false, GPS_PENDING/ACTIVE must open a status lookup screen, never the GPS or mining screen.
         */
        public final boolean liveFieldSession;

        public SessionPresentation(String sessionId, UiSessionPolicy.Stage uiStage,
                                   StorageBoundary storageBoundary, boolean persistedTimelyProof,
                                   String reasonCode) {
            this(sessionId, uiStage, storageBoundary, persistedTimelyProof, reasonCode,
                    ProcessingPhase.NONE, null, null, null, null, null);
        }

        public SessionPresentation(String sessionId, UiSessionPolicy.Stage uiStage,
                                   StorageBoundary storageBoundary, boolean persistedTimelyProof,
                                   String reasonCode, ProcessingPhase processingPhase,
                                   String gpsDeadlineAt, String activeDeadlineAt,
                                   String submissionDeadlineAt, String receivedAt, String storedAt) {
            this(sessionId, uiStage, storageBoundary, persistedTimelyProof, reasonCode, processingPhase,
                    gpsDeadlineAt, activeDeadlineAt, submissionDeadlineAt, receivedAt, storedAt, true);
        }

        public SessionPresentation(String sessionId, UiSessionPolicy.Stage uiStage,
                                   StorageBoundary storageBoundary, boolean persistedTimelyProof,
                                   String reasonCode, ProcessingPhase processingPhase,
                                   String gpsDeadlineAt, String activeDeadlineAt,
                                   String submissionDeadlineAt, String receivedAt, String storedAt,
                                   boolean liveFieldSession) {
            this.liveFieldSession = liveFieldSession;
            this.sessionId = sessionId;
            this.uiStage = uiStage;
            this.storageBoundary = storageBoundary;
            this.persistedTimelyProof = persistedTimelyProof;
            this.reasonCode = reasonCode;
            this.processingPhase = processingPhase == null ? ProcessingPhase.NONE : processingPhase;
            this.gpsDeadlineAt = gpsDeadlineAt;
            this.activeDeadlineAt = activeDeadlineAt;
            this.submissionDeadlineAt = submissionDeadlineAt;
            this.receivedAt = receivedAt;
            this.storedAt = storedAt;
        }
    }

    /** Use values received from the committed Backend reward, not predicted prizes. */
    /** Player mission discovery, already sorted by Backend contract. */
    final class MissionItem {
        public final String sensorId, locationName, participationMode, unavailableReason;
        public final Integer recommendationScore; // null for manual/undetermined
        public final boolean eligible;
        public final long cooldownRemainingMs;
        public final String listId;
        public MissionItem(String sensorId, String locationName, String participationMode,
                           String unavailableReason, Integer recommendationScore,
                           boolean eligible, long cooldownRemainingMs) {
            this(sensorId, locationName, participationMode, unavailableReason, recommendationScore,
                    eligible, cooldownRemainingMs, null);
        }
        public MissionItem(String sensorId, String locationName, String participationMode,
                           String unavailableReason, Integer recommendationScore,
                           boolean eligible, long cooldownRemainingMs, String listId) {
            this.sensorId = sensorId; this.locationName = locationName;
            this.participationMode = participationMode; this.unavailableReason = unavailableReason;
            this.recommendationScore = recommendationScore; this.eligible = eligible;
            this.cooldownRemainingMs = cooldownRemainingMs;
            this.listId = listId;
        }
    }

    final class MissionDetail {
        public final String sensorId, locationName, distanceText, participationMode;
        public final boolean eligible, permissionReady, bluetoothReady, locationReady;
        public final String unavailableReason;

        public MissionDetail(String sensorId, String locationName, String distanceText,
                             String participationMode, boolean eligible, boolean permissionReady,
                             boolean bluetoothReady, boolean locationReady, String unavailableReason) {
            this.sensorId = sensorId;
            this.locationName = locationName;
            this.distanceText = distanceText;
            this.participationMode = participationMode;
            this.eligible = eligible;
            this.permissionReady = permissionReady;
            this.bluetoothReady = bluetoothReady;
            this.locationReady = locationReady;
            this.unavailableReason = unavailableReason;
        }
    }

    /** Core-computed values only; UI must not derive HP, deadlines, or evidence validity. */
    final class MiningPresentation {
        public final int hp, maxHp, pickaxeLevel;
        public final boolean validGps, targetObserved, packetParsed, measurementValid;
        public final String activeRemainingText, gpsBleDescription, researchSummary;

        public MiningPresentation(int hp, int maxHp, int pickaxeLevel, boolean validGps,
                                  boolean targetObserved, boolean packetParsed,
                                  boolean measurementValid, String activeRemainingText,
                                  String gpsBleDescription, String researchSummary) {
            this.hp = hp;
            this.maxHp = maxHp;
            this.pickaxeLevel = pickaxeLevel;
            this.validGps = validGps;
            this.targetObserved = targetObserved;
            this.packetParsed = packetParsed;
            this.measurementValid = measurementValid;
            this.activeRemainingText = activeRemainingText;
            this.gpsBleDescription = gpsBleDescription;
            this.researchSummary = researchSummary;
        }
    }

    /** GET /api/v1/me/game mapped to player-visible data only. */
    final class GameSummary {
        public final long balanceUnits;
        public final int ownedCount, reservedCount;
        public final String activeSessionId;
        public GameSummary(long balanceUnits, int ownedCount, int reservedCount,
                           String activeSessionId) {
            this.balanceUnits = balanceUnits; this.ownedCount = ownedCount;
            this.reservedCount = reservedCount; this.activeSessionId = activeSessionId;
        }
    }

    /** Final GET wallet response, NOT an optimistic client-side settlement. */
    final class WalletSummary {
        public final long balanceUnits, estimatedPendingUnits;
        public final String lastSettledAt;
        public WalletSummary(long balanceUnits, long estimatedPendingUnits, String lastSettledAt) {
            this.balanceUnits=balanceUnits; this.estimatedPendingUnits=estimatedPendingUnits;
            this.lastSettledAt=lastSettledAt;
        }
    }

    /** Pickaxe values are Backend-authoritative for the displayed CURRENT level. */
    final class PickaxeSummary {
        public final int level, miningDamageUnitsPerMs;
        public final Long nextUpgradeCostUnits; // null means MAX_LEVEL
        public PickaxeSummary(int level, int miningDamageUnitsPerMs, Long nextUpgradeCostUnits) {
            this.level = level;
            this.miningDamageUnitsPerMs = miningDamageUnitsPerMs;
            this.nextUpgradeCostUnits = nextUpgradeCostUnits;
        }
    }

    final class CollectionSlot {
        public final String slotId, speciesId, displayName, grade, element;
        public final ArtworkKey artworkKey;
        public final boolean discovered;
        public final int ownedCount;
        public final long productionRateUnitsPerMs;

        public CollectionSlot(String slotId, String speciesId, String displayName,
                              String grade, String element, ArtworkKey artworkKey,
                              boolean discovered, int ownedCount,
                              long productionRateUnitsPerMs) {
            this.slotId = slotId;
            this.speciesId = speciesId;
            this.displayName = displayName;
            this.grade = grade;
            this.element = element;
            this.artworkKey = artworkKey;
            this.discovered = discovered;
            this.ownedCount = ownedCount;
            this.productionRateUnitsPerMs = productionRateUnitsPerMs;
        }
    }

    final class MonsterInstance {
        public final String instanceId, speciesId, displayName, grade, element;
        public final ArtworkKey artworkKey;
        public final long productionRateUnitsPerMs;
        public final boolean reserved;

        public MonsterInstance(String instanceId, String speciesId, String displayName,
                               String grade, String element, ArtworkKey artworkKey,
                               long productionRateUnitsPerMs, boolean reserved) {
            this.instanceId = instanceId;
            this.speciesId = speciesId;
            this.displayName = displayName;
            this.grade = grade;
            this.element = element;
            this.artworkKey = artworkKey;
            this.productionRateUnitsPerMs = productionRateUnitsPerMs;
            this.reserved = reserved;
        }
    }

    final class CollectionSnapshot {
        public final List<CollectionSlot> slots;
        public CollectionSnapshot(List<CollectionSlot> slots) {
            this.slots = slots == null ? Collections.emptyList() : slots;
        }
    }

    final class InventorySnapshot {
        public final List<MonsterInstance> instances;
        public final int reservedCount, capacity;
        public InventorySnapshot(List<MonsterInstance> instances, int reservedCount, int capacity) {
            this.instances = instances == null ? Collections.emptyList() : instances;
            this.reservedCount = reservedCount;
            this.capacity = capacity;
        }
    }

    final class MutationResult {
        public final Event event;
        public final boolean success;
        public final String errorCode, message;
        public MutationResult(Event event, boolean success, String errorCode, String message) {
            this.event = event;
            this.success = success;
            this.errorCode = errorCode;
            this.message = message;
        }
    }

    final class RewardSummary {
        public final String sessionId;
        public final String speciesId;
        public final String displayName;
        public final String grade;
        public final String element;
        public final boolean newDiscovery;
        public final long fieldGapBonusUnits;
        public final long collectionBonusUnits;
        /** Meaningful only when balanceConfirmed is true. */
        public final long committedBalanceUnits;
        /** False when the balance lookup failed or timed out. A real server 0 is (0, true). */
        public final boolean balanceConfirmed;
        public final String completedAt;
        public final String cooldownUntil;

        public RewardSummary(String sessionId, String speciesId, String displayName,
                             String grade, String element, boolean newDiscovery,
                             long fieldGapBonusUnits, long collectionBonusUnits,
                             long committedBalanceUnits, String completedAt, String cooldownUntil) {
            this(sessionId, speciesId, displayName, grade, element, newDiscovery, fieldGapBonusUnits,
                    collectionBonusUnits, committedBalanceUnits, true, completedAt, cooldownUntil);
        }

        public RewardSummary(String sessionId, String speciesId, String displayName,
                             String grade, String element, boolean newDiscovery,
                             long fieldGapBonusUnits, long collectionBonusUnits,
                             long committedBalanceUnits, boolean balanceConfirmed,
                             String completedAt, String cooldownUntil) {
            this.balanceConfirmed = balanceConfirmed;
            this.sessionId = sessionId;
            this.speciesId = speciesId; this.displayName = displayName; this.grade = grade;
            this.element = element; this.newDiscovery = newDiscovery;
            this.fieldGapBonusUnits = fieldGapBonusUnits;
            this.collectionBonusUnits = collectionBonusUnits;
            this.committedBalanceUnits = committedBalanceUnits;
            this.completedAt = completedAt; this.cooldownUntil = cooldownUntil;
        }
    }
}
