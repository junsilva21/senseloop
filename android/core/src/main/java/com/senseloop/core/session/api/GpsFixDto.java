package com.senseloop.core.session.api;

/** Backend API v1.3 GpsFix. sampledAt은 생략 가능 필드라 원 표본 시각이 없으면 null로 둔다. */
public final class GpsFixDto {
    public final String fixId;
    public final long sampledOffsetMs;
    public final double distanceMeters;
    public final double accuracyMeters;
    public final long fixAgeMs;
    public final String sampledAt;

    GpsFixDto(String fixId, long sampledOffsetMs, double distanceMeters, double accuracyMeters,
              long fixAgeMs, String sampledAt) {
        this.fixId = fixId;
        this.sampledOffsetMs = sampledOffsetMs;
        this.distanceMeters = distanceMeters;
        this.accuracyMeters = accuracyMeters;
        this.fixAgeMs = fixAgeMs;
        this.sampledAt = sampledAt;
    }
}
