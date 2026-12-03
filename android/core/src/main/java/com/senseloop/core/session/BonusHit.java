package com.senseloop.core.session;

/**
 * 인정된 추가 타격 하나 (Backend API v1.3 §6 bonusHits[]의 eventId·offsetMs).
 * 타격의 근거는 ACTIVE 적격 PACKET_PARSED 관측 사건이며, eventId가 그 관측 A를 가리킨다(FR-55).
 */
public final class BonusHit {
    private final String eventId;
    private final long offsetMs;
    private final long scanElapsedNanos;
    private final int damage;

    BonusHit(String eventId, long offsetMs, long scanElapsedNanos, int damage) {
        this.eventId = eventId;
        this.offsetMs = offsetMs;
        this.scanElapsedNanos = scanElapsedNanos;
        this.damage = damage;
    }

    public String getEventId() { return eventId; }
    /** ACTIVE 기준점부터의 오프셋(ms, 내림). 관측 A의 offsetMs와 같다. */
    public long getOffsetMs() { return offsetMs; }
    /** 간격 비교에 쓴 원래 단조 시각(ScanResult.getTimestampNanos()). */
    public long getScanElapsedNanos() { return scanElapsedNanos; }
    /** 시작 때 고정한 곡괭이 피해(HP). */
    public int getDamage() { return damage; }
}
