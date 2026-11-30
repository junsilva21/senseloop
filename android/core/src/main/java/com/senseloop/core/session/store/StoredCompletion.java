package com.senseloop.core.session.store;

/**
 * 단말에 저장된 완료 근거 한 건 (F3 FR-63, 표3B "HP0→단말 증거 보존/제출 시도").
 *
 * 상태
 * - SEALED: 1단계(봉인본)만 저장됐다. 영속 저장을 마친 시각(evidencePersistedOffsetMs)을 아직 기록하지 못했다.
 *   이 상태로 남아 있으면 2단계 전에 앱이 끝난 것이다. 저장 완료 시각을 나중에 알아낼 방법이 없으므로
 *   정시 근거로 제출하지 않는다(FR-63 2항: 보존을 확인하지 못한 근거를 복구 보장으로 표시하지 않음).
 * - FROZEN: 2단계까지 끝났다. submissionJson이 서버로 보낼 최종 본문이며, 재제출 때도 이 문자열을 그대로 보낸다(§6).
 * - LATE: 영속 저장을 마친 시각이 ACTIVE 300초를 넘었다. 정시 근거가 아니므로 제출하지 않는다(FR-63·66).
 *   감사용으로 봉인본과 그 시각만 남긴다.
 */
public final class StoredCompletion {

    public enum State { SEALED, FROZEN, LATE }

    private final String sessionId;
    private final State state;
    private final String sealedJson;
    private final String submissionJson;
    private final Long evidencePersistedOffsetMs;

    public StoredCompletion(String sessionId, State state, String sealedJson, String submissionJson,
                            Long evidencePersistedOffsetMs) {
        if (sessionId == null || sessionId.isEmpty()) throw new IllegalArgumentException("sessionId");
        if (state == null || sealedJson == null) throw new IllegalArgumentException("state·sealedJson");
        if ((state == State.FROZEN) != (submissionJson != null)) {
            throw new IllegalArgumentException("submissionJson은 FROZEN일 때만 있다");
        }
        if ((state == State.SEALED) != (evidencePersistedOffsetMs == null)) {
            throw new IllegalArgumentException("evidencePersistedOffsetMs는 SEALED가 아닐 때만 있다");
        }
        this.sessionId = sessionId;
        this.state = state;
        this.sealedJson = sealedJson;
        this.submissionJson = submissionJson;
        this.evidencePersistedOffsetMs = evidencePersistedOffsetMs;
    }

    public String getSessionId() { return sessionId; }
    public State getState() { return state; }
    /** 1단계 봉인본(evidencePersistedOffsetMs가 없는 JSON). 서버로 보내지 않는다. */
    public String getSealedJson() { return sealedJson; }
    /** 서버로 보낼 최종 본문. FROZEN일 때만 있다. */
    public String getSubmissionJson() { return submissionJson; }
    public Long getEvidencePersistedOffsetMs() { return evidencePersistedOffsetMs; }
}
