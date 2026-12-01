package com.senseloop.core.session.store;

/** CompletionFreezer.freeze()의 결과. */
public final class FreezeResult {

    public enum Status {
        /** 정시 근거로 동결했다(또는 이미 동결돼 있었다). submissionJson을 그대로 제출한다. */
        FROZEN,
        /** 영속 저장을 마친 시각이 ACTIVE 300초를 넘었다. 정시 근거가 아니므로 제출하지 않는다(FR-63·66). */
        LATE,
        /** 완료 조건이 아직 성립하지 않았다. 아무것도 저장하지 않았다. */
        NOT_READY,
        /** 같은 부팅의 단조 시계로 ACTIVE 오프셋을 구할 수 없다(재부팅 등). 새 근거를 만들지 않는다(FR-29, API v1.3 §5). */
        CLOCK_UNAVAILABLE,
        /** 봉인본만 있고 영속 저장 완료 시각이 없다. 정시 근거로 제출하지 않는다(StoredCompletion.State.SEALED 설명). */
        PERSIST_INCOMPLETE
    }

    private final Status status;
    private final String submissionJson;
    private final Long evidencePersistedOffsetMs;

    FreezeResult(Status status, String submissionJson, Long evidencePersistedOffsetMs) {
        this.status = status;
        this.submissionJson = submissionJson;
        this.evidencePersistedOffsetMs = evidencePersistedOffsetMs;
    }

    public Status getStatus() { return status; }
    /** FROZEN일 때만 있다. POST /submissions 본문으로 이 문자열을 바이트 그대로 보낸다. */
    public String getSubmissionJson() { return submissionJson; }
    /** FROZEN·LATE일 때만 있다. */
    public Long getEvidencePersistedOffsetMs() { return evidencePersistedOffsetMs; }
    public boolean isSubmittable() { return status == Status.FROZEN; }
}
