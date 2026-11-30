package com.senseloop.core.session.queue;

/**
 * 관측 A 응답 results[]의 원소 하나 (Backend API v1.3 §5).
 * eventId, status(STORED/REPLAYED/CONFLICT/REJECTED), reasonCode(string|null), qualification(…|null).
 * 응답 JSON을 Gson 등으로 읽은 뒤 이 객체로 넘긴다. 응답은 재전송하지 않으므로 직접 파서를 둘 필요가 없다.
 */
public final class EventResult {
    public static final String STORED = "STORED";
    public static final String REPLAYED = "REPLAYED";
    public static final String CONFLICT = "CONFLICT";
    public static final String REJECTED = "REJECTED";

    private final String eventId;
    private final String status;
    private final String reasonCode;
    private final String qualification;

    public EventResult(String eventId, String status, String reasonCode, String qualification) {
        this.eventId = eventId;
        this.status = status;
        this.reasonCode = reasonCode;
        this.qualification = qualification;
    }

    public String getEventId() { return eventId; }
    public String getStatus() { return status; }
    public String getReasonCode() { return reasonCode; }
    public String getQualification() { return qualification; }
}
