package com.senseloop.core.session;

/**
 * Core가 받아들인 위치 표본 하나 (Backend API v1.3 GpsFix).
 * sampledOffsetMs는 이 표본을 Core가 적용한 순간의 단계 오프셋이고, fixAgeMs는 그 순간의 표본 나이다.
 * 그래서 오프셋 t에서의 나이는 fixAgeMs + (t − sampledOffsetMs)다. 서버도 같은 식으로 대조한다(API v1.3 §5).
 */
public final class GpsFixRecord {
    private final String fixId;
    private final long sampledOffsetMs;
    private final double distanceMeters;
    private final double accuracyMeters;
    private final long fixAgeMs;
    private final Long sampledAtEpochMs;
    private final long sampleElapsedRealtimeNanos;

    GpsFixRecord(String fixId, long sampledOffsetMs, double distanceMeters, double accuracyMeters,
                 long fixAgeMs, Long sampledAtEpochMs, long sampleElapsedRealtimeNanos) {
        this.fixId = fixId;
        this.sampledOffsetMs = sampledOffsetMs;
        this.distanceMeters = distanceMeters;
        this.accuracyMeters = accuracyMeters;
        this.fixAgeMs = fixAgeMs;
        this.sampledAtEpochMs = sampledAtEpochMs;
        this.sampleElapsedRealtimeNanos = sampleElapsedRealtimeNanos;
    }

    public String getFixId() { return fixId; }
    public long getSampledOffsetMs() { return sampledOffsetMs; }
    public double getDistanceMeters() { return distanceMeters; }
    public double getAccuracyMeters() { return accuracyMeters; }
    public long getFixAgeMs() { return fixAgeMs; }
    /** 원 GPS 표본 시각(Location.getTime). 없으면 null. */
    public Long getSampledAtEpochMs() { return sampledAtEpochMs; }
    long getSampleElapsedRealtimeNanos() { return sampleElapsedRealtimeNanos; }

    /** 오프셋 t에서의 표본 나이(ms). */
    public long ageAt(long offsetMs) {
        return fixAgeMs + (offsetMs - sampledOffsetMs);
    }

    /** 나이가 정확히 최대 신선도에 닿는 오프셋. 이 순간까지는 포함, 그 뒤 구간은 불인정(FR-17). */
    long freshUntilOffset(CoreRules rules) {
        return sampledOffsetMs + (rules.getMaxFixAgeMs() - fixAgeMs);
    }

    /** 나이와 무관하게 거리·정확도만 일반 조건을 만족하는가. */
    boolean meetsGeneralByValue(CoreRules rules) {
        return GpsJudge.isGeneral(rules, distanceMeters, accuracyMeters, 0);
    }

    /** 나이와 무관하게 거리·정확도만 엄격 조건을 만족하는가. */
    boolean meetsStrictByValue(CoreRules rules) {
        return GpsJudge.isStrict(rules, distanceMeters, accuracyMeters, 0);
    }
}
