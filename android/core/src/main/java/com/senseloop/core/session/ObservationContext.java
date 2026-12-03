package com.senseloop.core.session;

/**
 * 대상 관측 한 건에 붙일 세션·GPS·기기 근거 (Backend API v1.3 §5 관측 A).
 * 서버는 다음을 대조한다. gpsFix.sampledOffsetMs ≤ offsetMs,
 * fixAgeMs = gpsFix.fixAgeMs + (offsetMs − gpsFix.sampledOffsetMs), deviceEvent.offsetMs = offsetMs.
 * 이 객체는 그 관계가 항상 맞도록 같은 기록에서 값을 만든다.
 */
public final class ObservationContext {
    private final Phase phase;
    private final long offsetMs;
    private final long observedAtEpochMs;
    private final long phaseAnchorAtEpochMs;
    private final GpsFixRecord gpsFix;
    private final Long fixAgeMs;
    private final DeviceEvent deviceEvent;
    private final boolean activeQualifiedCandidate;

    ObservationContext(Phase phase, long offsetMs, long observedAtEpochMs, long phaseAnchorAtEpochMs,
                       GpsFixRecord gpsFix, Long fixAgeMs, DeviceEvent deviceEvent, boolean activeQualifiedCandidate) {
        this.phase = phase;
        this.offsetMs = offsetMs;
        this.observedAtEpochMs = observedAtEpochMs;
        this.phaseAnchorAtEpochMs = phaseAnchorAtEpochMs;
        this.gpsFix = gpsFix;
        this.fixAgeMs = fixAgeMs;
        this.deviceEvent = deviceEvent;
        this.activeQualifiedCandidate = activeQualifiedCandidate;
    }

    public Phase getPhase() { return phase; }
    public long getOffsetMs() { return offsetMs; }
    /** phaseAnchorAt + offsetMs. 단말 벽시계가 아니다. */
    public long getObservedAtEpochMs() { return observedAtEpochMs; }
    public long getPhaseAnchorAtEpochMs() { return phaseAnchorAtEpochMs; }

    /** 관측 순간에 적용 중이던 표본. 아직 표본이 없으면 null(API: gpsFix와 세 GPS 값 모두 null). */
    public GpsFixRecord getGpsFix() { return gpsFix; }
    public Double getDistanceMeters() { return gpsFix == null ? null : gpsFix.getDistanceMeters(); }
    public Double getAccuracyMeters() { return gpsFix == null ? null : gpsFix.getAccuracyMeters(); }
    /** 관측 순간의 표본 나이. */
    public Long getFixAgeMs() { return fixAgeMs; }

    /** 관측 순간의 기기 상태. offsetMs는 관측과 같다. */
    public DeviceEvent getDeviceEvent() { return deviceEvent; }

    /**
     * Core가 보기에 ACTIVE 일반 유효 구간의 관측인가(active_qualified 후보).
     * 최종 자격은 서버가 정한다. GPS_PENDING 관측은 항상 false다(FR-96).
     */
    public boolean isActiveQualifiedCandidate() { return activeQualifiedCandidate; }
}
