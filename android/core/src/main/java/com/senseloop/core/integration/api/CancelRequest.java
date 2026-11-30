package com.senseloop.core.integration.api;

/** POST /api/v1/attempts/{sessionId}/cancel 요청 (Backend API v1.3 §6). 재전송은 같은 requestId를 쓴다. */
public final class CancelRequest {
    public static final String USER_CANCELLED = "USER_CANCELLED";

    public final String requestId;
    public final String reasonCode;

    public CancelRequest(String requestId) {
        if (requestId == null || requestId.isEmpty()) throw new IllegalArgumentException("requestId");
        this.requestId = requestId;
        this.reasonCode = USER_CANCELLED;
    }
}
