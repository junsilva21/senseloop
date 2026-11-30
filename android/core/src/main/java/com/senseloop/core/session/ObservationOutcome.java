package com.senseloop.core.session;

/**
 * ACTIVE 중 대상 관측 한 건을 처리한 결과.
 * 관측 A에 붙일 근거(context)와, 이 관측이 추가 타격으로 인정됐는지(hitDecision)를 함께 담는다.
 */
public final class ObservationOutcome {

    /** 추가 타격 판정 결과 (F3 FR-52~54). */
    public enum HitDecision {
        /** 인정. 시작 때 고정한 곡괭이 피해를 즉시 적용했다. */
        ACCEPTED,
        /** 대상 관측은 했지만 구조 파싱에 실패했다. TARGET_OBSERVED만으로는 타격이 없다(FR-52 2항). */
        NOT_PARSED,
        /** ACTIVE 일반 유효 구간이 아니다(GPS 품질 정지, 기기 조건, 활동 정지 뒤, 300초 뒤). 예약·소급하지 않는다(FR-53 2항). */
        NOT_QUALIFIED,
        /** HP가 이미 0이다. HP 0 뒤 파싱은 추가 피해가 아니다(FR-54 2항). */
        HP_ZERO,
        /** 마지막 인정 타격보다 이른 스캔 시각이다(늦게 처리된 광고). 인정 타격은 시간 순서를 지킨다. */
        OUT_OF_ORDER,
        /** 마지막 인정 타격과의 실제 간격이 5.000초 미만이다(FR-53 1항). */
        TOO_SOON,
        /** 다른 부팅이거나 기준점보다 이른 시각이라 오프셋을 정할 수 없다. 관측 기록도 남기지 않았다. */
        TIME_UNAVAILABLE
    }

    private final String eventId;
    private final ObservationContext context;
    private final HitDecision hitDecision;
    private final BonusHit bonusHit;

    ObservationOutcome(String eventId, ObservationContext context, HitDecision hitDecision, BonusHit bonusHit) {
        this.eventId = eventId;
        this.context = context;
        this.hitDecision = hitDecision;
        this.bonusHit = bonusHit;
    }

    public String getEventId() { return eventId; }

    /** 관측 A에 붙일 근거. TIME_UNAVAILABLE이면 null. */
    public ObservationContext getContext() { return context; }

    public HitDecision getHitDecision() { return hitDecision; }

    /** 인정된 타격. ACCEPTED가 아니면 null. */
    public BonusHit getBonusHit() { return bonusHit; }

    public boolean isHitAccepted() { return hitDecision == HitDecision.ACCEPTED; }
}
