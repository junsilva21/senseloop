package kr.ac.cbnu.senseloop;

/**
 * UI-only presentation rules. The Backend and Android Core are authoritative.
 * The enum below describes UI presentations; RECEIVING is a processing phase,
 * NOT an independent Backend SessionView.status.
 */
public final class UiSessionPolicy {
    private UiSessionPolicy() { }

    public enum Stage {
        GPS_PENDING, ACTIVE, HP_ZERO_VERIFYING, EVIDENCE_SUBMITTING, SUBMISSION_GRACE,
        RECEIVING, COMPLETION_PENDING, OBSERVATION_RECONCILIATION_PENDING,
        REWARD_PENDING, SUBMISSION_UNCONFIRMED,
        COMPLETED, FAILED, CANCELLED, EXPIRED
    }

    /** An unknown store/receipt boundary must NEVER be treated as cancellable. */
    public static boolean canRequestCancel(Stage s, boolean provenNotStored) {
        if (!provenNotStored) return false;
        switch (s) {
            case GPS_PENDING:
            case ACTIVE:
            case HP_ZERO_VERIFYING:
            case SUBMISSION_GRACE:
            case RECEIVING: return true;
            default: return false;
        }
    }

    /** No fresh evidence is created here: Core must already possess a timely immutable proof. */
    public static boolean canSubmitOriginal(Stage s, boolean hasTimelyPersistedProof) {
        if (!hasTimelyPersistedProof) return false;
        return s == Stage.SUBMISSION_GRACE || s == Stage.SUBMISSION_UNCONFIRMED;
    }

    public static boolean canMine(Stage s, boolean gpsQualityOk) {
        return s == Stage.ACTIVE && gpsQualityOk;
    }

    public static boolean shouldDisplayReward(Stage s) { return s == Stage.COMPLETED; }

    public static boolean canRevealReward(Stage stage, String currentSessionId, String rewardSessionId) {
        return shouldDisplayReward(stage) && currentSessionId != null && currentSessionId.equals(rewardSessionId);
    }

    public static boolean isTerminal(Stage s) {
        return s == Stage.COMPLETED || s == Stage.FAILED || s == Stage.CANCELLED || s == Stage.EXPIRED;
    }

    public static boolean shouldShowEscape(Stage stage, boolean sawTaming) {
        return sawTaming && (stage == Stage.FAILED || stage == Stage.CANCELLED || stage == Stage.EXPIRED);
    }

    public static boolean prohibitsNewMission(Stage s) { return !isTerminal(s); }

    /** Process or Activity recreation never authorizes automatic mining. */
    public static boolean canAutoResumeMining(Stage s) { return false; }

    /**
     * Server still says GPS_PENDING/ACTIVE but this device has no live Core field session
     * (restore lookup, unsupported rule version, or field activity already ended).
     * Show a status lookup screen instead of the GPS or mining screen.
     */
    public static boolean needsLookupScreen(Stage s, boolean liveFieldSession) {
        return !liveFieldSession && (s == Stage.GPS_PENDING || s == Stage.ACTIVE);
    }

    public static int eggCracks(int remainingHp, int maxHp) {
        if (maxHp <= 0) return 0;
        if (remainingHp <= 0) return 3;
        long scaledHp = remainingHp * 3L;
        if (scaledHp <= maxHp) return 2;
        return scaledHp <= maxHp * 2L ? 1 : 0;
    }

    public static String lookupHeading() { return "지난 탐험 확인"; }

    public static String lookupGuidance() {
        return "지난 탐험의 결과가 남아 있는지 확인해 보세요.";
    }

    public static String endedGuidance(Stage stage, String reasonCode) {
        if ("GPS_EXPIRED".equals(reasonCode)) {
            return "제시간에 도착하지 못했어요. 잠시 후 다시 오거나 다른 장소를 골라 보세요.";
        }
        if ("OUT_OF_RANGE".equals(reasonCode)) {
            return "알이 있던 곳에서 너무 멀어졌어요. 다른 탐험을 시작해 볼까요?";
        }
        if ("BLUETOOTH_OFF".equals(reasonCode)) {
            return "탐험 도중 블루투스가 꺼졌어요. 다시 켜고 탐험해 주세요.";
        }
        if (stage == Stage.CANCELLED) {
            return "탐험을 그만뒀어요. 준비가 되면 다른 장소로 가 보세요.";
        }
        if (stage == Stage.EXPIRED) {
            return "시간이 지나 알을 부화시킬 수 없었어요. 다른 장소에서 다시 시작해 보세요.";
        }
        return "이번에는 알을 부화시키지 못했어요. 다른 장소에서 다시 도전해 보세요.";
    }

    public static String heading(Stage stage) {
        switch (stage) {
            case GPS_PENDING: return "알이 있는 곳으로";
            case ACTIVE: return "알을 발견했어요!";
            case HP_ZERO_VERIFYING: return "몬스터를 길들이는 중";
            case EVIDENCE_SUBMITTING: return "탐험 결과를 보내는 중";
            case SUBMISSION_GRACE: return "탐험 결과 보내기";
            case RECEIVING: return "탐험 결과를 받는 중";
            case COMPLETION_PENDING:
            case OBSERVATION_RECONCILIATION_PENDING: return "알이 깨어날 준비를 하고 있어요";
            case REWARD_PENDING:
            case COMPLETED: return "부화 결과를 불러오는 중";
            case SUBMISSION_UNCONFIRMED: return "탐험 결과 확인하기";
            case FAILED: return "이번 탐험이 끝났어요";
            case CANCELLED: return "탐험을 그만뒀어요";
            case EXPIRED: return "탐험 시간이 지났어요";
            default: return "탐험 확인 중";
        }
    }

    public static String guidance(Stage stage) {
        switch (stage) {
            case HP_ZERO_VERIFYING: return "몬스터가 경계를 풀고 있어요. 알을 발견한 곳에 조금 더 머물러 주세요.";
            case EVIDENCE_SUBMITTING: return "이곳에서 할 일은 끝났어요. 결과를 보내는 동안 잠시 기다려 주세요.";
            case SUBMISSION_GRACE: return "마친 탐험의 결과를 보내면 부화를 이어갈 수 있어요.";
            case RECEIVING: return "탐험 결과를 받고 있어요. 잠시만 기다려 주세요.";
            case COMPLETION_PENDING:
            case OBSERVATION_RECONCILIATION_PENDING: return "부화가 끝나면 어떤 몬스터를 만났는지 보여 드릴게요.";
            case REWARD_PENDING:
            case COMPLETED: return "잠시 후 알에서 깨어난 몬스터를 확인해 보세요.";
            case SUBMISSION_UNCONFIRMED: return "아직 결과를 확인하지 못했어요. 먼저 결과를 확인해 주세요.";
            case GPS_PENDING: return "장소에 도착하면 잠시 그 자리에 머물러 주세요.";
            case ACTIVE: return "알이 깨어날 때까지 이곳에 머물러 주세요.";
            default: return "";
        }
    }
}
