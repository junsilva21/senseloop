package com.senseloop.core.session;

/**
 * 기기 상태 기록 하나 (Backend API v1.3 DeviceEvent).
 * offsetMs는 해당 단계 기준점부터의 경과, observedAtEpochMs는 phaseAnchorAt + offsetMs다.
 */
public final class DeviceEvent {
    private final long offsetMs;
    private final long observedAtEpochMs;
    private final DeviceState state;

    DeviceEvent(long offsetMs, long observedAtEpochMs, DeviceState state) {
        this.offsetMs = offsetMs;
        this.observedAtEpochMs = observedAtEpochMs;
        this.state = state;
    }

    public long getOffsetMs() { return offsetMs; }
    public long getObservedAtEpochMs() { return observedAtEpochMs; }
    public DeviceState getState() { return state; }
}
