package com.senseloop.core.integration.api;

import java.util.Objects;

/** POST /api/v1/attempts 요청 (Backend API v1.3 §4). 응답이 유실되면 같은 객체(같은 requestId·같은 본문)를 다시 보낸다. */
public final class StartAttemptRequest {
    public final String sensorId;
    public final String requestId;
    public final String coreRuleVersion;
    public final String listId;

    public StartAttemptRequest(String sensorId, String requestId, String coreRuleVersion) {
        this(sensorId, requestId, coreRuleVersion, null);
    }

    public StartAttemptRequest(String sensorId, String requestId, String coreRuleVersion, String listId) {
        if (sensorId == null || sensorId.isEmpty()) throw new IllegalArgumentException("sensorId");
        if (requestId == null || requestId.isEmpty()) throw new IllegalArgumentException("requestId");
        if (coreRuleVersion == null || coreRuleVersion.isEmpty()) throw new IllegalArgumentException("coreRuleVersion");
        this.sensorId = sensorId;
        this.requestId = requestId;
        this.coreRuleVersion = coreRuleVersion;
        this.listId = listId;
    }

    @Override public boolean equals(Object o) {
        if (!(o instanceof StartAttemptRequest)) return false;
        StartAttemptRequest r = (StartAttemptRequest) o;
        return sensorId.equals(r.sensorId) && requestId.equals(r.requestId)
                && coreRuleVersion.equals(r.coreRuleVersion) && Objects.equals(listId, r.listId);
    }

    @Override public int hashCode() { return Objects.hash(sensorId, requestId, coreRuleVersion, listId); }
}
