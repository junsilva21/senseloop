package com.senseloop.core.session.api;

/** Backend API v1.3 GpsInterval. */
public final class GpsIntervalDto {
    public final long startOffsetMs;
    public final long endOffsetMs;
    public final String fixId;

    GpsIntervalDto(long startOffsetMs, long endOffsetMs, String fixId) {
        this.startOffsetMs = startOffsetMs;
        this.endOffsetMs = endOffsetMs;
        this.fixId = fixId;
    }
}
