package com.senseloop.core.session.api;

import java.util.Collections;
import java.util.List;

/**
 * Backend API v1.3 §6 observationManifest: complete, targetEventCount, eventIds, sealedAtOffsetMs.
 * eventIds는 observedEventIds와 같은 집합이다. targetEventCount는 중복 없는 eventIds의 수다(2026-12-01 명세).
 * complete는 단말의 주장일 뿐이고 서버가 따로 대조한다.
 */
public final class ObservationManifestDto {
    public final boolean complete;
    public final int targetEventCount;
    public final List<String> eventIds;
    public final long sealedAtOffsetMs;

    ObservationManifestDto(boolean complete, List<String> eventIds, long sealedAtOffsetMs) {
        this.complete = complete;
        this.targetEventCount = eventIds.size(); // 호출하는 쪽(CompletionSubmissionMapper)이 중복을 이미 막는다
        this.eventIds = Collections.unmodifiableList(eventIds);
        this.sealedAtOffsetMs = sealedAtOffsetMs;
    }
}
