package kr.ac.cbnu.senseloop;

import android.animation.AnimatorSet;
import android.animation.ValueAnimator;
import android.animation.ObjectAnimator;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.net.Uri;
import android.provider.Settings;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.GridLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import java.text.NumberFormat;
import java.util.List;
import java.util.Locale;
import java.util.UUID;

import kr.ac.cbnu.senseloop.corebridge.CoreIntegration;
import kr.ac.cbnu.senseloop.corebridge.CorePermissions;
import kr.ac.cbnu.senseloop.corebridge.CoreUiAdapter;

/**
 * 4번 담당 Android Game UI/UX implementation preview.
 *
 * This Activity has NO authority to verify GPS, parse BLE, create/finish sessions,
 * decide a reward, or credit wallet balances. All scenario controls explicitly
 * simulate messages from Android Core or Backend. They NEVER call real endpoints.
 * Integration owner can send authoritative state through applySessionPresentation().
 */
public class MainActivity extends Activity {
    private enum Screen { MISSIONS, DETAIL, GPS, MINING, VERIFY, REWARD, ENDED, COLLECTION, SHOP, DEVELOPER }

    private static final int PREVIEW_MAX_HP = 75;
    private static final UiSessionPolicy.Stage[] PREVIEW_STAGES = {
            UiSessionPolicy.Stage.GPS_PENDING,
            UiSessionPolicy.Stage.ACTIVE,
            UiSessionPolicy.Stage.HP_ZERO_VERIFYING,
            UiSessionPolicy.Stage.EVIDENCE_SUBMITTING,
            UiSessionPolicy.Stage.SUBMISSION_GRACE,
            UiSessionPolicy.Stage.RECEIVING,
            UiSessionPolicy.Stage.COMPLETION_PENDING,
            UiSessionPolicy.Stage.OBSERVATION_RECONCILIATION_PENDING,
            UiSessionPolicy.Stage.REWARD_PENDING,
            UiSessionPolicy.Stage.SUBMISSION_UNCONFIRMED,
            UiSessionPolicy.Stage.FAILED,
            UiSessionPolicy.Stage.CANCELLED,
            UiSessionPolicy.Stage.EXPIRED
    };

    private FrameLayout host;
    private LinearLayout bottomBar;
    private LinearLayout stateOverlay;
    private Screen screen = Screen.MISSIONS;
    private UiSessionPolicy.Stage stage = UiSessionPolicy.Stage.GPS_PENDING;
    private String selectedSensor;
    private String selectedPlace;
    private Screen developerReturn = Screen.MISSIONS;
    private boolean developerSawSession;
    private String activeSessionId = null;
    private UiIntegrationContract.RewardSummary committedReward = null;
    private UiIntegrationContract.CollectionSnapshot liveCollection;
    private UiIntegrationContract.InventorySnapshot liveInventory;
    private boolean manualTab = false;
    private boolean inventoryTab = false;
    private boolean gpsQualityOk = true;
    private boolean hasCoreMiningState = false;
    private boolean hasTimelyPersistedProof = true; // mock scenario state, not real evidence
    private boolean knownNotStored = true; // false for unconfirmed/reconciled/processed states
    private boolean liveFieldSession = true; // false: restore lookup / no Core field engine for this session
    private int miningHp = PREVIEW_MAX_HP;
    private int miningMaxHp = PREVIEW_MAX_HP;
    private int miningPickaxeLevel = 1;
    private String visitRemaining;
    private String activeRemaining;
    private UiIntegrationContract.RewardSummary previewReward;
    private boolean startAfterPermission;
    private boolean settlementPending = false;
    private boolean upgradePending = false;
    private boolean releasePending;
    private String lastReasonCode = null;
    private String pendingStartRequestId = null;
    private String rewardAnimatedSessionId = null;
    private boolean sawTaming;
    private String tamingSessionId;
    private boolean presentationVisible;
    private AnimatorSet tamingAnimation;
    private AnimatorSet escapeAnimation;
    private AnimatorSet impactAnimation;
    private UiIntegrationContract.Surface overlaySurface = null;
    private UiIntegrationContract integrations;
    private CoreUiAdapter coreAdapter;
    private UiIntegrationContract.GameSummary liveGame;
    private UiIntegrationContract.WalletSummary liveWallet;
    private UiIntegrationContract.PickaxeSummary livePickaxe;
    private UiIntegrationContract.MissionItem liveSelectedMission;
    private List<UiIntegrationContract.MissionItem> liveRecommended;
    private List<UiIntegrationContract.MissionItem> liveManual;
    private AlertDialog cooldownDialog;
    private boolean gameLoadFailed;
    private boolean recommendedLoadFailed;
    private boolean manualLoadFailed;

    /** Interface installation is opt-in; UI preview works without credentials or API keys. */
    public void setIntegration(UiIntegrationContract integrations) {
        if (this.integrations == integrations) return;
        this.integrations = integrations;
        visibility(R.id.demoBanner, integrations == null);
        if (integrations != null) {
            previewReward = null;
            liveSelectedMission = null;
            selectedSensor = null;
            selectedPlace = null;
            activeSessionId = null;
            committedReward = null;
            resetMiningDisplay();
            pendingStartRequestId = null;
            show(Screen.MISSIONS);
            dispatch(UiIntegrationContract.Event.RESTORE_SESSIONS, "");
        }
    }

    /** Must be called only from validated Core/Backend responses on the UI thread. */
    public void applySessionPresentation(UiIntegrationContract.SessionPresentation viewState) {
        if (viewState == null || viewState.uiStage == null) return;
        runOnUiThread(() -> {
            stage = viewState.uiStage;
            if (stage == UiSessionPolicy.Stage.GPS_PENDING || viewState.liveFieldSession
                    || UiSessionPolicy.isTerminal(stage)) pendingStartRequestId = null;
            if (activeSessionId == null || !activeSessionId.equals(viewState.sessionId)) {
                committedReward = null; // Never reuse last session's reward in a new session.
                resetMiningDisplay();
                sawTaming = sawTaming && viewState.sessionId != null
                        && viewState.sessionId.equals(tamingSessionId);
            }
            activeSessionId = viewState.sessionId;
            lastReasonCode = viewState.reasonCode;
            knownNotStored = viewState.storageBoundary ==
                    UiIntegrationContract.StorageBoundary.CONFIRMED_NOT_STORED;
            hasTimelyPersistedProof = viewState.persistedTimelyProof;
            liveFieldSession = viewState.liveFieldSession;
            if (screen == Screen.DEVELOPER) {
                developerSawSession = true;
                bindDeveloper();
            } else {
                showSessionScreen();
            }
        });
    }

    private void showSessionScreen() {
        Screen next;
        if (canRevealCommittedReward()) {
            next = Screen.REWARD;
        } else if (UiSessionPolicy.isTerminal(stage)) {
            next = stage == UiSessionPolicy.Stage.COMPLETED ? Screen.VERIFY : Screen.ENDED;
        } else if (UiSessionPolicy.needsLookupScreen(stage, liveFieldSession)) {
            next = Screen.VERIFY;
        } else if (stage == UiSessionPolicy.Stage.GPS_PENDING) {
            next = Screen.GPS;
        } else if (stage == UiSessionPolicy.Stage.ACTIVE) {
            next = Screen.MINING;
        } else {
            next = Screen.VERIFY;
        }
        if (screen == next) {
            switch (next) {
                case GPS: bindGps(); return;
                case MINING: updateMining(); return;
                case VERIFY: updateVerify(); return;
                case REWARD: return;
                case ENDED: bindEnded(); return;
                default: break;
            }
        }
        show(next);
    }

