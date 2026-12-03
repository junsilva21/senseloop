package com.senseloop.core.session.api;

/** Backend API v1.3 DeviceEvent. */
public final class DeviceEventDto {
    public final long offsetMs;
    public final String observedAt;
    public final boolean foreground;
    public final boolean missionScreenActive;
    public final boolean bluetoothEnabled;
    public final boolean permissionsGranted;
    public final boolean locationServiceEnabled;
    public final boolean scanRunning;

    DeviceEventDto(long offsetMs, String observedAt, boolean foreground, boolean missionScreenActive,
                   boolean bluetoothEnabled, boolean permissionsGranted, boolean locationServiceEnabled,
                   boolean scanRunning) {
        this.offsetMs = offsetMs;
        this.observedAt = observedAt;
        this.foreground = foreground;
        this.missionScreenActive = missionScreenActive;
        this.bluetoothEnabled = bluetoothEnabled;
        this.permissionsGranted = permissionsGranted;
        this.locationServiceEnabled = locationServiceEnabled;
        this.scanRunning = scanRunning;
    }
}
