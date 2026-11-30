package com.senseloop.core.integration.api;

/** POST /api/v1/attempts/{sessionId}/gps 요청 (Backend API v1.3 §4). 재전송은 같은 객체를 그대로 보낸다. */
public final class GpsAuthRequest {
    public final String requestId;
    public final double latitude;
    public final double longitude;
    public final double accuracyMeters;
    /** 표본 시각(RFC 3339 UTC) */
    public final String measuredAt;
    public final long fixAgeMs;

    public GpsAuthRequest(String requestId, double latitude, double longitude, double accuracyMeters,
                          String measuredAt, long fixAgeMs) {
        if (requestId == null || requestId.isEmpty()) throw new IllegalArgumentException("requestId");
        if (measuredAt == null) throw new IllegalArgumentException("measuredAt");
        if (accuracyMeters < 0 || fixAgeMs < 0) throw new IllegalArgumentException("accuracy·fixAge");
        this.requestId = requestId;
        this.latitude = latitude;
        this.longitude = longitude;
        this.accuracyMeters = accuracyMeters;
        this.measuredAt = measuredAt;
        this.fixAgeMs = fixAgeMs;
    }
}