    /** Data-only callbacks. Live UI never substitutes demo fixtures for missing API responses. */
    public void applyGameSummary(UiIntegrationContract.GameSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            liveGame = summary;
            bindGameHud();
            gameLoadFailed = false;
            if (screen == Screen.MISSIONS) bindMissions();
            if (screen == Screen.DETAIL) bindDetail();
        });
    }

    public void applyMissionList(boolean manual, List<UiIntegrationContract.MissionItem> missions) {
        if (missions == null) return;
        runOnUiThread(() -> {
            if (manual) {
                liveManual = missions;
                manualLoadFailed = false;
            } else {
                liveRecommended = missions;
                recommendedLoadFailed = false;
            }
            if (screen == Screen.MISSIONS) renderMissionList();
            if (screen == Screen.DETAIL && manualTab == manual && selectedSensor != null) {
                liveSelectedMission = null;
                for (UiIntegrationContract.MissionItem mission : missions) {
                    if (selectedSensor.equals(mission.sensorId)) {
                        liveSelectedMission = mission;
                        break;
                    }
                }
                bindDetail();
                if (cooldownDialog != null && liveSelectedMission != null
                        && liveSelectedMission.cooldownRemainingMs > 0) {
                    cooldownDialog.setMessage(missionAvailability(liveSelectedMission));
                }
            }
        });
    }

    public void applyExplorationLoadFailure(UiIntegrationContract.Event event) {
        runOnUiThread(() -> {
            switch (event) {
                case LOAD_GAME: gameLoadFailed = true; break;
                case LOAD_MANUAL: manualLoadFailed = true; break;
                case LOAD_RECOMMENDED: recommendedLoadFailed = true; break;
                default: return;
            }
            if (screen == Screen.MISSIONS) renderMissionList();
            if (screen == Screen.DETAIL) bindDetail();
        });
    }

    public void applyWalletSummary(UiIntegrationContract.WalletSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            liveWallet = summary;
            hideSurfaceState(UiIntegrationContract.Surface.WALLET);
            bindGameHud();
            settlementPending = false;
            if (screen == Screen.SHOP) bindShop();
        });
    }

    public void applyPickaxeSummary(UiIntegrationContract.PickaxeSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            livePickaxe = summary;
            hideSurfaceState(UiIntegrationContract.Surface.PICKAXE);
            if (screen == Screen.SHOP) bindShop();
        });
    }

    public void applyCollectionSnapshot(UiIntegrationContract.CollectionSnapshot snapshot) {
        if (snapshot == null) return;
        runOnUiThread(() -> {
            liveCollection = snapshot;
            bindGameHud();
            hideSurfaceState(UiIntegrationContract.Surface.COLLECTION);
            if (screen == Screen.COLLECTION && !inventoryTab) populateCollection();
        });
    }

    public void applyInventorySnapshot(UiIntegrationContract.InventorySnapshot snapshot) {
        if (snapshot == null) return;
        runOnUiThread(() -> {
            liveInventory = snapshot;
            bindGameHud();
            hideSurfaceState(UiIntegrationContract.Surface.INVENTORY);
            if (screen == Screen.COLLECTION && inventoryTab) populateCollection();
        });
    }

    /** Loading/empty/error is explicit and never replaced by stale demo content. */
    public void applySurfaceState(UiIntegrationContract.Surface surface,
                                  UiIntegrationContract.LoadState loadState, String message) {
        if (surface == null || loadState == null) return;
        runOnUiThread(() -> {
            if (!surfaceMatchesScreen(surface)) return;
            if (loadState == UiIntegrationContract.LoadState.CONTENT ||
                    loadState == UiIntegrationContract.LoadState.IDLE) {
                hideSurfaceState(surface);
            } else {
                showSurfaceState(surface, loadState, message);
            }
        });
    }

    /** Mutation callbacks only unlock UI; authoritative snapshots update assets and balances. */
    public void applyMutationResult(UiIntegrationContract.MutationResult result) {
        if (result == null) return;
        runOnUiThread(() -> {
            boolean confirmed = !"OUTCOME_UNKNOWN".equals(result.errorCode);
            switch (result.event) {
                case SETTLE_PRODUCTION:
                    settlementPending = false;
                    break;
                case UPGRADE_PICKAXE:
                    upgradePending = false;
                    if (confirmed) livePickaxe = null;
                    break;
                case RELEASE_INSTANCE:
                    releasePending = false;
                    if (confirmed) {
                        liveCollection = null;
                        liveInventory = null;
                        if (screen == Screen.COLLECTION) populateCollection();
                    }
                    break;
                default:
                    return;
            }
            if (confirmed && integrations != null) {
                // Both successful and rejected economy requests can affect the authoritative wallet.
                liveWallet = null;
                dispatch(UiIntegrationContract.Event.LOAD_WALLET, "");
                dispatch(UiIntegrationContract.Event.LOAD_GAME, "");
                if (result.event == UiIntegrationContract.Event.UPGRADE_PICKAXE) {
                    dispatch(UiIntegrationContract.Event.LOAD_PICKAXE, "");
                }
            }
            if (screen == Screen.SHOP) bindShop();
            msg(result.success ? "완료했어요." : mutationErrorMessage(result.errorCode));
        });
    }

    public void applyCoreMiningDisplay(UiIntegrationContract.MiningPresentation state) {
        applyCoreMiningDisplay(null, state);
    }

    public void applyCoreMiningDisplay(String sessionId, UiIntegrationContract.MiningPresentation state) {
        if (state == null) return;
        runOnUiThread(() -> {
            if (sessionId != null && !sessionId.equals(activeSessionId)) return;
            int previousCracks = UiSessionPolicy.eggCracks(miningHp, miningMaxHp);
            boolean hadMiningDisplay = hasCoreMiningState;
            if (state.maxHp > 0) miningMaxHp = state.maxHp;
            miningHp = Math.max(0, Math.min(miningMaxHp, state.hp));
            miningPickaxeLevel = state.pickaxeLevel;
            gpsQualityOk = state.validGps;
            hasCoreMiningState = true;
            if (stage == UiSessionPolicy.Stage.GPS_PENDING) {
                visitRemaining = remainingTime(state.activeRemainingText);
                if (screen == Screen.GPS) updateVisitTimer();
            } else if (stage == UiSessionPolicy.Stage.ACTIVE) {
                activeRemaining = remainingTime(state.activeRemainingText);
                if (screen != Screen.MINING) return;
                updateMining();
                if (hadMiningDisplay && previousCracks < UiSessionPolicy.eggCracks(miningHp, miningMaxHp)) {
                    animateEggImpact();
                }
            }
        });
    }

    private String remainingTime(String value) {
        if (value == null) return null;
        String time = value.substring(value.lastIndexOf(' ') + 1);
        return time.matches("[0-9]+:[0-5][0-9]") ? time : null;
    }

    private void resetMiningDisplay() {
        hasCoreMiningState = false;
        miningMaxHp = PREVIEW_MAX_HP;
        miningHp = miningMaxHp;
        miningPickaxeLevel = 1;
        gpsQualityOk = true;
        visitRemaining = null;
        activeRemaining = null;
    }

    public void showStartError(String backendErrorCode) {
        runOnUiThread(() -> {
            if (screen != Screen.DETAIL) return;
            pendingStartRequestId = null;
            bindDetail();
            String notice;
            switch (backendErrorCode == null ? "" : backendErrorCode) {
                case "PERMISSION_REQUIRED": notice = "위치와 근처 기기 권한을 허용해 주세요."; break;
                case "BLUETOOTH_OFF": notice = "블루투스를 켠 뒤 다시 시작해 주세요."; break;
                case "LOCATION_SERVICE_OFF": notice = "휴대폰의 위치 서비스를 켜 주세요."; break;
                case "SESSION_ALREADY_OCCUPIED": notice = "진행 중인 탐험을 먼저 확인해 주세요."; break;
                case "MONSTER_CAPACITY_REACHED": notice = "보관함이 가득 찼어요. 빈자리를 만들어 주세요."; break;
                case "CONFIG_VERSION_MISMATCH": notice = "앱을 업데이트한 뒤 다시 시도해 주세요."; break;
                case "MISSION_COOLDOWN":
                    notice = liveSelectedMission != null && liveSelectedMission.cooldownRemainingMs > 0
                            ? missionAvailability(liveSelectedMission)
                            : "이곳은 다음 탐험을 준비 중이에요. 목록에서 남은 대기 시간을 확인해 주세요.";
                    break;
                case "MISSION_UNAVAILABLE": notice = "지금은 이곳을 탐험할 수 없어요. 다른 장소를 골라 보세요."; break;
                default: notice = "탐험을 시작하지 못했어요. 잠시 후 다시 시도해 주세요.";
            }
            AlertDialog dialog = new AlertDialog.Builder(this).setTitle("탐험을 시작할 수 없어요")
                    .setMessage(notice).setPositiveButton("확인", null).create();
            if ("MISSION_COOLDOWN".equals(backendErrorCode)) {
                cooldownDialog = dialog;
                dialog.setOnDismissListener(ignored -> {
                    if (cooldownDialog == dialog) cooldownDialog = null;
                });
            }
            dialog.show();
            if ("MISSION_COOLDOWN".equals(backendErrorCode) || "MISSION_UNAVAILABLE".equals(backendErrorCode)) {
                liveSelectedMission = null;
                bindDetail();
                reloadExplorationLists();
            }
        });
    }

    /** Legacy presentation callback. Technical descriptions are excluded from player screens. */
    public void applyCoreMiningDisplay(int hp, boolean validGps,
                                       String gpsBleDescription, String evidenceDescription) {
        runOnUiThread(() -> applyCoreMiningDisplay(new UiIntegrationContract.MiningPresentation(
                hp, miningMaxHp, miningPickaxeLevel, validGps, false, false, false, null, null, null)));
    }

    /** Only a committed reward for the current server-confirmed session can open the live reveal. */
    public void applyCommittedReward(UiIntegrationContract.RewardSummary reward) {
        if (reward == null || reward.speciesId == null || reward.speciesId.trim().isEmpty()) return;
        runOnUiThread(() -> {
            if (integrations == null || activeSessionId == null || !activeSessionId.equals(reward.sessionId)) return;
            committedReward = reward;
            liveInventory = null;
            liveCollection = null;
            if (canRevealCommittedReward()) {
                if (screen == Screen.REWARD) bindReward();
                else if (screen != Screen.DEVELOPER) show(Screen.REWARD);
            }
        });
    }

    private boolean canRevealCommittedReward() {
        return committedReward != null &&
                UiSessionPolicy.canRevealReward(stage, activeSessionId, committedReward.sessionId);
    }

    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (savedInstanceState != null) {
            tamingSessionId = savedInstanceState.getString("presentationSession");
            sawTaming = savedInstanceState.getBoolean("sawTaming");
        }
        setContentView(R.layout.activity_main);
        host = findViewById(R.id.contentHost);
        bottomBar = findViewById(R.id.bottomBar);
        stateOverlay = findViewById(R.id.stateOverlay);
        applySystemBarPadding();
        click(R.id.navMissions, () -> show(Screen.MISSIONS));
        click(R.id.navCollection, () -> show(Screen.COLLECTION));
        click(R.id.navShop, () -> show(Screen.SHOP));
        click(R.id.btnStateRetry, this::retryVisibleSurface);
        visibility(R.id.btnDeveloper, debugBuild());
        click(R.id.btnDeveloper, () -> {
            if (screen == Screen.DEVELOPER) {
                returnFromDeveloper();
            } else {
                developerReturn = screen;
                developerSawSession = false;
                show(Screen.DEVELOPER);
            }
        });
        // Never auto-resume mining when the Activity or process restarts.
        // Core/Backend must check server occupancy and persisted original session before any resume.
        if (BuildConfig.SENSELOOP_LIVE_BACKEND) {
            coreAdapter = CoreIntegration.install(this);
        } else {
            show(Screen.MISSIONS);
        }
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        out.putString("presentationSession", tamingSessionId);
        out.putBoolean("sawTaming", sawTaming);
        super.onSaveInstanceState(out);
    }

    @Override protected void onStop() {
        presentationVisible = false;
        stopPresentationAnimations();
        super.onStop();
    }

    @Override protected void onStart() {
        super.onStart();
        presentationVisible = true;
        if (screen == Screen.VERIFY) updateVerify();
    }

    @Override protected void onDestroy() {
        stopPresentationAnimations();
        CoreIntegration.uninstall(coreAdapter);
        super.onDestroy();
    }

    private void applySystemBarPadding() {
        // Android 15 / targetSdk 35 enforces edge-to-edge. Honor the real OS insets.
        if (Build.VERSION.SDK_INT >= 35) {
            View root = findViewById(android.R.id.content);
            root.setOnApplyWindowInsetsListener((v, insets) -> {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return insets;
            });
        }
    }

    private void dispatch(UiIntegrationContract.Event event, String id) {
        if (integrations == null) {
            msg("미리보기에서는 이 기능을 사용할 수 없어요.");
            return;
        }
        integrations.dispatch(event, id);
    }

    private void show(Screen next) {
        stopPresentationAnimations();
        screen = next;
        hideSurfaceState(null);
        final int layout;
        switch (next) {
            case DETAIL: layout = R.layout.screen_detail; break;
            case GPS: layout = R.layout.screen_gps; break;
            case MINING: layout = R.layout.screen_mining; break;
            case VERIFY: layout = R.layout.screen_verify; break;
            case REWARD: layout = R.layout.screen_reward; break;
            case ENDED: layout = R.layout.screen_ended; break;
            case COLLECTION: layout = R.layout.screen_collection; break;
            case SHOP: layout = R.layout.screen_shop; break;
            case DEVELOPER: layout = R.layout.screen_developer; break;
            default: layout = R.layout.screen_missions;
        }
        host.removeAllViews();
        View content = getLayoutInflater().inflate(layout, host, false);
        host.addView(content);
        // User must remain in foreground during GPS/ACTIVE/HP_ZERO_VERIFYING.
        boolean missionForeground = next == Screen.GPS || next == Screen.MINING ||
                (next == Screen.VERIFY && stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING);
        bottomBar.setVisibility(missionForeground || next == Screen.DEVELOPER ? View.GONE : View.VISIBLE);
        updateBottomNavigation(next);
        bindGameHud();
        switch (next) {
            case MISSIONS:
                reloadExplorationLists();
                bindMissions();
                break;
            case DETAIL: bindDetail(); break;
            case GPS: bindGps(); break;
            case MINING: bindMining(); break;
            case VERIFY: bindVerify(); break;
            case REWARD: bindReward(); break;
            case ENDED: bindEnded(); break;
            case COLLECTION: bindCollection(); break;
            case SHOP:
                bindShop();
                if (integrations != null) loadShop();
                break;
            case DEVELOPER: bindDeveloper(); break;
        }
    }

    /** Presentation of already received server data; does not fetch or award anything. */
    private void bindGameHud() {
        TextView coins = findViewById(R.id.txtHudCoins);
        if (coins == null) return;
        coins.setText(liveWallet != null ? formatCoins(liveWallet.balanceUnits) + " 코인"
                : liveGame != null ? formatCoins(liveGame.balanceUnits) + " 코인"
                : integrations == null ? "미리보기 · 코인 —" : "코인 확인 중…");
        android.widget.ProgressBar collection = findViewById(R.id.progressHudCollection);
        if (liveCollection != null && !liveCollection.slots.isEmpty()) {
            int discovered = 0;
            for (UiIntegrationContract.CollectionSlot slot : liveCollection.slots) {
                if (slot.discovered) discovered++;
            }
            setText(R.id.txtHudCollection, "도감  " + discovered + " / " + liveCollection.slots.size());
            collection.setMax(liveCollection.slots.size());
            collection.setProgress(discovered);
            collection.setVisibility(View.VISIBLE);
        } else {
            setText(R.id.txtHudCollection, "도감  —");
            collection.setVisibility(View.INVISIBLE);
        }
        android.widget.ProgressBar inventory = findViewById(R.id.progressHudInventory);
        int owned = liveInventory != null ? liveInventory.instances.size() : liveGame != null ? liveGame.ownedCount : -1;
        int capacity = liveInventory != null ? liveInventory.capacity : 20;
        setText(R.id.txtHudInventory, owned >= 0 ? "보관함  " + owned + " / " + capacity : "보관함  —");
        inventory.setVisibility(owned >= 0 && capacity > 0 ? View.VISIBLE : View.INVISIBLE);
        inventory.setMax(Math.max(1, capacity));
        inventory.setProgress(Math.max(0, owned));
    }

    private void bindMissions() {
        visibility(R.id.txtWalletSummary, false);
        if (liveGame != null) {
            setText(R.id.txtWalletSummary, formatCoins(liveGame.balanceUnits)
                    + " 코인 · 몬스터 " + liveGame.ownedCount + "마리");
        }
        visibility(R.id.btnSessionRecovery, integrations != null && sessionToCheck() != null);
        click(R.id.btnSessionRecovery, this::refreshExploration);
        click(R.id.btnRecommended, () -> selectMissionTab(false));
        click(R.id.btnManual, () -> selectMissionTab(true));
        renderMissionList();
    }

    /** Refresh only on navigation, never from data-binding callbacks. */
    private void reloadExplorationLists() {
        if (integrations == null) return;
        liveRecommended = null;
        liveManual = null;
        liveSelectedMission = null;
        dispatch(UiIntegrationContract.Event.LOAD_GAME, "");
        dispatch(UiIntegrationContract.Event.LOAD_RECOMMENDED, "");
        dispatch(UiIntegrationContract.Event.LOAD_MANUAL, "");
    }

    private void selectMissionTab(boolean manual) {
        manualTab = manual;
        if (integrations != null) {
            if (manual) liveManual = null;
            else liveRecommended = null;
            dispatch(UiIntegrationContract.Event.LOAD_GAME, "");
            dispatch(manual ? UiIntegrationContract.Event.LOAD_MANUAL : UiIntegrationContract.Event.LOAD_RECOMMENDED, "");
        }
        renderMissionList();
    }

    private void renderMissionList() {
        LinearLayout list = findViewById(R.id.dynamicMissionList);
        if (list == null) return;
        list.removeAllViews();
        Button recommended = findViewById(R.id.btnRecommended);
        Button manual = findViewById(R.id.btnManual);
        recommended.setSelected(!manualTab);
        manual.setSelected(manualTab);
        recommended.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                getColor(manualTab ? R.color.white : R.color.surface_strong)));
        manual.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                getColor(manualTab ? R.color.surface_strong : R.color.white)));
        if (integrations == null) {
            if (manualTab) {
                addExploration(list, "캠퍼스 남쪽 산책로", "산책로를 따라 알을 찾아보세요.", null);
            } else {
                addExploration(list, "도서관 뒤편", "진로창업본부 입구 근처에서 알을 찾아보세요.", null);
                addExploration(list, "공학관 앞마당", "공학관 앞 광장을 둘러보세요.", null);
            }
            return;
        }
        if (explorationLoadFailed()) {
            showSurfaceState(UiIntegrationContract.Surface.MISSIONS, UiIntegrationContract.LoadState.ERROR, null);
        } else {
            hideSurfaceState(UiIntegrationContract.Surface.MISSIONS);
        }
        List<UiIntegrationContract.MissionItem> data = manualTab ? liveManual : liveRecommended;
        if (data == null || data.isEmpty()) {
            TextView message = new TextView(this);
            message.setTextAppearance(R.style.PlayCaption);
            message.setPadding(dp(12), dp(14), dp(12), dp(14));
            message.setText(data == null ? "탐험 장소를 불러오는 중이에요."
                    : manualTab ? "지금 고를 수 있는 장소가 없어요."
                    : "추천 장소가 없어요. 직접 장소를 골라 보세요.");
            list.addView(message);
            return;
        }
        for (UiIntegrationContract.MissionItem item : data) {
            addExploration(list, placeName(item.locationName), missionAvailability(item), item);
        }
    }

    private boolean explorationLoadFailed() {
        return gameLoadFailed || (manualTab ? manualLoadFailed : recommendedLoadFailed);
    }

    private void addExploration(LinearLayout list, String place, String hint,
                                UiIntegrationContract.MissionItem item) {
        View card = getLayoutInflater().inflate(R.layout.item_exploration, list, false);
        TextView title = card.findViewById(R.id.txtExplorePlace);
        TextView description = card.findViewById(R.id.txtExploreHint);
        Button open = card.findViewById(R.id.btnOpenExplore);
        title.setText(place);
        description.setText(hint);
        open.setContentDescription(place + " 탐험 보기");
        open.setOnClickListener(v -> {
            liveSelectedMission = item;
            selectedSensor = item == null ? null : item.sensorId;
            selectedPlace = place;
            show(Screen.DETAIL);
        });
        list.addView(card);
    }

    private String placeName(String value) {
        if (value == null || value.trim().isEmpty()) return "탐험 장소";
        return value.replace("도서관 뒷편", "도서관 뒤편");
    }

    private String missionAvailability(UiIntegrationContract.MissionItem item) {
        if (item.cooldownRemainingMs > 0) {
            long minutes = (item.cooldownRemainingMs + 59_999) / 60_000;
            return "약 " + minutes + "분 후에 다시 탐험할 수 있어요.";
        }
        if ("MISSION_COOLDOWN".equals(item.unavailableReason)) return "다음 탐험을 준비 중이에요. 잠시 후 다시 확인해 주세요.";
        if (UiMissionPolicy.canSelect(item)) return "이곳에서 알을 찾아보세요.";
        if ("SESSION_ALREADY_OCCUPIED".equals(item.unavailableReason)) return "진행 중인 탐험을 먼저 확인해 주세요.";
        if ("MONSTER_CAPACITY_REACHED".equals(item.unavailableReason)) return "몬스터 보관함이 가득 찼어요.";
        return "지금은 이곳을 탐험할 수 없어요.";
    }

    private void bindDetail() {
        setText(R.id.txtLocation, placeName(selectedPlace));
        Button start = findViewById(R.id.btnStart);
        if (integrations == null) {
            start.setText("탐험 미리보기");
        } else {
            UiIntegrationContract.MissionItem item = liveSelectedMission;
            boolean ready = UiMissionPolicy.canSelect(item) && liveGame != null
                    && liveGame.activeSessionId == null && liveGame.ownedCount + liveGame.reservedCount < 20
                    && pendingStartRequestId == null && !explorationLoadFailed();
            start.setEnabled(ready);
            start.setText(pendingStartRequestId == null ? "탐험 시작" : "탐험 준비 중…");
            if (explorationLoadFailed()) {
                setText(R.id.txtExploreDirections, "탐험 목록으로 돌아가 연결을 다시 시도해 주세요.");
            } else if (item == null) {
                setText(R.id.txtExploreDirections, "탐험 가능 여부를 확인하고 있어요.");
            } else if (!UiMissionPolicy.canSelect(item)) {
                setText(R.id.txtExploreDirections, missionAvailability(item));
            } else if (liveGame != null && liveGame.activeSessionId != null) {
                setText(R.id.txtExploreDirections, "진행 중인 탐험을 먼저 확인해 주세요.");
            } else if (liveGame != null && liveGame.ownedCount + liveGame.reservedCount >= 20) {
                setText(R.id.txtExploreDirections, "보관함에 자리를 비우면 탐험할 수 있어요.");
            } else {
                setText(R.id.txtExploreDirections, "이 장소에 도착하면 알을 찾을 수 있어요.");
            }
        }
        click(R.id.btnStart, this::startExploration);
        click(R.id.btnDetailBack, () -> show(Screen.MISSIONS));
    }

    private void startExploration() {
        if (integrations == null) {
            sawTaming = false;
            resetMiningDisplay();
            knownNotStored = true;
            previewReward = null;
            stage = UiSessionPolicy.Stage.GPS_PENDING;
            show(Screen.GPS);
            return;
        }
        if (pendingStartRequestId != null || selectedSensor == null
                || !UiMissionPolicy.canSelect(liveSelectedMission) || explorationLoadFailed()
                || liveGame == null || liveGame.activeSessionId != null
                || liveGame.ownedCount + liveGame.reservedCount >= 20) return;
        if (!CorePermissions.granted(this)) {
            new AlertDialog.Builder(this)
                    .setTitle("탐험에 필요한 권한")
                    .setMessage("정확한 위치로 탐험 장소에 도착했는지 확인해요. "
                            + "블루투스는 알을 찾는 데 필요한 주변 기기 신호를 받는 데 사용해요.")
                    .setNegativeButton("나중에", null)
                    .setPositiveButton("권한 허용", (dialog, button) -> {
                        startAfterPermission = true;
                        CorePermissions.requestIfMissing(this);
                    }).show();
            return;
        }
        pendingStartRequestId = UUID.randomUUID().toString();
        bindDetail();
        integrations.dispatch(new UiIntegrationContract.ActionRequest(
                UiIntegrationContract.Event.START_MISSION, selectedSensor, pendingStartRequestId,
                liveSelectedMission == null ? null : liveSelectedMission.listId));
    }

    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode != CorePermissions.REQUEST_CODE || !startAfterPermission) return;
        startAfterPermission = false;
        if (screen != Screen.DETAIL) return;
        if (CorePermissions.granted(this)) {
            Button start = findViewById(R.id.btnStart);
            if (start.isEnabled()) startExploration();
        } else {
            new AlertDialog.Builder(this)
                    .setTitle("권한이 필요해요")
                    .setMessage("탐험을 시작하려면 설정에서 정확한 위치와 근처 기기 권한을 허용해 주세요.")
                    .setNegativeButton("닫기", null)
                    .setPositiveButton("설정 열기", (dialog, button) -> startActivity(new Intent(
                            Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", getPackageName(), null))))
                    .show();
        }
    }

    private void bindGps() {
        setText(R.id.txtGpsPlace, placeName(selectedPlace));
        updateVisitTimer();
        visibility(R.id.btnGpsCancel, UiSessionPolicy.canRequestCancel(stage, knownNotStored));
        click(R.id.btnGpsApprove, () -> {
            if (integrations != null) {
                setText(R.id.txtGpsStatus, "도착을 확인하고 있어요. 잠시 그 자리에 머물러 주세요.");
                dispatch(UiIntegrationContract.Event.REQUEST_GPS_AUTH, selectedSensor == null ? "" : selectedSensor);
            } else {
                stage = UiSessionPolicy.Stage.ACTIVE;
                show(Screen.MINING);
            }
        });
        click(R.id.btnGpsCancel, this::requestCancel);
    }

    private void updateVisitTimer() {
        visibility(R.id.txtGpsCountdown, visitRemaining != null);
        if (visitRemaining != null) setText(R.id.txtGpsCountdown, "도착까지 " + visitRemaining + " 남음");
    }

    private void bindMining() {
        setText(R.id.txtMiningPlace, placeName(selectedPlace));
        visibility(R.id.btnPreviewMine, integrations == null);
        click(R.id.btnPreviewMine, this::tapPreviewEgg);
        click(R.id.btnMiningCancel, this::requestCancel);
        updateMining();
    }

    private void tapPreviewEgg() {
        if (integrations != null || !UiSessionPolicy.canMine(stage, gpsQualityOk)) return;
        miningHp = Math.max(0, miningHp - 15);
        if (miningHp == 0) {
            stage = UiSessionPolicy.Stage.HP_ZERO_VERIFYING;
            show(Screen.VERIFY);
        } else {
            updateMining();
            animateEggImpact();
        }
    }

    private void updateMining() {
        boolean loading = integrations != null && !hasCoreMiningState;
        setText(R.id.txtMiningGuidance, loading ? "채굴을 준비하고 있어요."
                : !gpsQualityOk ? "위치를 확인하고 있어요. 알 근처에 잠시 머물러 주세요."
                : integrations == null ? "곡괭이로 알을 두드려 보세요."
                : "알이 깨어날 때까지 이곳에 머물러 주세요.");
        ProgressBar progress = findViewById(R.id.progressHp);
        if (progress != null) {
            progress.setIndeterminate(loading);
            progress.setMax(miningMaxHp);
            progress.setProgress(miningMaxHp - miningHp);
        }
        ImageView egg = findViewById(R.id.imgEgg);
        if (egg != null) {
            int cracks = loading ? 0 : UiSessionPolicy.eggCracks(miningHp, miningMaxHp);
            egg.setImageResource(cracks == 0 ? R.drawable.egg_0 : cracks == 1 ? R.drawable.egg_1
                    : cracks == 2 ? R.drawable.egg_2 : R.drawable.egg_3);
        }
        ImageView pickaxe = findViewById(R.id.imgMiningPickaxe);
        if (pickaxe != null) pickaxe.setImageResource(pickaxeDrawable(miningPickaxeLevel));
        visibility(R.id.txtActiveTimer, activeRemaining != null);
        if (activeRemaining != null) setText(R.id.txtActiveTimer, "남은 탐험 시간 " + activeRemaining);
        visibility(R.id.btnMiningCancel, UiSessionPolicy.canRequestCancel(stage, knownNotStored));
    }

    private void bindVerify() {
        click(R.id.btnSubmitProof, () -> dispatch(UiIntegrationContract.Event.SUBMIT_ORIGINAL_PROOF, activeSessionId));
        click(R.id.btnRefresh, this::refreshExploration);
        click(R.id.btnCancelVerify, this::requestCancel);
        click(R.id.btnVerifyMissions, () -> show(Screen.MISSIONS));
        updateVerify();
    }

    private void updateVerify() {
        boolean lookup = UiSessionPolicy.needsLookupScreen(stage, liveFieldSession);
        boolean stay = stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING;
        boolean submitting = stage == UiSessionPolicy.Stage.EVIDENCE_SUBMITTING;
        if (stay) {
            sawTaming = true;
            tamingSessionId = activeSessionId;
        }
        bottomBar.setVisibility(stay ? View.GONE : View.VISIBLE);
        visibility(R.id.waitingEggPanel, !submitting);
        visibility(R.id.progressSubmitting, submitting);
        ImageView egg = findViewById(R.id.imgWaitingEgg);
        egg.setImageResource(stay ? R.drawable.monster_mystery : lookup ? R.drawable.egg_0 : R.drawable.egg_3);
        egg.setContentDescription(stay ? "아직 정체를 알 수 없는 몬스터" : lookup ? "알" : "금이 간 알");
        if (stay) startTamingAnimation(egg);
        else stopTamingAnimation();
        setText(R.id.txtVerifyHeading, lookup ? UiSessionPolicy.lookupHeading() : UiSessionPolicy.heading(stage));
        setText(R.id.txtVerifyGuidance, lookup ? UiSessionPolicy.lookupGuidance()
                : stay && integrations == null ? "몬스터가 경계를 풀고 있어요. 이 자리에 조금 더 머물러 주세요."
                : UiSessionPolicy.guidance(stage));
        visibility(R.id.btnRefresh, integrations != null && activeSessionId != null && !stay && !submitting);
        visibility(R.id.btnSubmitProof, integrations != null &&
                UiSessionPolicy.canSubmitOriginal(stage, hasTimelyPersistedProof));
        visibility(R.id.btnCancelVerify, UiSessionPolicy.canRequestCancel(stage, knownNotStored));
        visibility(R.id.btnVerifyMissions, !stay || integrations == null);
        setText(R.id.btnVerifyMissions, stay ? "미리보기 끝내기" : "탐험 목록");
    }

    private String sessionToCheck() {
        if (activeSessionId != null && !UiSessionPolicy.isTerminal(stage)) return activeSessionId;
        return liveGame == null ? null : liveGame.activeSessionId;
    }

    private void refreshExploration() {
        String sessionId = screen == Screen.MISSIONS ? sessionToCheck() : activeSessionId;
        if (integrations != null && sessionId != null) {
            dispatch(UiIntegrationContract.Event.REFRESH_ORIGINAL_SESSION, sessionId);
        }
    }

    private void bindReward() {
        UiIntegrationContract.RewardSummary reward = integrations == null ? previewReward : committedReward;
        boolean canReveal = integrations == null
                ? reward != null && UiSessionPolicy.shouldDisplayReward(stage)
                : canRevealCommittedReward();
        if (!canReveal) {
            show(Screen.VERIFY);
            return;
        }
        UiIntegrationContract.ArtworkKey key = rewardArtwork(reward);
        ImageView artwork = findViewById(R.id.imgRewardMonster);
        artwork.setVisibility(key == null ? View.GONE : View.VISIBLE);
        String name = reward.displayName;
        if (name == null || name.isEmpty() || name.equals(reward.speciesId)) {
            name = rewardMonsterName(key);
        }
        if (key != null) {
            artwork.setImageResource(artworkDrawable(key, true, false));
            artwork.setContentDescription(name);
        }
        setText(R.id.txtRewardMonster, name);
        visibility(R.id.txtRewardNew, reward.newDiscovery);
        setText(R.id.txtRewardTotal, "+" + formatCoins(
                reward.fieldGapBonusUnits + reward.collectionBonusUnits) + " 코인");
        click(R.id.btnRewardCollection, () -> {
            inventoryTab = false;
            show(Screen.COLLECTION);
        });
        click(R.id.btnRewardMissions, this::exploreAgain);
        if (key != null && !reward.sessionId.equals(rewardAnimatedSessionId)) {
            rewardAnimatedSessionId = reward.sessionId;
            animateRewardReveal();
        }
    }

    private String formatCoins(long units) {
        NumberFormat format = NumberFormat.getNumberInstance(Locale.KOREA);
        format.setMaximumFractionDigits(5);
        return format.format(CoinFormat.coinsFromUnits(units));
    }

    private UiIntegrationContract.ArtworkKey rewardArtwork(UiIntegrationContract.RewardSummary reward) {
        return UiIntegrationContract.ArtworkKey.forSpecies(reward.speciesId, reward.grade, reward.element);
    }

    private String rewardMonsterName(UiIntegrationContract.ArtworkKey key) {
        if (key == null) return "새로 만난 몬스터";
        switch (key) {
            case ICE_NORMAL: return "서리콩";
            case ICE_EPIC: return "빙화리";
            case ICE_LEGEND: return "설왕관";
            case EARTH_NORMAL: return "돌콩이";
            case EARTH_EPIC: return "이끼돌";
            case EARTH_LEGEND: return "숲의수호";
            case FIRE_NORMAL: return "불씨콩";
            case FIRE_EPIC: return "용암팡";
            case FIRE_LEGEND: return "화염왕";
            case GHOST_NORMAL: return "안개콩";
            case GHOST_EPIC: return "밤유령";
            case GHOST_LEGEND: return "별그림자";
            default: return "새로 만난 몬스터";
        }
    }

    private void exploreAgain() {
        show(Screen.MISSIONS);
    }

    private boolean debugBuild() {
        return (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
    }

    private void bindDeveloper() {
        setText(R.id.txtDeveloperState, (integrations == null ? "미리보기" : "연동 상태")
                + "\nUI 상태  " + stage
                + "\n종료 코드  " + (lastReasonCode == null ? "—" : lastReasonCode)
                + "\n완료 기록 미저장 확인  " + knownNotStored
                + "\n정시 완료 기록 보유  " + hasTimelyPersistedProof);
        visibility(R.id.btnDeveloperScenario, integrations == null);
        visibility(R.id.btnDeveloperReward, integrations == null);
        click(R.id.btnDeveloperBack, this::returnFromDeveloper);
        click(R.id.btnDeveloperScenario, () -> {
            if (!debugBuild() || integrations != null) return;
            String[] labels = new String[PREVIEW_STAGES.length];
            for (int index = 0; index < PREVIEW_STAGES.length; index++) labels[index] = PREVIEW_STAGES[index].name();
            new AlertDialog.Builder(this).setTitle("테스트 상태 적용")
                    .setItems(labels, (dialog, index) -> openPreviewStage(PREVIEW_STAGES[index])).show();
        });
        click(R.id.btnDeveloperReward, () -> {
            if (!debugBuild() || integrations != null) return;
            previewReward = new UiIntegrationContract.RewardSummary("preview-" + UUID.randomUUID(),
                    "epic-ice", "빙화리", "EPIC", "ICE", true, 25_000_000L, 5_000_000L, 0L, null, null);
            openPreviewStage(UiSessionPolicy.Stage.COMPLETED);
        });
    }

    private void returnFromDeveloper() {
        if (integrations != null && (developerSawSession || isSessionScreen(developerReturn))) showSessionScreen();
        else show(developerReturn);
        developerSawSession = false;
    }

    private boolean isSessionScreen(Screen value) {
        return value == Screen.GPS || value == Screen.MINING || value == Screen.VERIFY
                || value == Screen.REWARD || value == Screen.ENDED;
    }

    private void openPreviewStage(UiSessionPolicy.Stage next) {
        stage = next;
        if (next != UiSessionPolicy.Stage.COMPLETED) previewReward = null;
        knownNotStored = UiSessionPolicy.canRequestCancel(next, true);
        hasTimelyPersistedProof = next == UiSessionPolicy.Stage.SUBMISSION_GRACE
                || next == UiSessionPolicy.Stage.SUBMISSION_UNCONFIRMED;
        lastReasonCode = next == UiSessionPolicy.Stage.EXPIRED ? "SUBMISSION_DEADLINE_EXPIRED"
                : next == UiSessionPolicy.Stage.CANCELLED ? "USER_CANCELLED"
                : next == UiSessionPolicy.Stage.FAILED ? "OBSERVATION_EVIDENCE_INCOMPLETE" : null;
        if (next == UiSessionPolicy.Stage.COMPLETED) show(Screen.REWARD);
        else if (UiSessionPolicy.isTerminal(next)) show(Screen.ENDED);
        else if (next == UiSessionPolicy.Stage.GPS_PENDING || next == UiSessionPolicy.Stage.ACTIVE) {
            if (selectedPlace == null) selectedPlace = "도서관 뒤편";
            resetMiningDisplay();
            sawTaming = false;
            show(next == UiSessionPolicy.Stage.GPS_PENDING ? Screen.GPS : Screen.MINING);
        } else show(Screen.VERIFY);
    }

    private void bindCollection() {
        click(R.id.btnCollectionTab, () -> { inventoryTab = false; updateCollectionTabs(); populateCollection(); });
        click(R.id.btnInventoryTab, () -> { inventoryTab = true; updateCollectionTabs(); populateCollection(); });
        updateCollectionTabs();
        populateCollection();
    }

    private void updateCollectionTabs() {
        View collection = findViewById(R.id.btnCollectionTab);
        View inventory = findViewById(R.id.btnInventoryTab);
        if (collection != null) collection.setAlpha(inventoryTab ? .58f : 1f);
        if (inventory != null) inventory.setAlpha(inventoryTab ? 1f : .58f);
    }

    private void populateCollection() {
        GridLayout grid = findViewById(R.id.gridCollection);
        if (grid == null) return;
        grid.removeAllViews();
        if (integrations != null) {
            if (inventoryTab) {
                if (liveInventory == null) {
                    showSurfaceState(UiIntegrationContract.Surface.INVENTORY,
                            UiIntegrationContract.LoadState.LOADING, "보관함을 여는 중이에요.");
                    dispatch(UiIntegrationContract.Event.LOAD_INVENTORY, "");
                    return;
                }
                setText(R.id.txtCollectionCount, "보관함 · 보유 " + liveInventory.instances.size() +
                        " / 예약 " + liveInventory.reservedCount + " / 최대 " + liveInventory.capacity);
                if (liveInventory.instances.isEmpty()) {
                    showSurfaceState(UiIntegrationContract.Surface.INVENTORY,
                            UiIntegrationContract.LoadState.EMPTY, "보유 중인 몬스터가 없습니다.");
                    return;
                }
                hideSurfaceState(UiIntegrationContract.Surface.INVENTORY);
                for (UiIntegrationContract.MonsterInstance instance : liveInventory.instances) {
                    int art = artworkDrawable(instance.artworkKey, true, false);
                    String subtitle = instance.grade + " · " + instance.element + " · " +
                            productionPerHour(instance.productionRateUnitsPerMs) + "/h";
                    addCollectionCell(grid, art, instance.displayName, subtitle,
                            () -> openLiveInstance(instance));
                }
            } else {
                if (liveCollection == null) {
                    showSurfaceState(UiIntegrationContract.Surface.COLLECTION,
                            UiIntegrationContract.LoadState.LOADING, "도감을 여는 중이에요.");
                    dispatch(UiIntegrationContract.Event.LOAD_COLLECTION, "");
                    return;
                }
                int discovered = 0;
                for (UiIntegrationContract.CollectionSlot slot : liveCollection.slots) {
                    if (slot.discovered) discovered++;
                }
                setText(R.id.txtCollectionCount, "도감 발견 " + discovered + " / " + liveCollection.slots.size());
                hideSurfaceState(UiIntegrationContract.Surface.COLLECTION);
                for (UiIntegrationContract.CollectionSlot slot : liveCollection.slots) {
                    boolean hiddenGhost = !slot.discovered && slot.artworkKey != null &&
                            slot.artworkKey.name().startsWith("GHOST");
                    int art = artworkDrawable(slot.artworkKey, slot.discovered, hiddenGhost);
                    String name = slot.discovered ? slot.displayName : (hiddenGhost ? "???" : "미발견");
                    String subtitle = slot.discovered ? slot.grade + " · 보유 " + slot.ownedCount :
                            (hiddenGhost ? "숨겨진 슬롯" : "실루엣");
                    addCollectionCell(grid, art, name, subtitle, () -> openLiveCollectionSlot(slot));
                }
            }
            return;
        }
        int[] drawables = inventoryTab ? new int[]{
                R.drawable.monster_ice_epic, R.drawable.monster_earth_normal,
                R.drawable.monster_fire_normal
        } : new int[]{
                R.drawable.silhouette_ice_normal, R.drawable.monster_ice_epic,
                R.drawable.silhouette_ice_legend, R.drawable.monster_earth_normal,
                R.drawable.silhouette_earth_epic, R.drawable.silhouette_earth_legend,
                R.drawable.silhouette_fire_normal, R.drawable.silhouette_fire_epic,
                R.drawable.silhouette_fire_legend, R.drawable.ghost_unknown,
                R.drawable.ghost_unknown, R.drawable.ghost_unknown
        };
        String[] names = inventoryTab ? new String[]{"빙화리", "돌콩이", "불씨콩"} : new String[]{
                "미발견", "빙화리", "미발견", "돌콩이", "미발견", "미발견",
                "미발견", "미발견", "미발견", "???", "???", "???"
        };
        setText(R.id.txtCollectionCount, inventoryTab ?
                "보관함 · 보유 3 / 예약 0 / 최대 20 (시안)" :
                "발견한 몬스터 2 / 12");
        for (int i = 0; i < drawables.length; i++) {
            final int item = i;
            String subtitle;
            if (inventoryTab) {
                String[] rates = {"EPIC ICE · 108/h", "NORMAL EARTH · 36/h", "NORMAL FIRE · 36/h"};
                subtitle = rates[i];
            } else if (i == 1) subtitle = "EPIC · 보유 1";
            else if (i == 3) subtitle = "NORMAL · 보유 0";
            else subtitle = i >= 9 ? "숨겨진 슬롯" : "실루엣";
            addCollectionCell(grid, drawables[i], names[i], subtitle,
                    () -> openMonsterDetails(item));
        }
    }

    private void openMonsterDetails(int i) {
        if (!inventoryTab && i != 1 && i != 3) {
            msg("캠퍼스에서 이 몬스터를 찾아보세요.");
            return;
        }
        String name = inventoryTab ? new String[]{"빙화리", "돌콩이", "불씨콩"}[i] :
                (i == 1 ? "빙화리" : "돌콩이");
        boolean epic = name.equals("빙화리");
        String detail = name + (epic ? " · EPIC · ICE" : " · NORMAL · EARTH") +
                "\n시간당 " + (epic ? "108" : "36") + "재화" +
                (inventoryTab ? "\n실제 개체: 데모 #" + (i + 1) :
                        "\n발견 후 현재 보유량이 0이어도 공개 기록은 유지됩니다.");
        AlertDialog.Builder dialog = new AlertDialog.Builder(this)
                .setTitle("몬스터 정보").setMessage(detail).setNegativeButton("닫기", null);
        if (inventoryTab) {
            dialog.setPositiveButton("방출 요청", (d, w) -> {
                new AlertDialog.Builder(this).setTitle("몬스터 보내 주기")
                        .setMessage(name + " 개체 #" + (i + 1) + "을 방출하시겠습니까?" +
                                "\n이 몬스터를 도감에서 계속 볼 수 있어요. " +
                                "이 화면은 미리보기예요.")
                        .setNegativeButton("취소", null)
                        .show();
            });
        }
        dialog.show();
    }

    private void addCollectionCell(GridLayout grid, int drawable, String title,
                                   String subtitleValue, Runnable action) {
        int cellWidth = Math.min((int) (getResources().getDisplayMetrics().widthPixels / 3.6f), dp(136));
        LinearLayout slot = new LinearLayout(this);
        slot.setOrientation(LinearLayout.VERTICAL);
        slot.setPadding(dp(8), dp(8), dp(8), dp(8));
        slot.setBackgroundResource(R.drawable.bg_panel);
        GridLayout.LayoutParams lp = new GridLayout.LayoutParams();
        lp.width = cellWidth;
        lp.height = dp(142);
        lp.setMargins(dp(3), dp(3), dp(3), dp(3));
        grid.addView(slot, lp);

        ImageView picture = new ImageView(this);
        picture.setScaleType(ImageView.ScaleType.FIT_CENTER);
        picture.setImageResource(drawable);
        picture.setContentDescription(title);
        slot.addView(picture, new LinearLayout.LayoutParams(-1, 0, 1f));

        TextView name = new TextView(this);
        name.setTextColor(getColor(R.color.navy));
        name.setTextSize(11);
        name.setText(title);
        slot.addView(name);

        TextView subtitle = new TextView(this);
        subtitle.setTextColor(getColor(R.color.soft));
        subtitle.setTextSize(10);
        subtitle.setText(subtitleValue);
        slot.addView(subtitle);
        slot.setOnClickListener(v -> action.run());
    }

    private void openLiveCollectionSlot(UiIntegrationContract.CollectionSlot slot) {
        if (!slot.discovered) {
            msg("캠퍼스에서 이 몬스터를 찾아보세요.");
            return;
        }
        String detail = slot.displayName + " · " + slot.grade + " · " + slot.element +
                "\n시간당 " + productionPerHour(slot.productionRateUnitsPerMs) + " 코인" +
                "\n현재 보유: " + slot.ownedCount + "\n발견 기록은 보유량이 0이어도 유지됩니다.";
        new AlertDialog.Builder(this).setTitle("몬스터 도감 상세").setMessage(detail)
                .setPositiveButton("확인", null).show();
    }

    private void openLiveInstance(UiIntegrationContract.MonsterInstance instance) {
        String detail = instance.displayName + " · " + instance.grade + " · " + instance.element +
                "\n시간당 " + productionPerHour(instance.productionRateUnitsPerMs) + " 코인" +
                (instance.reserved ? "\n이 몬스터는 탐험이 끝나면 보낼 수 있어요." : "");
        AlertDialog.Builder dialog = new AlertDialog.Builder(this).setTitle("보관함 몬스터")
                .setMessage(detail).setNegativeButton("닫기", null);
        if (!instance.reserved && !releasePending) {
            dialog.setPositiveButton("방출 요청", (d, w) -> confirmLiveRelease(instance));
        }
        dialog.show();
    }

    private void confirmLiveRelease(UiIntegrationContract.MonsterInstance instance) {
        new AlertDialog.Builder(this).setTitle("몬스터 보내 주기")
                .setMessage(instance.displayName + "을 보내 줄까요? 도감에서는 계속 볼 수 있어요.")
                .setNegativeButton("취소", null)
                .setPositiveButton("방출 요청", (d, w) -> {
                    if (releasePending) return;
                    releasePending = true;
                    dispatch(UiIntegrationContract.Event.RELEASE_INSTANCE, instance.instanceId);
                })
                .show();
    }

    private String productionPerHour(long unitsPerMs) {
        return String.valueOf(Math.round(CoinFormat.hourlyProduction(unitsPerMs)));
    }

    private int artworkDrawable(UiIntegrationContract.ArtworkKey key,
                                boolean discovered, boolean hiddenGhost) {
        if (hiddenGhost || key == null || key == UiIntegrationContract.ArtworkKey.GHOST_UNKNOWN) {
            return R.drawable.ghost_unknown;
        }
        if (!discovered) {
            switch (key) {
                case ICE_NORMAL: return R.drawable.silhouette_ice_normal;
                case ICE_EPIC: return R.drawable.silhouette_ice_epic;
                case ICE_LEGEND: return R.drawable.silhouette_ice_legend;
                case EARTH_NORMAL: return R.drawable.silhouette_earth_normal;
                case EARTH_EPIC: return R.drawable.silhouette_earth_epic;
                case EARTH_LEGEND: return R.drawable.silhouette_earth_legend;
                case FIRE_NORMAL: return R.drawable.silhouette_fire_normal;
                case FIRE_EPIC: return R.drawable.silhouette_fire_epic;
                case FIRE_LEGEND: return R.drawable.silhouette_fire_legend;
                default: return R.drawable.ghost_unknown;
            }
        }
        switch (key) {
            case ICE_NORMAL: return R.drawable.monster_ice_normal;
            case ICE_EPIC: return R.drawable.monster_ice_epic;
            case ICE_LEGEND: return R.drawable.monster_ice_legend;
            case EARTH_NORMAL: return R.drawable.monster_earth_normal;
            case EARTH_EPIC: return R.drawable.monster_earth_epic;
            case EARTH_LEGEND: return R.drawable.monster_earth_legend;
            case FIRE_NORMAL: return R.drawable.monster_fire_normal;
            case FIRE_EPIC: return R.drawable.monster_fire_epic;
            case FIRE_LEGEND: return R.drawable.monster_fire_legend;
            case GHOST_NORMAL: return R.drawable.monster_ghost_normal;
            case GHOST_EPIC: return R.drawable.monster_ghost_epic;
            case GHOST_LEGEND: return R.drawable.monster_ghost_legend;
            default: return R.drawable.ghost_unknown;
        }
    }

    private void bindShop() {
        Button settle = findViewById(R.id.btnSettle);
        Button upgrade = findViewById(R.id.btnUpgrade);
        ImageView pickaxe = findViewById(R.id.imgShopPickaxe);
        boolean preview = integrations == null;
        setText(R.id.txtShopBalance, preview ? "1,200 코인" : liveWallet == null
                ? "내 코인 불러오는 중" : formatCoins(liveWallet.balanceUnits) + " 코인");
        setText(R.id.txtShopPending, preview ? "받을 수 있는 코인 약 73개" : liveWallet == null
                ? "받을 수 있는 코인 확인 중" : "받을 수 있는 코인 약 "
                + formatCoins(liveWallet.estimatedPendingUnits) + "개");
        setText(R.id.txtShopPickaxe, preview ? "곡괭이 Lv.2" : livePickaxe == null
                ? "곡괭이 불러오는 중" : "곡괭이 Lv." + livePickaxe.level);
        setText(R.id.txtShopEffect, "기본 채굴 속도 (DPS)\nLv.1  1.0 → Lv.2  1.2 → Lv.3  1.4\n강화하면 알을 더 빠르게 깨뜨릴 수 있어요.");
        setText(R.id.txtShopNext, preview ? "다음 강화 비용 12,000 코인" : livePickaxe == null
                ? "강화 비용 확인 중" : livePickaxe.nextUpgradeCostUnits == null ? "최고 단계예요."
                : "다음 강화 비용 " + formatCoins(livePickaxe.nextUpgradeCostUnits) + " 코인");
        if (preview || livePickaxe != null) {
            pickaxe.setImageResource(pickaxeDrawable(preview ? 2 : livePickaxe.level));
        }
        boolean shopBusy = settlementPending || upgradePending;
        settle.setEnabled(!preview && liveWallet != null && !shopBusy);
        upgrade.setEnabled(!preview && liveWallet != null && livePickaxe != null
                && livePickaxe.nextUpgradeCostUnits != null && !shopBusy);
        settle.setText(settlementPending ? "코인 받는 중…" : "코인 받기");
        upgrade.setText(upgradePending ? "강화 중…" : "곡괭이 강화");
        click(R.id.btnSettle, () -> {
            settlementPending = true;
            bindShop();
            dispatch(UiIntegrationContract.Event.SETTLE_PRODUCTION, "");
        });
        click(R.id.btnUpgrade, () -> {
            upgradePending = true;
            bindShop();
            dispatch(UiIntegrationContract.Event.UPGRADE_PICKAXE, String.valueOf(livePickaxe.level + 1));
        });
    }

    private void loadShop() {
        dispatch(UiIntegrationContract.Event.LOAD_WALLET, "");
        dispatch(UiIntegrationContract.Event.LOAD_PICKAXE, "");
    }

    private void bindEnded() {
        boolean escaped = UiSessionPolicy.shouldShowEscape(stage, sawTaming);
        setText(R.id.txtEndedHeading, escaped ? "몬스터가 달아났어요" : UiSessionPolicy.heading(stage));
        ImageView image = findViewById(R.id.imgEndedMonster);
        if (escaped && image.getTag() == null) {
            image.setTag("escaped");
            image.setImageResource(R.drawable.monster_mystery);
            escapeAnimation = new AnimatorSet();
            escapeAnimation.playTogether(
                    ObjectAnimator.ofFloat(image, View.TRANSLATION_X, 0f, dp(120)),
                    ObjectAnimator.ofFloat(image, View.TRANSLATION_Y, 0f, -dp(12), 0f, -dp(20)),
                    ObjectAnimator.ofFloat(image, View.ALPHA, 1f, 1f, 0f));
            escapeAnimation.setDuration(1000L);
            escapeAnimation.start();
        }
        setText(R.id.txtEndedGuidance, UiSessionPolicy.endedGuidance(stage, lastReasonCode));
        visibility(R.id.btnEndedRefresh, integrations != null && activeSessionId != null);
        click(R.id.btnEndedRefresh, this::refreshExploration);
        click(R.id.btnEndedMissions, this::exploreAgain);
    }

    private void showSurfaceState(UiIntegrationContract.Surface surface,
                                  UiIntegrationContract.LoadState loadState, String message) {
        if (stateOverlay == null) return;
        overlaySurface = surface;
        stateOverlay.setVisibility(View.VISIBLE);
        ImageView icon = findViewById(R.id.imgStateIcon);
        ProgressBar progress = findViewById(R.id.progressState);
        Button retry = findViewById(R.id.btnStateRetry);
        boolean loading = loadState == UiIntegrationContract.LoadState.LOADING;
        if (progress != null) progress.setVisibility(loading ? View.VISIBLE : View.GONE);
        if (retry != null) retry.setVisibility(loadState == UiIntegrationContract.LoadState.ERROR ?
                View.VISIBLE : View.GONE);
        if (icon != null) {
            icon.setImageResource(loadState == UiIntegrationContract.LoadState.ERROR ?
                    R.drawable.icon_failure : loadState == UiIntegrationContract.LoadState.EMPTY ?
                    R.drawable.icon_collection : R.drawable.icon_loading);
            icon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }
        setText(R.id.txtStateTitle, loading ? "데이터를 불러오는 중" :
                loadState == UiIntegrationContract.LoadState.EMPTY ? "표시할 내용이 없습니다" :
                        "데이터를 불러오지 못했습니다");
        setText(R.id.txtStateMessage, message != null ? message : loading ? "잠시만 기다려 주세요."
                : loadState == UiIntegrationContract.LoadState.EMPTY ? "새 소식이 생기면 여기에 보여 드릴게요."
                : "잠시 후 다시 시도해 주세요.");
    }

    private void hideSurfaceState(UiIntegrationContract.Surface surface) {
        if (stateOverlay == null) return;
        if (surface == null || overlaySurface == surface) {
            stateOverlay.setVisibility(View.GONE);
            overlaySurface = null;
        }
    }

    private boolean surfaceMatchesScreen(UiIntegrationContract.Surface surface) {
        switch (surface) {
            case MISSIONS: return screen == Screen.MISSIONS;
            case MISSION_DETAIL: return screen == Screen.DETAIL;
            case SESSION: return screen == Screen.GPS || screen == Screen.MINING ||
                    screen == Screen.VERIFY || screen == Screen.ENDED || screen == Screen.REWARD;
            case COLLECTION: return screen == Screen.COLLECTION && !inventoryTab;
            case INVENTORY: return screen == Screen.COLLECTION && inventoryTab;
            case WALLET:
            case PICKAXE: return screen == Screen.SHOP;
            default: return false;
        }
    }

    private void retryVisibleSurface() {
        if (integrations == null || overlaySurface == null) return;
        switch (overlaySurface) {
            case MISSIONS:
                dispatch(UiIntegrationContract.Event.LOAD_GAME, "");
                dispatch(manualTab ? UiIntegrationContract.Event.LOAD_MANUAL :
                        UiIntegrationContract.Event.LOAD_RECOMMENDED, "");
                break;
            case MISSION_DETAIL:
                dispatch(UiIntegrationContract.Event.LOAD_MISSION_DETAIL, selectedSensor);
                break;
            case SESSION:
                dispatch(UiIntegrationContract.Event.REFRESH_ORIGINAL_SESSION,
                        activeSessionId == null ? "" : activeSessionId);
                break;
            case COLLECTION:
                dispatch(UiIntegrationContract.Event.LOAD_COLLECTION, "");
                break;
            case INVENTORY:
                dispatch(UiIntegrationContract.Event.LOAD_INVENTORY, "");
                break;
            case WALLET:
            case PICKAXE:
                loadShop();
                break;
        }
    }

    private void updateBottomNavigation(Screen selected) {
        Button missions = findViewById(R.id.navMissions);
        Button collection = findViewById(R.id.navCollection);
        Button shop = findViewById(R.id.navShop);
        if (missions != null) missions.setTextColor(getColor(selected == Screen.MISSIONS ||
                selected == Screen.DETAIL ? R.color.primary : R.color.soft));
        if (collection != null) collection.setTextColor(getColor(selected == Screen.COLLECTION ?
                R.color.primary : R.color.soft));
        if (shop != null) shop.setTextColor(getColor(selected == Screen.SHOP ?
                R.color.primary : R.color.soft));
        styleNavigationTab(missions, selected == Screen.MISSIONS || selected == Screen.DETAIL);
        styleNavigationTab(collection, selected == Screen.COLLECTION);
        styleNavigationTab(shop, selected == Screen.SHOP);
    }

    private void styleNavigationTab(Button button, boolean selected) {
        if (button == null) return;
        button.setSelected(selected);
        button.setTypeface(android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.NORMAL), selected
                ? android.graphics.Typeface.BOLD : android.graphics.Typeface.NORMAL);
    }

    /** Core has already qualified and throttled this cue. No HP or GPS decision here. */
    public void applyCoreStrikeCue() {
        runOnUiThread(() -> {
            if (presentationVisible && screen == Screen.MINING && stage == UiSessionPolicy.Stage.ACTIVE) animateEggImpact();
        });
    }

    private void startTamingAnimation(View image) {
        if (!presentationVisible || tamingAnimation != null) return;
        ObjectAnimator bob = ObjectAnimator.ofFloat(image, View.TRANSLATION_Y, 0f, -dp(12), 0f);
        ObjectAnimator sway = ObjectAnimator.ofFloat(image, View.ROTATION, -4f, 4f, -4f);
        bob.setRepeatCount(ValueAnimator.INFINITE);
        sway.setRepeatCount(ValueAnimator.INFINITE);
        tamingAnimation = new AnimatorSet();
        tamingAnimation.playTogether(bob, sway);
        tamingAnimation.setDuration(1400L);
        tamingAnimation.start();
    }

    private void stopTamingAnimation() {
        if (tamingAnimation != null) tamingAnimation.cancel();
        tamingAnimation = null;
        View image = findViewById(R.id.imgWaitingEgg);
        if (image != null) {
            image.setTranslationY(0f);
            image.setRotation(0f);
        }
    }

    private void stopPresentationAnimations() {
        stopTamingAnimation();
        if (escapeAnimation != null) escapeAnimation.end();
        escapeAnimation = null;
        if (impactAnimation != null) impactAnimation.cancel();
        impactAnimation = null;
        View egg = findViewById(R.id.imgEgg);
        if (egg != null) {
            egg.setTranslationX(0f);
            egg.setScaleX(1f);
            egg.setScaleY(1f);
        }
        View pickaxe = findViewById(R.id.imgMiningPickaxe);
        if (pickaxe != null) {
            pickaxe.setRotation(0f);
            pickaxe.setTranslationX(0f);
            pickaxe.setTranslationY(0f);
        }
    }

    private void animateEggImpact() {
        ImageView egg = findViewById(R.id.imgEgg);
        if (egg == null) return;
        if (impactAnimation != null) impactAnimation.cancel();
        View pickaxe = findViewById(R.id.imgMiningPickaxe);
        if (pickaxe == null) return;
        egg.setTranslationX(0f);
        egg.setScaleX(1f);
        egg.setScaleY(1f);
        // The tool rests beside the egg; its head moves into the shell before it shakes.
        ObjectAnimator left = ObjectAnimator.ofFloat(egg, View.TRANSLATION_X, 0f, -dp(6), dp(6), 0f);
        ObjectAnimator scaleX = ObjectAnimator.ofFloat(egg, View.SCALE_X, 1f, .94f, 1f);
        ObjectAnimator scaleY = ObjectAnimator.ofFloat(egg, View.SCALE_Y, 1f, .94f, 1f);
        AnimatorSet shake = new AnimatorSet();
        shake.playTogether(left, scaleX, scaleY);
        shake.setStartDelay(110L);
        shake.setDuration(150L);
        AnimatorSet swing = new AnimatorSet();
        swing.playTogether(
                ObjectAnimator.ofFloat(pickaxe, View.ROTATION, 0f, -22f, 0f),
                ObjectAnimator.ofFloat(pickaxe, View.TRANSLATION_X, 0f, -dp(36), 0f),
                ObjectAnimator.ofFloat(pickaxe, View.TRANSLATION_Y, 0f, dp(12), 0f));
        swing.setDuration(260L);
        impactAnimation = new AnimatorSet();
        impactAnimation.playTogether(swing, shake);
        impactAnimation.start();
    }

    private void animateRewardReveal() {
        ImageView image = findViewById(R.id.imgRewardMonster);
        if (image == null || image.getVisibility() != View.VISIBLE) return;
        image.setAlpha(0f);
        image.setScaleX(.55f);
        image.setScaleY(.55f);
        AnimatorSet set = new AnimatorSet();
        set.playTogether(ObjectAnimator.ofFloat(image, View.ALPHA, 0f, 1f),
                ObjectAnimator.ofFloat(image, View.SCALE_X, .55f, 1.08f, 1f),
                ObjectAnimator.ofFloat(image, View.SCALE_Y, .55f, 1.08f, 1f));
        set.setDuration(620L);
        set.start();
    }

    private int pickaxeDrawable(int level) {
        return level >= 3 ? R.drawable.pickaxe_3 : level == 2 ?
                R.drawable.pickaxe_2 : R.drawable.pickaxe_1;
    }

    private String mutationErrorMessage(String code) {
        if ("INSUFFICIENT_BALANCE".equals(code)) return "코인이 부족해요.";
        if ("LEVEL_CONFLICT".equals(code)) return "현재 곡괭이를 다시 확인해 주세요.";
        if ("MAX_LEVEL".equals(code)) return "이미 최고 단계입니다.";
        if ("OUTCOME_UNKNOWN".equals(code)) return "결과를 확인하지 못했어요. 같은 동작을 다시 시도해 주세요.";
        if ("MONSTER_ALREADY_RELEASED".equals(code)) return "이미 보내 준 몬스터예요.";
        if ("MONSTER_NOT_FOUND".equals(code)) return "보유 중인 몬스터를 찾지 못했어요.";
        if ("INSTANCE_RESERVED".equals(code)) return "이 몬스터는 탐험이 끝나면 보낼 수 있어요.";
        return "완료하지 못했어요. 잠시 후 다시 시도해 주세요.";
    }

    private void requestCancel() {
        if (!UiSessionPolicy.canRequestCancel(stage, knownNotStored)) {
            msg("탐험 결과를 확인할 때까지 기다려 주세요.");
            return;
        }
        new AlertDialog.Builder(this).setTitle("탐험을 그만둘까요?")
                .setMessage("지금 그만두면 이 알을 부화시킬 수 없어요.")
                .setNegativeButton("닫기", null)
                .setPositiveButton("그만두기", (dialog, button) -> {
                    if (integrations != null) {
                        dispatch(UiIntegrationContract.Event.CANCEL_ORIGINAL_SESSION, activeSessionId);
                    } else {
                        knownNotStored = false;
                        stage = UiSessionPolicy.Stage.CANCELLED;
                        lastReasonCode = "USER_CANCELLED";
                        show(Screen.ENDED);
                    }
                }).show();
    }

    private void click(int id, Runnable callback) {
        View view = findViewById(id);
        if (view != null) view.setOnClickListener(v -> callback.run());
    }

    private void setText(int id, String value) {
        TextView text = findViewById(id);
        if (text != null) text.setText(value);
    }

    private void visibility(int id, boolean visible) {
        View v = findViewById(id);
        if (v != null) v.setVisibility(visible ? View.VISIBLE : View.GONE);
    }

    private void msg(String value) { Toast.makeText(this, value, Toast.LENGTH_LONG).show(); }
    private int dp(float dp) { return (int)(dp * getResources().getDisplayMetrics().density + .5f); }

    @Override public void onBackPressed() {
        if (screen == Screen.GPS || screen == Screen.MINING ||
                (integrations != null && screen == Screen.VERIFY && stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING)) {
            requestCancel();
            return;
        }
        if (screen == Screen.DEVELOPER) { returnFromDeveloper(); return; }
        if (screen == Screen.DETAIL) { show(Screen.MISSIONS); return; }
        if (screen != Screen.MISSIONS) { show(Screen.MISSIONS); return; }
        super.onBackPressed();
    }
}
