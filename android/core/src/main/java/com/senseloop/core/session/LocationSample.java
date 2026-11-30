package com.senseloop.core.session;

/**
 * Android Location에서 꺼낸 값 (F3 FR-15).
 * - latitude, longitude: Location.getLatitude(), getLongitude()
 * - accuracyMeters: Location.getAccuracy(). hasAccuracy()가 false면 Double.NaN을 넣는다
 * - sampleElapsedRealtimeNanos: Location.getElapsedRealtimeNanos(). 신선도(age)는 이 값으로 계산한다
 * - sampledAtEpochMs: Location.getTime(). 기록용(API sampledAt)이며 판정에는 쓰지 않는다. 없으면 null
 */
public final class LocationSample {
    private final double latitude;
    private final double longitude;
    private final double accuracyMeters;
    private final long sampleElapsedRealtimeNanos;
    private final Long sampledAtEpochMs;

    public LocationSample(double latitude, double longitude, double accuracyMeters,
                          long sampleElapsedRealtimeNanos, Long sampledAtEpochMs) {
        this.latitude = latitude;
        this.longitude = longitude;
        this.accuracyMeters = accuracyMeters;
        this.sampleElapsedRealtimeNanos = sampleElapsedRealtimeNanos;
        this.sampledAtEpochMs = sampledAtEpochMs;
    }

    public double getLatitude() { return latitude; }
    public double getLongitude() { return longitude; }
    public double getAccuracyMeters() { return accuracyMeters; }
    public long getSampleElapsedRealtimeNanos() { return sampleElapsedRealtimeNanos; }
    public Long getSampledAtEpochMs() { return sampledAtEpochMs; }

    /** 위도 −90~90, 경도 −180~180의 유한한 값인가. */
    boolean hasValidCoordinates() {
        return isFinite(latitude) && isFinite(longitude)
                && latitude >= -90 && latitude <= 90 && longitude >= -180 && longitude <= 180;
    }

    private static boolean isFinite(double v) {
        return !Double.isNaN(v) && !Double.isInfinite(v);
    }
}
