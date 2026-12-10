package com.senseloop.core.session;

/**
 * ACTIVE 중 대상 관측 한 건을 처리한 결과.
 * 관측 A에 붙일 근거(context)와, 이 관측으로 BLE 타격 연출을 재생하는지(hitDecision)를 함께 담는다.
 * 타격 연출은 피해를 주지 않는다(Backend API v1.3 §6).
 */
public final class ObservationOutcome {

    /** 타격 연출 판정 결과. 이름은 예전 추가 타격 판정과 같지만, 지금은 연출 여부만 뜻한다. */
    public enum HitDecision {
        /** 연출을 재생한다. HP는 바뀌지 않는다. */
        ACCEPTED,
        /** 대상 관측은 했지만 구조 파싱에 실패했다. TARGET_OBSERVED만으로는 연출이 없다. */
        NOT_PARSED,
        /** ACTIVE 일반 유효 구간이 아니다(GPS 품질 정지, 기기 조건, 활동 정지 뒤, 300초 뒤). 예약·소급하지 않는다. */
        NOT_QUALIFIED,
        /** HP가 이미 0이다. 연출은 HP가 양수일 때만 재생한다(API §6). */
        HP_ZERO,
        /** 마지막 연출보다 이른 스캔 시각이다(늦게 처리된 광고). */
        OUT_OF_ORDER,
        /** 마지막 연출과의 실제 간격이 minBleAnimationIntervalMs(5.000초) 미만이다. */
        TOO_SOON,
        /** 다른 부팅이거나 기준점보다 이른 시각이라 오프셋을 정할 수 없다. 관측 기록도 남기지 않았다. */
        TIME_UNAVAILABLE
    }

    private final String eventId;
    private final ObservationContext context;
    private final HitDecision hitDecision;
    private final StrikeCue strikeCue;

    ObservationOutcome(String eventId, ObservationContext context, HitDecision hitDecision, StrikeCue strikeCue) {
        this.eventId = eventId;
        this.context = context;
        this.hitDecision = hitDecision;
        this.strikeCue = strikeCue;
    }

    public String getEventId() { return eventId; }

    /** 관측 A에 붙일 근거. TIME_UNAVAILABLE이면 null. */
    public ObservationContext getContext() { return context; }

    public HitDecision getHitDecision() { return hitDecision; }

    /** 재생할 타격 연출. ACCEPTED가 아니면 null. */
    public StrikeCue getStrikeCue() { return strikeCue; }

    public boolean isHitAccepted() { return hitDecision == HitDecision.ACCEPTED; }
}
