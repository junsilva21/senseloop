package com.senseloop.core.session;

/**
 * 일반 유효 구간 하나 (Backend API v1.3 GpsInterval). [startOffsetMs, endOffsetMs) 반열린 구간이다.
 * 같은 표본(fixId)으로 이어진 구간은 하나로 합친다. 표본이 바뀌거나 신선도가 끝나거나 기기 상태가 바뀌면 나뉜다.
 */
public final class GpsInterval {
    private final long startOffsetMs;
    private final long endOffsetMs;
    private final String fixId;

    GpsInterval(long startOffsetMs, long endOffsetMs, String fixId) {
        this.startOffsetMs = startOffsetMs;
        this.endOffsetMs = endOffsetMs;
        this.fixId = fixId;
    }

    public long getStartOffsetMs() { return startOffsetMs; }
    public long getEndOffsetMs() { return endOffsetMs; }
    public String getFixId() { return fixId; }
    public long lengthMs() { return endOffsetMs - startOffsetMs; }

    @Override
    public String toString() {
        return "[" + startOffsetMs + "," + endOffsetMs + ")" + fixId;
    }
}
