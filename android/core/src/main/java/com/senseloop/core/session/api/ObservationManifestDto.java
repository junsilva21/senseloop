package com.senseloop.core.session.api;

import java.util.Collections;
import java.util.List;

/**
 * Backend API v1.3 §6 observationManifest: complete, eventIds, sealedAtOffsetMs.
 * eventIds는 observedEventIds와 같은 집합이다. complete는 단말의 주장일 뿐이고 서버가 따로 대조한다.
 */
public final class ObservationManifestDto {
    public final boolean complete;
    public final List<String> eventIds;
    public final long sealedAtOffsetMs;

    ObservationManifestDto(boolean complete, List<String> eventIds, long sealedAtOffsetMs) {
        this.complete = complete;
        this.eventIds = Collections.unmodifiableList(eventIds);
        this.sealedAtOffsetMs = sealedAtOffsetMs;
    }
}
