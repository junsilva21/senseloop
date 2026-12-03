package com.senseloop.core.session;

/**
 * 완료 근거의 단말 주장 (Backend API v1.3 §6 outcomeClaim).
 * 최종 판정은 서버가 한다. 이 값은 Core가 조건 성립을 확인했다는 주장일 뿐이다.
 */
public enum OutcomeClaim {
    /** ACTIVE 적격 대상 관측 + 일반 유효 30초 + HP 0 (F3 FR-57). */
    OBSERVED_COMPLETE,
    /** 세션 전체 미관측 + 일반 30초 + 엄격 미관측 누적 + HP 0 (F3 FR-58). 조건 수치는 플레이어에게 공개하지 않는다. */
    NEGATIVE_COMPLETE
}
