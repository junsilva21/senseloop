package kr.ac.cbnu.senseloop;

import android.animation.AnimatorSet;
import android.animation.ObjectAnimator;
import android.app.Activity;
import android.app.AlertDialog;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.GridLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;
import java.util.List;
import java.util.UUID;

/**
 * 4번 담당 Android Game UI/UX implementation preview.
 *
 * This Activity has NO authority to verify GPS, parse BLE, create/finish sessions,
 * decide a reward, or credit wallet balances. All scenario controls explicitly
 * simulate messages from Android Core or Backend. They NEVER call real endpoints.
 * Integration owner can send authoritative state through applySessionPresentation().
 */
public class MainActivity extends Activity {
    private enum Screen { MISSIONS, DETAIL, GPS, MINING, VERIFY, REWARD, ENDED, COLLECTION, SHOP }

    private static final UiSessionPolicy.Stage[] DEMO_STAGES = {
            UiSessionPolicy.Stage.HP_ZERO_VERIFYING,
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
    private String selectedSensor = "sensor 07";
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
    private int demoHp = 75;
    private int maxHp = 75; // session start snapshot initialHp from Core (rule v2: 75)
    private boolean isRenderingDemoSpinner = false;
    private boolean settlementPending = false;
    private boolean upgradePending = false;
    private String lastReasonCode = null;
    private String pendingStartRequestId = null;
    private String rewardAnimatedSessionId = null;
    private UiIntegrationContract.Surface overlaySurface = null;
    private UiIntegrationContract integrations; // null until team Core/Backend connects an adapter
    private UiIntegrationContract.GameSummary liveGame;
    private UiIntegrationContract.WalletSummary liveWallet;
    private UiIntegrationContract.PickaxeSummary livePickaxe;
    private UiIntegrationContract.MissionItem liveSelectedMission;
    private List<UiIntegrationContract.MissionItem> liveRecommended;
    private List<UiIntegrationContract.MissionItem> liveManual;

    /** Interface installation is opt-in; UI preview works without credentials or API keys. */
    public void setIntegration(UiIntegrationContract integrations) {
        this.integrations = integrations;
        if (integrations != null) {
            // The Core owner may attach later; never assume the device has no active session.
            integrations.dispatch(UiIntegrationContract.Event.LOAD_GAME, "");
            integrations.dispatch(UiIntegrationContract.Event.RESTORE_SESSIONS, "");
            integrations.dispatch(UiIntegrationContract.Event.LOAD_RECOMMENDED, "");
            integrations.dispatch(UiIntegrationContract.Event.LOAD_MANUAL, "");
            if (screen == Screen.MISSIONS) show(Screen.MISSIONS);
        }
    }

    /** Must be called only from validated Core/Backend responses on the UI thread. */
    public void applySessionPresentation(UiIntegrationContract.SessionPresentation viewState) {
        if (viewState == null || viewState.uiStage == null) return;
        runOnUiThread(() -> {
            stage = viewState.uiStage;
            if (stage == UiSessionPolicy.Stage.GPS_PENDING) pendingStartRequestId = null;
            if (activeSessionId == null || !activeSessionId.equals(viewState.sessionId)) {
                committedReward = null; // Never reuse last session's reward in a new session.
                hasCoreMiningState = false;
            }
            activeSessionId = viewState.sessionId;
            lastReasonCode = viewState.reasonCode;
            knownNotStored = viewState.storageBoundary ==
                    UiIntegrationContract.StorageBoundary.CONFIRMED_NOT_STORED;
            hasTimelyPersistedProof = viewState.persistedTimelyProof;
            liveFieldSession = viewState.liveFieldSession;
            if (stage == UiSessionPolicy.Stage.COMPLETED && committedReward != null) {
                show(Screen.REWARD);
            } else if (UiSessionPolicy.isTerminal(stage)) {
                show(stage == UiSessionPolicy.Stage.COMPLETED ? Screen.VERIFY : Screen.ENDED);
            } else if (UiSessionPolicy.needsLookupScreen(stage, liveFieldSession)) {
                show(Screen.VERIFY); // no live field engine: never open GPS/mining screens
            } else if (stage == UiSessionPolicy.Stage.GPS_PENDING) {
                show(Screen.GPS);
            } else if (stage == UiSessionPolicy.Stage.ACTIVE) {
                show(Screen.MINING);
            } else {
                show(Screen.VERIFY);
            }
        });
    }

    /** Data-only callbacks. Live UI never substitutes demo fixtures for missing API responses. */
    public void applyGameSummary(UiIntegrationContract.GameSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            liveGame = summary;
            if (summary.activeSessionId != null) activeSessionId = summary.activeSessionId;
            if (screen == Screen.MISSIONS) bindMissions();
        });
    }

    public void applyMissionList(boolean manual, List<UiIntegrationContract.MissionItem> missions) {
        if (missions == null) return;
        runOnUiThread(() -> {
            if (manual) liveManual = missions; else liveRecommended = missions;
            if (screen == Screen.MISSIONS) renderMissionList();
        });
    }

    public void applyWalletSummary(UiIntegrationContract.WalletSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            liveWallet = summary;
            settlementPending = false;
            if (screen == Screen.SHOP) bindShop();
        });
    }

    public void applyPickaxeSummary(UiIntegrationContract.PickaxeSummary summary) {
        if (summary == null) return;
        runOnUiThread(() -> {
            livePickaxe = summary;
            upgradePending = false;
            if (screen == Screen.SHOP) bindShop();
        });
    }

    public void applyCollectionSnapshot(UiIntegrationContract.CollectionSnapshot snapshot) {
        if (snapshot == null) return;
        runOnUiThread(() -> {
            liveCollection = snapshot;
            hideSurfaceState(UiIntegrationContract.Surface.COLLECTION);
            if (screen == Screen.COLLECTION && !inventoryTab) populateCollection();
        });
    }

    public void applyInventorySnapshot(UiIntegrationContract.InventorySnapshot snapshot) {
        if (snapshot == null) return;
        runOnUiThread(() -> {
            liveInventory = snapshot;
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
            if (result.event == UiIntegrationContract.Event.SETTLE_PRODUCTION) {
                settlementPending = false;
            } else if (result.event == UiIntegrationContract.Event.UPGRADE_PICKAXE) {
                upgradePending = false;
            }
            if (screen == Screen.SHOP) bindShop();
            String notice = result.message;
            if (notice == null || notice.isEmpty()) {
                notice = result.success ? "서버 처리가 완료되었습니다. 최신 값을 조회합니다." :
                        mutationErrorMessage(result.errorCode);
            }
            msg(notice);
            if (result.success && integrations != null) {
                if (result.event == UiIntegrationContract.Event.SETTLE_PRODUCTION) {
                    dispatch(UiIntegrationContract.Event.LOAD_WALLET, "");
                } else if (result.event == UiIntegrationContract.Event.UPGRADE_PICKAXE) {
                    dispatch(UiIntegrationContract.Event.LOAD_PICKAXE, "");
                } else if (result.event == UiIntegrationContract.Event.RELEASE_INSTANCE) {
                    dispatch(UiIntegrationContract.Event.LOAD_INVENTORY, "");
                    dispatch(UiIntegrationContract.Event.LOAD_COLLECTION, "");
                }
            }
        });
    }

    public void applyCoreMiningDisplay(UiIntegrationContract.MiningPresentation state) {
        if (state == null) return;
        String evidence = "대상 광고: " + yesNo(state.targetObserved) +
                " · 파싱: " + yesNo(state.packetParsed) +
                " · 측정 유효: " + yesNo(state.measurementValid);
        runOnUiThread(() -> { if (state.maxHp > 0) maxHp = state.maxHp; }); // before the HP update below
        applyCoreMiningDisplay(state.hp, state.validGps, state.gpsBleDescription, evidence);
        runOnUiThread(() -> {
            if (screen != Screen.MINING) return;
            if (state.activeRemainingText != null) setText(R.id.txtActiveTimer, state.activeRemainingText);
            if (state.researchSummary != null) setText(R.id.txtResearchSummary, state.researchSummary);
            ImageView pickaxe = findViewById(R.id.imgMiningPickaxe);
            if (pickaxe != null) pickaxe.setImageResource(pickaxeDrawable(state.pickaxeLevel));
        });
    }

    public void showStartError(String backendErrorCode) {
        runOnUiThread(() -> {
            if (screen != Screen.DETAIL) return;
            Button start = findViewById(R.id.btnStart);
            if (start != null) start.setEnabled(true);
            pendingStartRequestId = null;
            String msg;
            switch (backendErrorCode == null ? "" : backendErrorCode) {
                case "MISSION_UNAVAILABLE": msg = "현재 참여할 수 없는 미션입니다."; break;
                case "MISSION_COOLDOWN": msg = "재참여 제한 시간이 남아 있습니다."; break;
                case "SESSION_ALREADY_OCCUPIED": msg = "기존 미션의 상태를 확인해 주세요."; break;
                case "MONSTER_CAPACITY_REACHED": msg = "몬스터 보관함 공간이 부족합니다."; break;
                case "CONFIG_VERSION_MISMATCH": msg = "현재 앱 버전으로 미션을 시작할 수 없습니다."; break;
                default: msg = "시작 결과를 확인하지 못했습니다. 기존 요청을 조회해 주세요.";
            }
            new AlertDialog.Builder(this).setTitle("미션 시작 확인").setMessage(msg)
                    .setPositiveButton("확인", null).show();
        });
    }

    /** Core-only state update; never measured or calculated by Activity. */
    public void applyCoreMiningDisplay(int hp, boolean validGps,
                                       String gpsBleDescription, String evidenceDescription) {
        runOnUiThread(() -> {
            demoHp = Math.max(0, Math.min(maxHp, hp));
            gpsQualityOk = validGps;
            hasCoreMiningState = true;
            if (screen == Screen.MINING) {
                updateMining();
                if (gpsBleDescription != null) setText(R.id.txtGpsBle, gpsBleDescription);
                if (evidenceDescription != null) setText(R.id.txtEvidence, evidenceDescription);
            }
        });
    }

    /** Call only after verified Backend COMPLETED + committed reward payload. */
    public void applyCommittedReward(UiIntegrationContract.RewardSummary reward) {
        if (reward == null) return;
        runOnUiThread(() -> {
            if (activeSessionId == null || !activeSessionId.equals(reward.sessionId)) return;
            committedReward = reward;
            if (stage == UiSessionPolicy.Stage.COMPLETED) show(Screen.REWARD);
        });
    }

    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        host = findViewById(R.id.contentHost);
        bottomBar = findViewById(R.id.bottomBar);
        stateOverlay = findViewById(R.id.stateOverlay);
        applySystemBarPadding();
        click(R.id.navMissions, () -> show(Screen.MISSIONS));
        click(R.id.navCollection, () -> show(Screen.COLLECTION));
        click(R.id.navShop, () -> show(Screen.SHOP));
        click(R.id.btnStateRetry, this::retryVisibleSurface);
        // Never auto-resume mining when the Activity or process restarts.
        // Core/Backend must check server occupancy and persisted original session before any resume.
        show(Screen.MISSIONS);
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
            msg("UI 시연용: " + event + " · 실제 Core/Backend 연결 전");
            return;
        }
        integrations.dispatch(event, id);
    }

    private void show(Screen next) {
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
            default: layout = R.layout.screen_missions;
        }
        host.removeAllViews();
        View content = getLayoutInflater().inflate(layout, host, false);
        host.addView(content);
        // User must remain in foreground during GPS/ACTIVE/HP_ZERO_VERIFYING.
        boolean missionForeground = next == Screen.GPS || next == Screen.MINING ||
                (next == Screen.VERIFY && stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING);
        bottomBar.setVisibility(missionForeground ? View.GONE : View.VISIBLE);
        updateBottomNavigation(next);
        switch (next) {
            case MISSIONS: bindMissions(); break;
            case DETAIL: bindDetail(); break;
            case GPS: bindGps(); break;
            case MINING: bindMining(); break;
            case VERIFY: bindVerify(); break;
            case REWARD: bindReward(); break;
            case ENDED: bindEnded(); break;
            case COLLECTION: bindCollection(); break;
            case SHOP: bindShop(); break;
        }
    }

    private void bindMissions() {
        if (integrations == null) {
            setText(R.id.txtWalletSummary, "확정 재화 1,200 · 보유 7 / 예약 0 / 최대 20 (예시)");
            setText(R.id.txtOccupancy, "서버 점유 세션 없음 · 참여 여부는 서버가 최종 판단 (예시)");
        } else if (liveGame == null) {
            setText(R.id.txtWalletSummary, "서버 재화·보유 현황 조회 중");
            setText(R.id.txtOccupancy, "서버 점유 세션 확인 중 · 시작 요청 대기");
        } else {
            setText(R.id.txtWalletSummary, "확정 재화 " + CoinFormat.coinsFromUnits(liveGame.balanceUnits)
                    + " · 보유 " + liveGame.ownedCount + " / 예약 " + liveGame.reservedCount + " / 최대 20");
            setText(R.id.txtOccupancy, liveGame.activeSessionId == null ?
                    "서버 점유 세션 없음 · 다른 시작 조건 확인 필요" :
                    "진행·처리 중인 원세션 존재 · 신규 시작 제한 · 원세션 상태 확인");
        }
        click(R.id.btnRecommended, () -> { manualTab = false; updateMissionTabs(); });
        click(R.id.btnManual, () -> { manualTab = true; updateMissionTabs(); });
        click(R.id.btnOpen07, () -> openMission("sensor 07"));
        click(R.id.btnOpen15, () -> openMission("sensor 15"));
        click(R.id.btnOpen31, () -> openMission("sensor 31"));
        click(R.id.btnSessionRecovery, () -> {
            if (integrations != null) {
                if (activeSessionId == null) {
                    msg("서버 점유 외의 로컬 원세션 ID는 Android Core에서 확인해야 합니다.");
                } else dispatch(UiIntegrationContract.Event.REFRESH_ORIGINAL_SESSION, activeSessionId);
                return;
            }
            new AlertDialog.Builder(this)
                .setTitle("원세션 조회 · 데모")
                .setMessage("실제 앱은 서버 activeSessionId와 단말에 남은 원 sessionId를 각각 조회합니다. " +
                        "자동 채굴 재개는 금지되며, 저장된 정시 근거가 있을 때만 기존 근거를 복구합니다. " +
                        "현재 Core/Backend 미연동으로 실제 조회는 실행되지 않습니다.")
                .setPositiveButton("확인", null).show();
        });
        Button recovery = findViewById(R.id.btnSessionRecovery);
        if (recovery != null) recovery.setText(integrations == null ?
                "미확인 원세션 확인 (데모)" : "진행·미확인 원세션 상태 확인");
        updateMissionTabs();
    }

    private void updateMissionTabs() {
        visibility(R.id.cardRecommended07, !manualTab);
        visibility(R.id.cardRecommended15, !manualTab);
        visibility(R.id.cardManual31, manualTab);
        // Manual view never contains UNAVAILABLE; there is no reward/grade leakage.
        if (integrations != null) {
            visibility(R.id.cardRecommended07, false);
            visibility(R.id.cardRecommended15, false);
            visibility(R.id.cardManual31, false);
            renderMissionList();
        } else visibility(R.id.dynamicMissionList, false);
        if (findViewById(R.id.btnRecommended) != null) {
            findViewById(R.id.btnRecommended).setAlpha(manualTab ? .58f : 1f);
            findViewById(R.id.btnManual).setAlpha(manualTab ? 1f : .58f);
        }
    }

    private void renderMissionList() {
        LinearLayout list = findViewById(R.id.dynamicMissionList);
        if (list == null || integrations == null) return;
        list.removeAllViews();
        list.setVisibility(View.VISIBLE);
        List<UiIntegrationContract.MissionItem> data = manualTab ? liveManual : liveRecommended;
        if (data == null) {
            list.addView(buildLabel("서버 " + (manualTab ? "수동 참여" : "추천 미션") + " 목록 조회 중"));
            return;
        }
        if (data.isEmpty()) {
            list.addView(buildLabel("현재 표시할 " + (manualTab ? "수동 참여" : "추천") + " 미션이 없습니다."));
            return;
        }
        for (UiIntegrationContract.MissionItem item : data) {
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setPadding(dp(14), dp(14), dp(14), dp(14));
            card.setBackgroundResource(R.drawable.bg_panel);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
            lp.bottomMargin = dp(12);
            list.addView(card, lp);
            TextView title = buildLabel(item.sensorId + " · " + item.locationName);
            card.addView(title);
            String recommendation = manualTab ? "관리자 점검 대기 · 일반 참여" :
                    (item.recommendationScore == null ? "추천 점수 미산출" : "추천 점수 " + item.recommendationScore);
            TextView description = buildLabel(recommendation + " · " +
                    (item.eligible ? "참여 가능" : "참여 제한: " + item.unavailableReason));
            card.addView(description);
            if (!item.eligible && item.cooldownRemainingMs > 0)
                card.addView(buildLabel("남은 제한 " + (item.cooldownRemainingMs / 1000) + "초 (서버 응답)"));
            Button open = new Button(this);
            open.setText("미션 상세");
            open.setEnabled(item.eligible);
            card.addView(open, new LinearLayout.LayoutParams(-1, -2));
            open.setOnClickListener(v -> {
                liveSelectedMission = item;
                selectedSensor = item.sensorId;
                show(Screen.DETAIL);
            });
        }
    }

    private TextView buildLabel(String value) {
        TextView label = new TextView(this);
        label.setText(value);
        label.setTextSize(14);
        label.setTextColor(getColor(R.color.navy));
        label.setPadding(0, 0, 0, dp(8));
        return label;
    }

    private void openMission(String sensor) { selectedSensor = sensor; show(Screen.DETAIL); }

    private void bindDetail() {
        setText(R.id.txtSensor, selectedSensor);
        if (integrations != null) {
            UiIntegrationContract.MissionItem item = liveSelectedMission;
            setText(R.id.txtLocation, item == null ? "등록 설치 장소 조회 중" :
                    "등록 설치 장소 · " + item.locationName);
            setText(R.id.txtScore, item == null ? "참여 가능 정보 조회 중" :
                    item.recommendationScore == null ? "수동 참여 · 추천 점수 없음" :
                    "추천 점수 · " + item.recommendationScore);
            Button start = findViewById(R.id.btnStart);
            if (start != null) {
                boolean ready = item != null && item.eligible && liveGame != null &&
                        liveGame.activeSessionId == null &&
                        liveGame.ownedCount + liveGame.reservedCount < 20;
                start.setEnabled(ready);
                start.setText(ready ? "미션 시작 요청" : "현재 미션 시작 제한");
            }
        } else {
        setText(R.id.txtLocation, selectedSensor.equals("sensor 31") ?
                "등록 설치 장소 · 캠퍼스 남측 (화면 시안용 가상 위치)" :
                "등록 설치 장소 · 공학관 부근 (화면 시안용 가상 위치)");
        setText(R.id.txtScore, selectedSensor.equals("sensor 31") ?
                "관리자 점검 대기 · 일반 참여 허용 · 추천 점수 없음" :
                "추천 점수 · " + (selectedSensor.equals("sensor 07") ? "180" : "70") + " (시안)");
        }
        click(R.id.btnStart, () -> {
            if (integrations != null) {
                Button start = findViewById(R.id.btnStart);
                if (start != null) start.setEnabled(false); // prevent duplicate clicks pending response
                pendingStartRequestId = UUID.randomUUID().toString();
                integrations.dispatch(new UiIntegrationContract.ActionRequest(
                        UiIntegrationContract.Event.START_MISSION,
                        selectedSensor, pendingStartRequestId));
                return; // Wait for actual server start response; do not assume approval.
            }
            new AlertDialog.Builder(this)
                    .setTitle("DEMO · 가상 시작 승인")
                    .setMessage("실제 서버에 미션을 만들지 않습니다. GPS_PENDING 화면으로 이동해 UI를 검토할까요?")
                    .setNegativeButton("취소", null)
                    .setPositiveButton("시연 진행", (d, w) -> {
                        demoHp = maxHp;
                        gpsQualityOk = true;
                        stage = UiSessionPolicy.Stage.GPS_PENDING;
                        show(Screen.GPS);
                    }).show();
        });
        click(R.id.btnDetailBack, () -> show(Screen.MISSIONS));
    }

    private void bindGps() {
        setText(R.id.txtGpsSensor, selectedSensor);
        setText(R.id.txtGpsCountdown, integrations == null ?
                "GPS 인증 제한 · 최대 180초 (서버 시각 기준 · 데모)" :
                "GPS 인증 제한 · 서버 기한 정보 수신 대기");
        setText(R.id.txtGpsStatus, integrations == null ?
                "위치 정확도·거리 인증 중 (실제 GPS 측정 없음)" :
                "Android Core의 유효 GPS 인증 결과 대기");
        visibility(R.id.btnGpsApprove, integrations == null);
        click(R.id.btnGpsApprove, () -> {
            if (integrations != null) {
                dispatch(UiIntegrationContract.Event.REQUEST_GPS_AUTH, selectedSensor);
                return; // Only the Core/Backend response may transition to ACTIVE.
            }
            stage = UiSessionPolicy.Stage.ACTIVE; // DEMO injected server approval only
            show(Screen.MINING);
        });
        click(R.id.btnGpsCancel, this::requestCancel);
    }

    private void bindMining() {
        setText(R.id.txtMiningSensor, selectedSensor + " · 세션 시작 시 고정된 곡괭이");
        visibility(R.id.btnDemoHit, integrations == null);
        visibility(R.id.btnDemoPause, integrations == null);
        updateMining();
        click(R.id.btnDemoHit, () -> {
            if (!UiSessionPolicy.canMine(stage, gpsQualityOk)) {
                msg("데모: GPS 품질 정지 중 타격·인정시간 증가 없음"); return;
            }
            // Fake Core event explicitly for layout testing. NOT actual damage calculation.
            demoHp = Math.max(0, demoHp - 10);
            animateEggImpact();
            if (demoHp == 0) {
                stage = UiSessionPolicy.Stage.HP_ZERO_VERIFYING;
                knownNotStored = true;
                show(Screen.VERIFY);
            } else updateMining();
        });
        click(R.id.btnDemoPause, () -> { gpsQualityOk = !gpsQualityOk; updateMining(); });
        click(R.id.btnMiningCancel, this::requestCancel);
    }

    private void updateMining() {
        setText(R.id.txtHp, integrations != null && !hasCoreMiningState ?
                "HP · Core 데이터 수신 대기" : "HP " + demoHp + " / " + maxHp);
        ProgressBar progress = findViewById(R.id.progressHp);
        if (progress != null) {
            progress.setMax(maxHp);
            progress.setProgress(integrations != null && !hasCoreMiningState ? 0 : demoHp);
        }
        ImageView egg = findViewById(R.id.imgEgg);
        if (egg != null) {
            int eggId = demoHp == 0 ? R.drawable.egg_3 :
                    demoHp * 3 <= maxHp ? R.drawable.egg_2 : demoHp * 3 <= maxHp * 2 ? R.drawable.egg_1 : R.drawable.egg_0;
            egg.setImageResource(eggId);
        }
        setText(R.id.txtGpsBle, integrations != null ? "Core 위치·BLE 상태 수신 대기" :
                gpsQualityOk ? "GPS 정상 (데모) · BLE 스캔 진행 (시뮬레이션)" :
                "GPS 위치 정확도 확인 중 · 채굴 일시정지");
        setText(R.id.txtEvidence, integrations != null ? "Core 관측·파싱·측정 유효성 수신 대기" :
                "대상 광고: 미관측 · 파싱: 미수행 · 측정: 미확인 · 추가 타격: 없음");
        setText(R.id.txtActiveTimer, integrations != null ? "ACTIVE 활동 남은 시간 · Core 연결 전" :
                "ACTIVE 최대 300초 · 서버 기준 시각은 연결 전");
        setText(R.id.txtResearchSummary, integrations != null ? "연구실 전송 상태 조회 중" :
                "연구실 업로드: 실제 전송 없음 (UI 데모)");
        Button hit = findViewById(R.id.btnDemoHit);
        if (hit != null) hit.setEnabled(gpsQualityOk);
    }

    private void bindVerify() {
        // UI demo shortcut only. A live lookup must keep the server stage as it is.
        if (integrations == null &&
                (stage == UiSessionPolicy.Stage.ACTIVE || stage == UiSessionPolicy.Stage.GPS_PENDING)) {
            stage = UiSessionPolicy.Stage.HP_ZERO_VERIFYING;
        }
        Spinner choices = findViewById(R.id.spinnerDemoStages);
        if (choices != null) {
            String[] labels = new String[DEMO_STAGES.length];
            for (int i = 0; i < DEMO_STAGES.length; i++) {
                labels[i] = UiSessionPolicy.heading(DEMO_STAGES[i]) + " [DEMO]";
            }
            ArrayAdapter<String> adapter = new ArrayAdapter<>(this,
                    android.R.layout.simple_spinner_item, labels);
            adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
            choices.setAdapter(adapter);
            int initial = 0;
            for (int i = 0; i < DEMO_STAGES.length; i++) {
                if (DEMO_STAGES[i] == stage) { initial = i; break; }
            }
            isRenderingDemoSpinner = true;
            choices.setSelection(initial, false);
            choices.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
                @Override public void onItemSelected(AdapterView<?> parent, View view, int pos, long id) {
                    if (isRenderingDemoSpinner) { isRenderingDemoSpinner = false; return; }
                    if (integrations != null) return; // Scenario control only in UI-only demo.
                    stage = DEMO_STAGES[pos];
                    // In RECEIVING the storedAt is absent. Beyond that, cancellation is forbidden.
                    knownNotStored = stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING ||
                            stage == UiSessionPolicy.Stage.SUBMISSION_GRACE ||
                            stage == UiSessionPolicy.Stage.RECEIVING;
                    hasTimelyPersistedProof = true; // scenario toggle: Core would provide proof readiness.
                    if (UiSessionPolicy.isTerminal(stage) && stage != UiSessionPolicy.Stage.COMPLETED) {
                        lastReasonCode = stage == UiSessionPolicy.Stage.EXPIRED ?
                                "SUBMISSION_DEADLINE_EXPIRED" :
                                stage == UiSessionPolicy.Stage.CANCELLED ? "USER_CANCELLED" :
                                        "OBSERVATION_EVIDENCE_INCOMPLETE";
                        show(Screen.ENDED);
                    } else updateVerify();
                }
                @Override public void onNothingSelected(AdapterView<?> parent) { }
            });
        }
        updateVerify();
        click(R.id.btnSubmitProof, () -> dispatch(UiIntegrationContract.Event.SUBMIT_ORIGINAL_PROOF, activeSessionId == null ? "" : activeSessionId));
        click(R.id.btnRefresh, () -> dispatch(UiIntegrationContract.Event.REFRESH_ORIGINAL_SESSION, activeSessionId == null ? "" : activeSessionId));
        click(R.id.btnCancelVerify, this::requestCancel);
        click(R.id.btnDemoCompleted, () -> {
            if (integrations != null) return;
            stage = UiSessionPolicy.Stage.COMPLETED; // Explicit mock Backend response
            show(Screen.REWARD);
        });
        click(R.id.btnDemoFailed, () -> {
            if (integrations != null) return;
            stage = UiSessionPolicy.Stage.FAILED; // Explicit mock Backend response
            lastReasonCode = "OBSERVATION_EVIDENCE_INCOMPLETE";
            knownNotStored = false;
            show(Screen.ENDED);
        });
    }

    private void updateVerify() {
        boolean lookup = integrations != null && UiSessionPolicy.needsLookupScreen(stage, liveFieldSession);
        setText(R.id.txtVerifyHeading, lookup ? UiSessionPolicy.lookupHeading() : UiSessionPolicy.heading(stage));
        setText(R.id.txtVerifyStatus, integrations == null ?
                "현재 UI 시나리오: " + stage + " · 실제 서버 조회 아님" :
                "현재 서버·Core 표시 상태: " + stage + (lookup ? " · 이 기기 현장 확인 없음" : ""));
        setText(R.id.txtVerifyGuidance, lookup ? UiSessionPolicy.lookupGuidance() : UiSessionPolicy.guidance(stage));
        boolean cancel = UiSessionPolicy.canRequestCancel(stage, knownNotStored);
        boolean submit = UiSessionPolicy.canSubmitOriginal(stage, hasTimelyPersistedProof);
        visibility(R.id.btnCancelVerify, cancel);
        visibility(R.id.btnSubmitProof, submit);
        Button submitButton = findViewById(R.id.btnSubmitProof);
        if (submitButton != null) {
            submitButton.setEnabled(submit);
            submitButton.setText(integrations == null ? "데모: 기존 정시 완료 근거 제출" :
                    "보존된 정시 완료 근거 제출·복구");
        }
        Button cancelButton = findViewById(R.id.btnCancelVerify);
        if (cancelButton != null) cancelButton.setText(integrations == null ?
                "데모: 미션 취소 요청" : "미션 취소 요청");
        TextView timing = findViewById(R.id.txtVerifyDeadline);
        if (timing != null) {
            if (stage == UiSessionPolicy.Stage.SUBMISSION_GRACE)
                timing.setText("원본 최초 접수 기한: activeDeadlineAt + 600초 · 서버 기준 (데모)");
            else if (stage == UiSessionPolicy.Stage.RECEIVING)
                timing.setText("RECEIVING=processingPhase · receivedAt 존재, storedAt 미발생 (데모)");
            else if (stage == UiSessionPolicy.Stage.EXPIRED)
                timing.setText("제출 유예 만료에는 GPS 인증 만료 5분 제한을 새로 적용하지 않습니다.");
            else timing.setText("완료 근거 저장과 Research Mobile 업로드는 서로 다른 경로입니다.");
        }
        visibility(R.id.btnDemoCompleted, integrations == null && !UiSessionPolicy.isTerminal(stage));
        visibility(R.id.btnDemoFailed, integrations == null && !UiSessionPolicy.isTerminal(stage));
        visibility(R.id.spinnerDemoStages, integrations == null);
        visibility(R.id.txtDemoScenario, integrations == null);
    }

    private void bindReward() {
        // Only an explicit mock COMPLETED event may enter this preview screen.
        if (!UiSessionPolicy.shouldDisplayReward(stage)) {
            show(Screen.VERIFY);
            return;
        }
        ImageView artwork = findViewById(R.id.imgRewardMonster);
        if (integrations == null) {
            if (artwork != null) artwork.setVisibility(View.VISIBLE);
            setText(R.id.txtRewardMonster, "빙화리 · EPIC · ICE (데모 확정 응답)");
            setText(R.id.txtRewardNew, "NEW · 새로운 도감 발견 (데모)");
            setText(R.id.txtRewardField, "FIELD_GAP +250 재화 · 예시");
            setText(R.id.txtRewardCollection, "COLLECTION_SUCCESS +50 재화 · 예시");
            setText(R.id.txtRewardTotal, "총 획득 +300 · 확정 잔액 1,200 (데모)");
            setText(R.id.txtRewardTimes, "completedAt 14:10 · cooldownUntil 20:10 (데모)");
        } else if (committedReward != null) {
            // Artwork intentionally hidden until speciesId/slotId mapping is confirmed.
            if (artwork != null) artwork.setVisibility(View.GONE);
            UiIntegrationContract.RewardSummary r = committedReward;
            setText(R.id.txtRewardMonster, r.displayName + " · " + r.grade + " · " + r.element);
            setText(R.id.txtRewardNew, r.newDiscovery ? "NEW · 새로운 도감 발견" : "기존 발견 몬스터");
            setText(R.id.txtRewardField, "FIELD_GAP +" + CoinFormat.coinsFromUnits(r.fieldGapBonusUnits));
            setText(R.id.txtRewardCollection, "COLLECTION_SUCCESS +" + CoinFormat.coinsFromUnits(r.collectionBonusUnits));
            setText(R.id.txtRewardTotal, "총 획득 +" + CoinFormat.coinsFromUnits(r.fieldGapBonusUnits + r.collectionBonusUnits)
                    + (r.balanceConfirmed
                        ? " · 확정 잔액 " + CoinFormat.coinsFromUnits(r.committedBalanceUnits)
                        : " · 잔액 미확인(조회 실패) · 상점에서 다시 확인하세요"));
            setText(R.id.txtRewardTimes, "completedAt " + r.completedAt + " · cooldownUntil " + r.cooldownUntil);
        }
        click(R.id.btnRewardCollection, () -> show(Screen.COLLECTION));
        click(R.id.btnRewardMissions, () -> show(Screen.MISSIONS));
        String animationKey = activeSessionId == null ? "DEMO_SESSION" : activeSessionId;
        if (!animationKey.equals(rewardAnimatedSessionId)) {
            rewardAnimatedSessionId = animationKey;
            animateRewardReveal();
        }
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
                            UiIntegrationContract.LoadState.LOADING, "보관함 개체를 불러오고 있습니다.");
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
                            UiIntegrationContract.LoadState.LOADING, "도감 공개 상태를 불러오고 있습니다.");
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
                "기본 도감 2/9 · 숨겨진 몬스터 0/3 (시안)");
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
            msg("미발견 몬스터의 이름·속성·생산률은 공개하지 않습니다.");
            return;
        }
        String name = inventoryTab ? new String[]{"빙화리", "돌콩이", "불씨콩"}[i] :
                (i == 1 ? "빙화리" : "돌콩이");
        boolean epic = name.equals("빙화리");
        String detail = name + (epic ? " · EPIC · ICE" : " · NORMAL · EARTH") +
                "\n생산률: 시간당 " + (epic ? "108" : "36") + "재화" +
                (inventoryTab ? "\n실제 개체: 데모 #" + (i + 1) :
                        "\n발견 후 현재 보유량이 0이어도 공개 기록은 유지됩니다.");
        AlertDialog.Builder dialog = new AlertDialog.Builder(this)
                .setTitle("몬스터 상세 · 데모").setMessage(detail).setNegativeButton("닫기", null);
        if (inventoryTab) {
            dialog.setPositiveButton("방출 요청", (d, w) -> {
                new AlertDialog.Builder(this).setTitle("몬스터 방출 확인 · 데모")
                        .setMessage(name + " 개체 #" + (i + 1) + "을 방출하시겠습니까?" +
                                "\n판매 보상은 없으며 도감 발견 기록은 유지됩니다. " +
                                "실제 방출은 서버 instanceId와 승인 응답이 필요합니다.")
                        .setNegativeButton("취소", null)
                        .setPositiveButton("연동 전 · 요청 미전송", (x, y) ->
                                dispatch(UiIntegrationContract.Event.RELEASE_INSTANCE, "DEMO_INSTANCE_NOT_REAL"))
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
            msg("미발견 몬스터의 이름·속성·생산률은 공개하지 않습니다.");
            return;
        }
        String detail = slot.displayName + " · " + slot.grade + " · " + slot.element +
                "\n생산률: 시간당 " + productionPerHour(slot.productionRateUnitsPerMs) + " 재화" +
                "\n현재 보유: " + slot.ownedCount + "\n발견 기록은 보유량이 0이어도 유지됩니다.";
        new AlertDialog.Builder(this).setTitle("몬스터 도감 상세").setMessage(detail)
                .setPositiveButton("확인", null).show();
    }

    private void openLiveInstance(UiIntegrationContract.MonsterInstance instance) {
        String detail = instance.displayName + " · " + instance.grade + " · " + instance.element +
                "\n생산률: 시간당 " + productionPerHour(instance.productionRateUnitsPerMs) + " 재화" +
                "\n개체 ID: " + instance.instanceId +
                (instance.reserved ? "\n진행 세션에 예약되어 방출할 수 없습니다." : "");
        AlertDialog.Builder dialog = new AlertDialog.Builder(this).setTitle("보관함 개체 상세")
                .setMessage(detail).setNegativeButton("닫기", null);
        if (!instance.reserved) {
            dialog.setPositiveButton("방출 요청", (d, w) -> confirmLiveRelease(instance));
        }
        dialog.show();
    }

    private void confirmLiveRelease(UiIntegrationContract.MonsterInstance instance) {
        new AlertDialog.Builder(this).setTitle("몬스터 방출 확인")
                .setMessage(instance.displayName + " 개체를 방출하시겠습니까?\n판매 보상은 없고 도감 발견 기록은 유지됩니다.")
                .setNegativeButton("취소", null)
                .setPositiveButton("방출 요청", (d, w) ->
                        dispatch(UiIntegrationContract.Event.RELEASE_INSTANCE, instance.instanceId))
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
        if (integrations != null) {
            setText(R.id.txtShopBalance, liveWallet == null ? "서버 확정 잔액 · 조회 중" :
                    "서버 확정 잔액 · " + CoinFormat.coinsFromUnits(liveWallet.balanceUnits) + " 재화");
            setText(R.id.txtShopPending, liveWallet == null ? "미정산 예상 생산액 · 조회 중" :
                    "미정산 예상 생산액 · " + CoinFormat.coinsFromUnits(liveWallet.estimatedPendingUnits) + " 재화");
            setText(R.id.txtShopSettledAt, liveWallet == null ? "마지막 정산 · 조회 중" :
                    "마지막 정산 · " + liveWallet.lastSettledAt);
            setText(R.id.txtShopPickaxe, livePickaxe == null ? "곡괭이 · 조회 중" :
                    "현재 곡괭이 Lv." + livePickaxe.level + " · BLE 추가 피해 " + livePickaxe.bonusHitDamage + " HP");
            setText(R.id.txtShopNext, livePickaxe == null ? "다음 강화 정보 조회 중" :
                    livePickaxe.nextUpgradeCostUnits == null ? "최고 단계" : "다음 강화 · 서버 값 기준");
            setText(R.id.txtShopCost, livePickaxe == null ? "강화 비용 조회 중" :
                    livePickaxe.nextUpgradeCostUnits == null ? "강화 불가 · 최고 단계" :
                    "강화 비용 " + CoinFormat.coinsFromUnits(livePickaxe.nextUpgradeCostUnits) + " 재화");
            Button settle = findViewById(R.id.btnSettle);
            Button upgrade = findViewById(R.id.btnUpgrade);
            if (settle != null) settle.setEnabled(liveWallet != null && !settlementPending);
            if (upgrade != null) upgrade.setEnabled(livePickaxe != null &&
                    livePickaxe.nextUpgradeCostUnits != null && !upgradePending);
            if (settle != null) settle.setText(settlementPending ? "정산 요청 처리 중" : "생산 재화 수령·정산");
            if (upgrade != null) upgrade.setText(upgradePending ? "강화 요청 처리 중" :
                    livePickaxe != null && livePickaxe.nextUpgradeCostUnits == null ? "최고 단계" : "곡괭이 강화 요청");
            ImageView pickaxe = findViewById(R.id.imgShopPickaxe);
            if (pickaxe != null && livePickaxe != null) {
                pickaxe.setImageResource(pickaxeDrawable(livePickaxe.level));
            }
            if (liveWallet == null) dispatch(UiIntegrationContract.Event.LOAD_WALLET, "");
            if (livePickaxe == null) dispatch(UiIntegrationContract.Event.LOAD_PICKAXE, "");
        } else {
        setText(R.id.txtShopBalance, "서버 확정 잔액 · 1,200 재화 (데모)");
        setText(R.id.txtShopPending, "미정산 예상 생산액 · 73 재화 (데모)");
        setText(R.id.txtShopSettledAt, "마지막 정산 · 11/25 13:00 (예시)");
        setText(R.id.txtShopPickaxe, "현재 곡괭이 Lv.2 · BLE 추가 타격 4 HP (예시)");
        setText(R.id.txtShopNext, "다음 단계 Lv.3 · 추가 타격 5 HP");
        setText(R.id.txtShopCost, "다음 강화 비용 · 12,000 재화 (서버 응답 필요)");
        }
        click(R.id.btnSettle, () -> {
            if (integrations != null) {
                settlementPending = true;
                bindShop();
            }
            dispatch(UiIntegrationContract.Event.SETTLE_PRODUCTION, "");
        });
        click(R.id.btnUpgrade, () -> {
            if (integrations != null) {
                upgradePending = true;
                bindShop();
            }
            dispatch(UiIntegrationContract.Event.UPGRADE_PICKAXE, "");
        });
    }

    private void bindEnded() {
        setText(R.id.txtEndedHeading, UiSessionPolicy.heading(stage));
        setText(R.id.txtEndedStage, stage.name());
        setText(R.id.txtEndedReason, UiSessionPolicy.reasonLabel(lastReasonCode));
        setText(R.id.txtEndedGuidance, UiSessionPolicy.endedGuidance(stage, lastReasonCode));
        visibility(R.id.btnEndedRefresh, integrations != null && activeSessionId != null);
        click(R.id.btnEndedRefresh, () -> dispatch(
                UiIntegrationContract.Event.REFRESH_ORIGINAL_SESSION,
                activeSessionId == null ? "" : activeSessionId));
        click(R.id.btnEndedMissions, () -> show(Screen.MISSIONS));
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
            icon.setContentDescription(loadState.name());
        }
        setText(R.id.txtStateTitle, loading ? "데이터를 불러오는 중" :
                loadState == UiIntegrationContract.LoadState.EMPTY ? "표시할 내용이 없습니다" :
                        "데이터를 불러오지 못했습니다");
        setText(R.id.txtStateMessage, message == null || message.isEmpty() ?
                "서버 확정 상태를 확인해 주세요." : message);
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
                dispatch(UiIntegrationContract.Event.LOAD_WALLET, "");
                break;
            case PICKAXE:
                dispatch(UiIntegrationContract.Event.LOAD_PICKAXE, "");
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
    }

    private void animateEggImpact() {
        ImageView egg = findViewById(R.id.imgEgg);
        if (egg == null) return;
        ObjectAnimator left = ObjectAnimator.ofFloat(egg, View.TRANSLATION_X, 0f, -dp(8), dp(8), 0f);
        ObjectAnimator scaleX = ObjectAnimator.ofFloat(egg, View.SCALE_X, 1f, .94f, 1f);
        ObjectAnimator scaleY = ObjectAnimator.ofFloat(egg, View.SCALE_Y, 1f, .94f, 1f);
        AnimatorSet set = new AnimatorSet();
        set.playTogether(left, scaleX, scaleY);
        set.setDuration(260L);
        set.start();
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
        if ("INSUFFICIENT_BALANCE".equals(code)) return "재화가 부족합니다. 서버 잔액을 다시 확인해 주세요.";
        if ("LEVEL_CONFLICT".equals(code)) return "곡괭이 단계가 변경되었습니다. 최신 상태를 다시 불러옵니다.";
        if ("MAX_LEVEL".equals(code)) return "이미 최고 단계입니다.";
        if ("INSTANCE_RESERVED".equals(code)) return "진행 세션에 예약된 개체는 방출할 수 없습니다.";
        return "서버 처리를 완료하지 못했습니다. 최신 상태를 다시 확인해 주세요.";
    }

    private String yesNo(boolean value) { return value ? "확인" : "미확인"; }

    private void requestCancel() {
        if (!UiSessionPolicy.canRequestCancel(stage, knownNotStored)) {
            msg("완료 근거 전체 영속 저장 후에는 취소할 수 없습니다.");
            return;
        }
        new AlertDialog.Builder(this).setTitle("미션 취소 요청")
                .setMessage("서버에서 취소가 확정되면 몬스터와 미션 보상은 지급되지 않습니다. " +
                        "서버 확정 전에는 예약 슬롯이나 세션을 해제한 것으로 표시하지 않습니다.")
                .setNegativeButton("계속 진행", null)
                .setPositiveButton("취소 요청", (d, w) -> {
                    if (integrations == null) {
                        new AlertDialog.Builder(this).setTitle("데모 종료")
                                .setMessage("실제 취소 API 호출 없음. 데모 화면만 미션 목록으로 돌아갑니다.")
                                .setPositiveButton("확인", (a, b) -> show(Screen.MISSIONS)).show();
                    } else {
                        dispatch(UiIntegrationContract.Event.CANCEL_ORIGINAL_SESSION, activeSessionId == null ? "" : activeSessionId);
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
                (screen == Screen.VERIFY && stage == UiSessionPolicy.Stage.HP_ZERO_VERIFYING)) {
            requestCancel();
            return;
        }
        if (screen == Screen.VERIFY && !UiSessionPolicy.isTerminal(stage)) {
            msg("원세션이 처리 중입니다. 상태 조회 후 화면을 이동하세요.");
            return;
        }
        if (screen == Screen.DETAIL) { show(Screen.MISSIONS); return; }
        if (screen != Screen.MISSIONS) { show(Screen.MISSIONS); return; }
        super.onBackPressed();
    }
}
