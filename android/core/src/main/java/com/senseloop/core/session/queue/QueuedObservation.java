package com.senseloop.core.session.queue;

import com.senseloop.core.session.Phase;

/**
 * 관측 큐에 영속 저장한 관측 A 한 건 (F3 FR-92~95, Backend API v1.3 §5).
 *
 * 무엇인지: 서버로 보낼(또는 이미 보낸) 관측 사건 하나와 그 전송 상태다.
 * 왜 사건 JSON을 함께 저장하는지: 재전송은 "원 eventId·동일 본문"이어야 한다(§5). 그래서 처음 만든 문자열을
 *   저장해 두고, 몇 번을 다시 보내도 그 문자열을 그대로 쓴다.
 *
 * 상태
 * - PENDING: 아직 저장 확인을 받지 못했다. 자동 전송 대상이다.
 * - CONFIRMED: 서버가 STORED 또는 REPLAYED로 답했다. 저장 확인이다(§5 "Core의 큐 처리").
 * - REJECTED / CONFLICT: 서버가 확정 거절했거나 같은 키에 다른 내용이 있다. 그 원키의 자동 재전송을 끝내고
 *   원본·사유를 보존한다. 새 eventId로 바꿔 다시 보내지 않는다(§5).
 * - INVALID: 사건 하나만 담은 요청도 422(요청 형식 오류)를 받았다. 같은 본문을 다시 보내도 결과가 같으므로
 *   자동 재전송을 끝낸다(Core 결정, 자료에는 없음).
 * - EXPIRED: 원관측 시각부터 7일이 지났다. 자동 송신을 멈춘다(§5, 정확 경계 7일은 아직 보낼 수 있다).
 *
 * 이 객체는 값을 바꿀 수 없다. 상태가 바뀌면 with…() 메서드로 새 객체를 만들어 저장소에 update한다.
 */
public final class QueuedObservation {

    public enum State {
        PENDING, CONFIRMED, REJECTED, CONFLICT, INVALID, EXPIRED;

        /** 자동 전송을 끝낸 상태인가. */
        public boolean isFinal() { return this != PENDING; }
    }

    private final String sessionId;
    private final String eventId;
    private final long seq;
    private final Phase phase;
    private final boolean activeQualifiedCandidate;
    private final long observedAtEpochMs;
    private final String eventJson;
    private final State state;
    private final int failedAttempts;
    private final String serverStatus;
    private final String reasonCode;
    private final String qualification;

    public QueuedObservation(String sessionId, String eventId, long seq, Phase phase,
                             boolean activeQualifiedCandidate, long observedAtEpochMs, String eventJson,
                             State state, int failedAttempts, String serverStatus, String reasonCode,
                             String qualification) {
        if (sessionId == null || sessionId.isEmpty()) throw new IllegalArgumentException("sessionId");
        if (eventId == null || eventId.isEmpty()) throw new IllegalArgumentException("eventId");
        if (phase == null || state == null) throw new IllegalArgumentException("phase·state");
        if (eventJson == null || eventJson.isEmpty()) throw new IllegalArgumentException("eventJson");
        if (failedAttempts < 0) throw new IllegalArgumentException("failedAttempts");
        if (phase != Phase.ACTIVE && activeQualifiedCandidate) {
            throw new IllegalArgumentException("GPS_PENDING 관측은 ACTIVE 적격 후보가 될 수 없다(FR-96)");
        }
        this.sessionId = sessionId;
        this.eventId = eventId;
        this.seq = seq;
        this.phase = phase;
        this.activeQualifiedCandidate = activeQualifiedCandidate;
        this.observedAtEpochMs = observedAtEpochMs;
        this.eventJson = eventJson;
        this.state = state;
        this.failedAttempts = failedAttempts;
        this.serverStatus = serverStatus;
        this.reasonCode = reasonCode;
        this.qualification = qualification;
    }

    QueuedObservation withFailure() {
        return new QueuedObservation(sessionId, eventId, seq, phase, activeQualifiedCandidate, observedAtEpochMs,
                eventJson, state, failedAttempts + 1, serverStatus, reasonCode, qualification);
    }

    QueuedObservation withFinal(State newState, String status, String reason, String qual) {
        return new QueuedObservation(sessionId, eventId, seq, phase, activeQualifiedCandidate, observedAtEpochMs,
                eventJson, newState, failedAttempts, status, reason, qual);
    }

    public String getSessionId() { return sessionId; }
    public String getEventId() { return eventId; }
    /** 큐에 들어온 순서. 배치 안의 순서와 재실행 뒤 순서를 정한다. */
    public long getSeq() { return seq; }
    public Phase getPhase() { return phase; }
    /** Core가 본 ACTIVE 적격 후보 여부(ObservationContext.isActiveQualifiedCandidate). 최종 자격은 서버가 정한다. */
    public boolean isActiveQualifiedCandidate() { return activeQualifiedCandidate; }
    /** 원관측 시각(phaseAnchorAt + offsetMs, epoch ms). 7일 보존 기준이다. */
    public long getObservedAtEpochMs() { return observedAtEpochMs; }
    /** 처음 한 번 만든 사건 JSON. 재전송 때도 이 문자열을 그대로 보낸다. */
    public String getEventJson() { return eventJson; }
    public State getState() { return state; }
    /** 저장 불명(통신 실패·응답 유실·5xx 등)으로 끝난 시도 횟수. 재시도 간격을 정한다. */
    public int getFailedAttempts() { return failedAttempts; }
    /** 서버가 준 results[].status(STORED·REPLAYED·REJECTED·CONFLICT). 아직 없으면 null. */
    public String getServerStatus() { return serverStatus; }
    /** 서버 results[].reasonCode, 또는 INVALID일 때 Core가 남긴 사유. */
    public String getReasonCode() { return reasonCode; }
    /** 서버 results[].qualification(PRE_ACTIVE_GHOST_EXCLUSION·ACTIVE_QUALIFIED·SESSION_ONLY·UNQUALIFIED). */
    public String getQualification() { return qualification; }
}
