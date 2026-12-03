package com.senseloop.core.session;

/**
 * 한 시점에서 본 채굴·완료 판정 결과 (F3 FR-56~60, 표3B).
 *
 * 화면에 보여 줄 때 주의할 점: totals의 negative 값과 NEGATIVE_COMPLETE 조건은 플레이어에게 공개하지 않는다(OP-12, FR-56 3항).
 * 화면은 state와 HP, 일반 진행 정보만 쓴다.
 */
public final class MiningEvaluation {

    /** Core가 보는 로컬 진행 상태. 서버 논리 상태(SessionView.status)와 다르며, 서버 판정이 항상 우선이다. */
    public enum State {
        /** HP > 0, 활동 중. */
        MINING,
        /** HP 0이지만 완료 조건이 아직 성립하지 않았다. 같은 세션·HP 0·누적값을 유지하며 계속 확인한다(FR-56). */
        HP_ZERO_VERIFYING,
        /** ACTIVE 300초 안에 완료 조건이 성립했다. 새 활동은 이 시각에서 끝난다. 근거 영속 저장·제출은 6단계 몫이다. */
        CONDITION_MET,
        /** 조건 성립 전에 활동이 멈췄다(실제 이탈·권한·Bluetooth·스캔·전경). 미완료 종료 후보다(FR-22·23). */
        STOPPED,
        /** 조건 없이 ACTIVE 300초가 지났다. 새 활동은 인정하지 않는다(FR-30). 서버는 SUBMISSION_GRACE를 거쳐 EXPIRED로 정리한다. */
        TIME_LIMIT_REACHED
    }

    private final State state;
    private final OutcomeClaim claim;
    private final Long conditionMetOffsetMs;
    private final long pointOffsetMs;
    private final HpState hp;
    private final ScanTotals totals;
    private final StopReason stopReason;
    private final Long stopOffsetMs;

    MiningEvaluation(State state, OutcomeClaim claim, Long conditionMetOffsetMs, long pointOffsetMs,
                     HpState hp, ScanTotals totals, StopReason stopReason, Long stopOffsetMs) {
        this.state = state;
        this.claim = claim;
        this.conditionMetOffsetMs = conditionMetOffsetMs;
        this.pointOffsetMs = pointOffsetMs;
        this.hp = hp;
        this.totals = totals;
        this.stopReason = stopReason;
        this.stopOffsetMs = stopOffsetMs;
    }

    public State getState() { return state; }

    /** CONDITION_MET일 때만 값이 있다. */
    public OutcomeClaim getClaim() { return claim; }

    /** 완료 조건이 처음 성립한 오프셋(API conditionMetOffsetMs). CONDITION_MET일 때만 값이 있다. */
    public Long getConditionMetOffsetMs() { return conditionMetOffsetMs; }

    /**
     * hp·totals를 계산한 시점. CONDITION_MET이면 조건 성립 시각에 고정하고, 그 밖에는 물은 시각이다.
     * 조건 성립 뒤에는 새 활동이 없으므로 값을 더 늘리지 않는다.
     */
    public long getPointOffsetMs() { return pointOffsetMs; }

    public HpState getHp() { return hp; }

    /** 두 누적시간. negative는 화면에 내보내지 않는다. */
    public ScanTotals getTotals() { return totals; }

    /** STOPPED일 때의 원인. 정지가 없었으면 null. */
    public StopReason getStopReason() { return stopReason; }
    public Long getStopOffsetMs() { return stopOffsetMs; }

    public boolean isConditionMet() { return state == State.CONDITION_MET; }
}
