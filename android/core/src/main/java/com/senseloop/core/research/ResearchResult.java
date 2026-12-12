package com.senseloop.core.research;

/**
 * 연구실 API2 요청 한 번의 결과 (F3 FR-78~81).
 *
 * - STORED: HTTP 200, status=success, id를 모두 받았다. 저장 성공이다.
 * - REJECTED: 연구실이 요청을 거절했다(HTTP 400, 리다이렉트 등). 같은 요청을 다시 보내도 결과가 같다.
 * - NOT_SENT: 요청이 연구실에 닿지 않은 것이 확실하다(연결 거절·주소 해석 실패·연결 시간 초과). 다시 보내도 된다.
 * - UNKNOWN: 요청이 나간 뒤 결과를 모른다(응답 시간 초과·끊김·5xx·200인데 본문 이상). 다시 보내면 중복 저장될 수 있다.
 */
public final class ResearchResult {

    public enum Kind { STORED, REJECTED, NOT_SENT, UNKNOWN }

    private final Kind kind;
    private final String recordId;
    private final String detail;

    private ResearchResult(Kind kind, String recordId, String detail) {
        this.kind = kind;
        this.recordId = recordId;
        this.detail = detail;
    }

    public static ResearchResult stored(String recordId) {
        if (recordId == null || recordId.isEmpty()) throw new IllegalArgumentException("recordId");
        return new ResearchResult(Kind.STORED, recordId, null);
    }

    public static ResearchResult rejected(String detail) { return new ResearchResult(Kind.REJECTED, null, detail); }

    public static ResearchResult notSent(String detail) { return new ResearchResult(Kind.NOT_SENT, null, detail); }

    public static ResearchResult unknown(String detail) { return new ResearchResult(Kind.UNKNOWN, null, detail); }

    public Kind getKind() { return kind; }
    /** 연구실이 돌려준 id. STORED일 때만 있다. */
    public String getRecordId() { return recordId; }
    /** 사유(HTTP 상태, error, missing, 예외 종류). STORED면 null. */
    public String getDetail() { return detail; }

    @Override
    public String toString() {
        return kind + (recordId != null ? "(" + recordId + ")" : "") + (detail != null ? " " + detail : "");
    }
}
