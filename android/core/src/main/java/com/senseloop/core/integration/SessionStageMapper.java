package com.senseloop.core.integration;

import com.senseloop.core.integration.api.SessionViewDto;

/**
 * 서버 SessionView를 UI 단계와 저장 경계로 바꾼다.
 *
 * 무엇인지: status·processingPhase·reasonCode·receivedAt·storedAt을 보고 UI가 쓸 두 값을 정한다.
 *   - Stage: UI의 UiSessionPolicy.Stage와 이름이 같다(Android 어댑터가 이름으로 바꾼다). Core 모듈이 UI 코드에 의존하지 않게 따로 둔다.
 *   - Core 전용 단계 두 개는 서버 status가 아니다. 서버가 ACTIVE일 때 Core가 덧붙인다(CoreSessionController.present).
 *     HP_ZERO_VERIFYING: HP 0이지만 현장 조건이 아직 부족하다(공통 실루엣 연출).
 *     EVIDENCE_SUBMITTING: 현장 조건이 성립해 완료 근거를 이 기기에 저장했고, 서버 접수를 기다린다(실루엣 없음).
 *   - Storage: 완료 근거가 서버에 영속 저장됐는지. UNKNOWN이면 UI가 취소 버튼을 켜지 않는다(docs/ANDROID_UI_INTEGRATION.md 2절).
 * 근거: Backend API v1.3 §2(RECEIVING은 processingPhase, COMPLETION_PENDING의 OBSERVATION_RECONCILIATION_PENDING),
 *   §6(완료 근거 영속 저장 이후 취소는 409 COMPLETION_ALREADY_STORED).
 */
public final class SessionStageMapper {
    private SessionStageMapper() {}

    public enum Stage {
        GPS_PENDING, ACTIVE, HP_ZERO_VERIFYING, EVIDENCE_SUBMITTING, SUBMISSION_GRACE,
        RECEIVING, COMPLETION_PENDING, OBSERVATION_RECONCILIATION_PENDING,
        REWARD_PENDING, SUBMISSION_UNCONFIRMED,
        COMPLETED, FAILED, CANCELLED, EXPIRED
    }

    public enum Storage { UNKNOWN, CONFIRMED_NOT_STORED, CONFIRMED_STORED }

    public static final String RECONCILIATION_REASON = "OBSERVATION_RECONCILIATION_PENDING";

    /** 알 수 없는 status면 null(화면에 적용하지 않는다). */
    public static Stage stageOf(SessionViewDto v) {
        if (v == null || v.status == null) return null;
        Stage base;
        try {
            base = Stage.valueOf(v.status);
        } catch (IllegalArgumentException e) {
            return null;
        }
        if (base == Stage.RECEIVING || base == Stage.SUBMISSION_UNCONFIRMED
                || base == Stage.OBSERVATION_RECONCILIATION_PENDING
                || base == Stage.HP_ZERO_VERIFYING || base == Stage.EVIDENCE_SUBMITTING) {
            return null; // 이 다섯은 서버 status 값이 아니다(API §2)
        }
        if (base == Stage.COMPLETION_PENDING && RECONCILIATION_REASON.equals(v.reasonCode)) {
            return Stage.OBSERVATION_RECONCILIATION_PENDING;
        }
        if ("RECEIVING".equals(v.processingPhase) && isActivityOrGrace(base)) return Stage.RECEIVING;
        return base;
    }

    /**
     * @param submissionOutstanding Core가 완료 근거를 보냈는데 결과를 아직 모르면 true. 이때 서버 조회 값이 오래됐을 수 있어 UNKNOWN으로 둔다
     */
    public static Storage storageOf(SessionViewDto v, boolean submissionOutstanding) {
        Stage stage = stageOf(v);
        if (stage == null) return Storage.UNKNOWN;
        if (v.storedAt != null || stage == Stage.COMPLETION_PENDING || stage == Stage.OBSERVATION_RECONCILIATION_PENDING
                || stage == Stage.REWARD_PENDING || stage == Stage.COMPLETED) {
            return Storage.CONFIRMED_STORED;
        }
        if (submissionOutstanding) return Storage.UNKNOWN;
        boolean nothingReceived = v.receivedAt == null && v.processingPhase == null;
        if (isActivityOrGrace(stage) && nothingReceived) return Storage.CONFIRMED_NOT_STORED;
        return Storage.UNKNOWN;
    }

    public static boolean isTerminal(Stage s) {
        return s == Stage.COMPLETED || s == Stage.FAILED || s == Stage.CANCELLED || s == Stage.EXPIRED;
    }

    /**
     * 서버가 근거를 받아 처리하는 중인가(접수·검증·관측 대조·보상 대기).
     * 이 단계에서는 단말이 할 일이 없고, 서버가 다음 단계로 넘어갔는지 조회만 하면 된다.
     */
    public static boolean isServerProcessing(Stage s) {
        return s == Stage.RECEIVING || s == Stage.COMPLETION_PENDING
                || s == Stage.OBSERVATION_RECONCILIATION_PENDING || s == Stage.REWARD_PENDING;
    }

    /** 단말이 정시 근거를 제출해도 되는 서버 상태인가(아직 최초 수신 전). */
    public static boolean acceptsFirstSubmission(SessionViewDto v) {
        Stage s = stageOf(v);
        return s != null && v.receivedAt == null && v.processingPhase == null
                && (s == Stage.ACTIVE || s == Stage.HP_ZERO_VERIFYING || s == Stage.SUBMISSION_GRACE);
    }

    /** Whether a locally frozen body can be sent while the server has no saved completion. */
    public static boolean canRetryFrozenSubmission(SessionViewDto v) {
        return v != null && v.storedAt == null && (acceptsFirstSubmission(v)
                || (stageOf(v) == Stage.RECEIVING && v.receivedAt != null
                    && ("ACTIVE".equals(v.status) || "SUBMISSION_GRACE".equals(v.status))));
    }

    private static boolean isActivityOrGrace(Stage s) {
        return s == Stage.GPS_PENDING || s == Stage.ACTIVE || s == Stage.HP_ZERO_VERIFYING || s == Stage.SUBMISSION_GRACE;
    }
}
