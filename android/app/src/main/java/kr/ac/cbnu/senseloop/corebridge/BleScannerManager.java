package kr.ac.cbnu.senseloop.corebridge;

import android.annotation.SuppressLint;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.Context;
import android.os.ParcelUuid;

import com.senseloop.core.ble.AdvertisementInput;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * 세션 대상 센서의 BLE 광고를 스캔해 Core 입력(AdvertisementInput)으로 넘긴다 (F3 FR-33·FR-F08).
 *
 * 3주차 실습 코드(com.example.blescanner.ble.BleScannerManager)에서 바꾼 점(인수인계 11절)
 *   - 대상 이름·MAC 상수 대신 세션 시작 응답의 sensorBinding.bleName으로 거른다. MAC은 판정에 쓰지 않고 기록만 한다.
 *   - Local Name·UUID·Service Data를 ScanRecord의 개별 메서드가 아니라 getBytes() 한 곳에서 꺼낸다.
 *     그래야 서버로 보내는 rawData와 판정 근거가 같은 바이트가 된다.
 *   - 시각은 ScanResult.getTimestampNanos()(단조 시계)를 쓰고, 벽시계는 기록용으로만 쓴다.
 *   - onScanFailed는 원인 코드를 넘긴다. Core가 기기 상태(scanRunning=false)로 기록해 누적을 멈춘다(FR-F07).
 * 그대로 둔 점: 이름 필터와 0x181A Service Data 필터를 OR로 건다. 광고와 scan response에 값이 나뉘어 와도 후보를 받기 위해서다.
 *   최종 대상 판정(이름 정확 일치 + 0x181A)은 Core의 TargetMatcher가 한다.
 */
final class BleScannerManager {
    static final ParcelUuid ENVIRONMENTAL_SENSING = new ParcelUuid(UUID.fromString("0000181a-0000-1000-8000-00805f9b34fb"));

    interface Listener {
        void onAdvertisement(AdvertisementInput input);

        void onScanStateChanged(boolean running, Integer failureCode);
    }

    private final BluetoothManager bluetoothManager;
    private final Listener listener;
    private BluetoothLeScanner scanner;
    private volatile boolean running;

    private final ScanCallback callback = new ScanCallback() {
        @Override public void onScanResult(int callbackType, ScanResult result) {
            deliver(result);
        }

        @Override public void onBatchScanResults(List<ScanResult> results) {
            for (ScanResult r : results) deliver(r);
        }

        @Override public void onScanFailed(int errorCode) {
            running = false;
            listener.onScanStateChanged(false, errorCode);
        }
    };

    BleScannerManager(Context context, Listener listener) {
        this.bluetoothManager = (BluetoothManager) context.getApplicationContext()
                .getSystemService(Context.BLUETOOTH_SERVICE);
        this.listener = listener;
    }

    /** 스캔을 시작한다. Bluetooth가 꺼졌거나 권한이 없으면 false. */
    // 권한은 CorePermissions로 확인한 뒤에만 부른다. 그래도 실행 중 철회될 수 있어 SecurityException을 잡는다
    @SuppressLint("MissingPermission")
    boolean start(String bleName) {
        if (running) return true;
        BluetoothAdapter adapter = bluetoothManager == null ? null : bluetoothManager.getAdapter();
        if (adapter == null || !adapter.isEnabled()) return false;
        scanner = adapter.getBluetoothLeScanner();
        if (scanner == null) return false;
        List<ScanFilter> filters = new ArrayList<ScanFilter>();
        filters.add(new ScanFilter.Builder().setDeviceName(bleName).build());
        filters.add(new ScanFilter.Builder().setServiceData(ENVIRONMENTAL_SENSING, new byte[0]).build());
        ScanSettings settings = new ScanSettings.Builder()
                .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
                .setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES)
                .setReportDelay(0L)
                .build();
        try {
            scanner.startScan(filters, settings, callback);
        } catch (SecurityException e) {
            return false;
        }
        running = true;
        listener.onScanStateChanged(true, null);
        return true;
    }

    @SuppressLint("MissingPermission")
    void stop() {
        if (!running) return;
        running = false;
        try {
            if (scanner != null) scanner.stopScan(callback);
        } catch (SecurityException | IllegalStateException ignored) {
            // Bluetooth가 이미 꺼졌거나 권한이 철회됐다. 스캔은 이미 멈췄다
        }
        listener.onScanStateChanged(false, null);
    }

    boolean isRunning() { return running; }

    private void deliver(ScanResult result) {
        if (result == null || result.getDevice() == null) return;
        ScanRecord record = result.getScanRecord();
        listener.onAdvertisement(AdvertisementInput.fromAdvertisingBytes(
                record == null ? null : record.getBytes(),
                result.getDevice().getAddress(),
                result.getRssi(),
                result.getTimestampNanos(),
                System.currentTimeMillis()));
    }
}
