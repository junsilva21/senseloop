package com.senseloop.core.session;

/**
 * 한 순간의 기기 상태 (Backend API v1.3 DeviceEvent의 여섯 boolean).
 * permissionsGranted는 정밀 위치와 BLE 스캔 권한을 모두 포함한다.
 */
public final class DeviceState {
    private final boolean foreground;
    private final boolean missionScreenActive;
    private final boolean bluetoothEnabled;
    private final boolean permissionsGranted;
    private final boolean locationServiceEnabled;
    private final boolean scanRunning;

    public DeviceState(boolean foreground, boolean missionScreenActive, boolean bluetoothEnabled,
                       boolean permissionsGranted, boolean locationServiceEnabled, boolean scanRunning) {
        this.foreground = foreground;
        this.missionScreenActive = missionScreenActive;
        this.bluetoothEnabled = bluetoothEnabled;
        this.permissionsGranted = permissionsGranted;
        this.locationServiceEnabled = locationServiceEnabled;
        this.scanRunning = scanRunning;
    }

    /** 여섯 조건이 모두 정상인 상태. */
    public static DeviceState allOk() {
        return new DeviceState(true, true, true, true, true, true);
    }

    public boolean isForeground() { return foreground; }
    public boolean isMissionScreenActive() { return missionScreenActive; }
    public boolean isBluetoothEnabled() { return bluetoothEnabled; }
    public boolean isPermissionsGranted() { return permissionsGranted; }
    public boolean isLocationServiceEnabled() { return locationServiceEnabled; }
    public boolean isScanRunning() { return scanRunning; }

    /** 누적에 필요한 기기 조건이 모두 정상인가. 하나라도 아니면 그 구간은 두 누적·피해에서 빠진다(FR-25). */
    public boolean isAllOk() {
        return foreground && missionScreenActive && bluetoothEnabled
                && permissionsGranted && locationServiceEnabled && scanRunning;
    }

    /**
     * 이 상태가 활동을 멈추게 하는 원인. 없으면 null.
     * 여러 원인이 겹치면 권한 → Bluetooth → 스캔 → 전경 순으로 하나만 고른다(Core 결정).
     * 위치 서비스 OFF만 있는 경우는 null이다. 누적은 멈추지만 활동을 끝내지 않는다.
     */
    public StopReason stopReason() {
        if (!permissionsGranted) return StopReason.PERMISSION_REVOKED;
        if (!bluetoothEnabled) return StopReason.BLUETOOTH_OFF;
        if (!scanRunning) return StopReason.SCAN_INTERRUPTED;
        if (!foreground || !missionScreenActive) return StopReason.FOREGROUND_EXIT;
        return null;
    }

    @Override
    public boolean equals(Object o) {
        if (this == o) return true;
        if (!(o instanceof DeviceState)) return false;
        DeviceState s = (DeviceState) o;
        return foreground == s.foreground && missionScreenActive == s.missionScreenActive
                && bluetoothEnabled == s.bluetoothEnabled && permissionsGranted == s.permissionsGranted
                && locationServiceEnabled == s.locationServiceEnabled && scanRunning == s.scanRunning;
    }

    @Override
    public int hashCode() {
        int h = 0;
        for (boolean b : new boolean[]{foreground, missionScreenActive, bluetoothEnabled,
                permissionsGranted, locationServiceEnabled, scanRunning}) {
            h = h * 2 + (b ? 1 : 0);
        }
        return h;
    }
}
