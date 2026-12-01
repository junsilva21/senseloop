package com.senseloop.core.session;

/**
 * BLE 타격 연출 한 번 (Backend API v1.3 §6 "BLE 타격은 HP가 양수인 채굴 중 로컬에서만 재생한다").
 *
 * 무엇인지: ACTIVE 적격 파싱 광고가 왔을 때 화면이 타격 효과를 재생해도 된다는 신호다.
 * 피해를 주지 않는다. 그리고 완료 요청에 시각·횟수를 넣지 않는다(예전 bonusHits[]는 없어졌다).
 */
public final class StrikeCue {
    private final String eventId;
    private final long offsetMs;
    private final long scanElapsedNanos;

    StrikeCue(String eventId, long offsetMs, long scanElapsedNanos) {
        this.eventId = eventId;
        this.offsetMs = offsetMs;
        this.scanElapsedNanos = scanElapsedNanos;
    }

    /** 연출을 만든 관측 A의 eventId. */
    public String getEventId() { return eventId; }
    /** ACTIVE 기준점부터의 오프셋(ms, 내림). */
    public long getOffsetMs() { return offsetMs; }
    /** 간격 비교에 쓴 원래 단조 시각(ScanResult.getTimestampNanos()). */
    public long getScanElapsedNanos() { return scanElapsedNanos; }
}
