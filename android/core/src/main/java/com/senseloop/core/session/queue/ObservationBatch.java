package com.senseloop.core.session.queue;

import java.util.Collections;
import java.util.List;

/**
 * 한 번의 POST /api/v1/attempts/{sessionId}/observations 요청 (Backend API v1.3 §5).
 * ObservationQueue.poll()이 만들고, 호출한 쪽이 HTTP로 보낸 뒤 결과를 onResults()·onHttpError()·onTransportFailure()로 알린다.
 */
public final class ObservationBatch {
    private final long batchId;
    private final String sessionId;
    private final List<String> eventIds;
    private final String requestJson;

    ObservationBatch(long batchId, String sessionId, List<String> eventIds, String requestJson) {
        this.batchId = batchId;
        this.sessionId = sessionId;
        this.eventIds = Collections.unmodifiableList(eventIds);
        this.requestJson = requestJson;
    }

    /** 이 큐 객체 안에서만 의미가 있는 번호. 응답을 어느 요청에 맞출지 확인하는 데 쓴다. */
    public long getBatchId() { return batchId; }
    /** URL 경로에 넣을 sessionId. 한 배치에는 한 세션의 사건만 들어간다. */
    public String getSessionId() { return sessionId; }
    /** 배치에 담긴 사건 eventId(큐에 들어온 순서). */
    public List<String> getEventIds() { return eventIds; }
    /** 요청 본문 {"events":[…]}. 문자열을 바이트 그대로 보낸다. */
    public String getRequestJson() { return requestJson; }
    public int size() { return eventIds.size(); }
}
