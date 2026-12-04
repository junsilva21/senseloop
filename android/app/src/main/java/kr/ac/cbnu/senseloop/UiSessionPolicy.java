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

    public static boolean isTerminal(Stage s) {
        return s == Stage.COMPLETED || s == Stage.FAILED || s == Stage.CANCELLED || s == Stage.EXPIRED;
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

    public static String lookupHeading() { return "진행 중이던 미션 상태 확인"; }

    public static String lookupGuidance() {
        return "이 기기에서는 현장 확인이 이어지지 않습니다. 앱을 다시 실행해도 채굴을 자동으로 다시 시작하지 않습니다. "
                + "서버 상태를 조회하세요. 이 기기에 정시 완료 근거가 보존돼 있으면 같은 근거만 다시 제출합니다.";
    }

    public static String reasonLabel(String reasonCode) {
        if (reasonCode == null || reasonCode.isEmpty()) return "서버 종료 사유 확인 완료";
        switch (reasonCode) {
            case "GPS_EXPIRED": return "GPS 방문 인증 기한 만료";
            case "OUT_OF_RANGE": return "인정 범위 밖으로 이동";
            case "BLUETOOTH_OFF": return "Bluetooth 사용 중지";
            case "OBSERVATION_EVIDENCE_INCOMPLETE": return "현장 관측 근거 부족";
            case "USER_CANCELLED": return "사용자 취소 확정";
            case "SAFETY_CANCELLED": return "안전 제한에 따른 취소";
            case "SUBMISSION_DEADLINE_EXPIRED": return "완료 근거 최초 접수 기한 만료";
            default: return "서버 종료 사유: " + reasonCode;
        }
    }

    public static String endedGuidance(Stage s, String reasonCode) {
        if ("GPS_EXPIRED".equals(reasonCode)) {
            return "GPS 인증 기한 만료에만 서버의 5분 재참여 제한을 표시합니다. 부화와 보상은 없습니다.";
        }
        if (s == Stage.CANCELLED) {
            return "서버가 취소를 확정했습니다. 저장된 기존 결과를 소급 취소하지 않으며 새 보상은 없습니다.";
        }
        if (s == Stage.EXPIRED) {
            return "완료 근거가 최초 접수 기한 안에 확인되지 않았습니다. GPS 만료 제한과는 별개입니다.";
        }
        return "서버가 실패를 확정했습니다. 사유를 확인한 뒤 미션 목록에서 참여 가능 여부를 다시 조회하세요.";
    }

    public static String heading(Stage s) {
        switch (s) {
            case GPS_PENDING: return "GPS 방문 인증 중";
            case ACTIVE: return "에그 채굴 진행 중";
            case HP_ZERO_VERIFYING: return "현장 검증 확인 중";
            case EVIDENCE_SUBMITTING: return "현장 확인 완료 · 서버 접수 대기";
            case SUBMISSION_GRACE: return "기존 완료 근거 제출 대기";
            case RECEIVING: return "서버 접수 완료 · 저장 처리 중";
            case COMPLETION_PENDING: return "완료 근거 검증 중";
            case OBSERVATION_RECONCILIATION_PENDING: return "현장 검증 자료 추가 확인 중";
            case REWARD_PENDING: return "보상 처리 중";
            case SUBMISSION_UNCONFIRMED: return "서버 접수 여부 확인 중";
            case COMPLETED: return "미션 완료";
            case FAILED: return "미션 실패";
            case CANCELLED: return "미션 취소";
            case EXPIRED: return "완료 근거 제출 기한 만료";
            default: return "상태 조회 중";
        }
    }

    public static String guidance(Stage s) {
        switch (s) {
            case HP_ZERO_VERIFYING: return "HP가 0이어도 아직 완료가 아닙니다. 같은 세션의 현장 검증을 확인합니다.";
            case EVIDENCE_SUBMITTING: return "완료 근거를 이 기기에 저장했습니다. 서버 접수·검증·보상 결과를 기다립니다. 확정 전에는 몬스터를 표시하지 않습니다.";
            case SUBMISSION_GRACE: return "새 채굴·타격·스캔시간 누적 불가. 정시 보존한 기존 완료 근거만 제출할 수 있습니다.";
            case RECEIVING: return "최초 접수와 전체 영속 저장은 다릅니다. 제때 접수됐다면 저장 지연만으로 만료되지 않습니다.";
            case COMPLETION_PENDING: return "전체 영속 저장이 완료되어 취소할 수 없습니다. 서버 검증 결과를 조회하세요.";
            case OBSERVATION_RECONCILIATION_PENDING: return "현장 검증 자료를 추가로 확인하고 있습니다. 결과를 기다리거나 다시 조회하세요.";
            case REWARD_PENDING: return "검증을 마쳤으며 보상을 처리 중입니다. 확정 전에는 몬스터를 표시하지 않습니다.";
            case SUBMISSION_UNCONFIRMED: return "전송 응답이 없어 접수 여부가 불명확합니다. 원세션을 조회하고 동일한 근거만 복구합니다.";
            case COMPLETED: return "서버가 완료를 확정했습니다. 기존 결과만 조회할 수 있습니다.";
            case FAILED: return "서버가 실패를 확정했습니다. 부화나 보상 지급은 없습니다.";
            case CANCELLED: return "서버가 취소를 확정했습니다. 부화나 보상 지급은 없습니다.";
            case EXPIRED: return "완료 근거가 기한 내 처음 접수되지 않아 만료됐습니다. GPS 만료 5분 제한과 다릅니다.";
            case GPS_PENDING: return "서버 ACTIVE 승인 전에는 채굴하지 않습니다.";
            case ACTIVE: return "Android Core가 전달하는 GPS·BLE·HP 상태를 표시합니다.";
            default: return "";
        }
    }
}
