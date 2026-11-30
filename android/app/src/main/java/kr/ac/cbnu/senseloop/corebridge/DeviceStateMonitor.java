package kr.ac.cbnu.senseloop.corebridge;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.Application;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.provider.Settings;

import com.senseloop.core.session.DeviceState;

/**
 * 여섯 기기 조건(전경, 미션 화면, Bluetooth, 권한, 위치 서비스, 스캔)을 모아 Core의 DeviceState로 만든다 (API v1.3 §6 deviceEvents).
 *
 * 전경: 이 앱의 Activity가 하나라도 RESUMED인가(ActivityLifecycleCallbacks).
 * 미션 화면: UI가 지금 어느 화면인지 알려 주는 연결점이 아직 없다. 그래서 지금은 전경과 같은 값으로 둔다.
 *   UI 담당과 화면 전환 알림을 맞추면 바꾼다(제안, 필수 아님).
 * 위치 서비스 OFF는 활동 정지가 아니라 품질 정지다(인수인계 10.5). Core 판정이 그렇게 처리한다.
 * 상태가 바뀌면 Core 작업 스레드(handler)에서 listener를 부른다.
 */
final class DeviceStateMonitor implements Application.ActivityLifecycleCallbacks {

    interface Listener {
        void onDeviceState(DeviceState state);
    }

    private final Context context;
    private final Handler handler;
    private final Listener listener;
    private volatile int resumed;
    private volatile boolean scanRunning;
    private DeviceState last;

    private final BroadcastReceiver receiver = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent intent) {
            refresh();
        }
    };

    DeviceStateMonitor(Context context, Handler coreHandler, Listener listener) {
        this.context = context.getApplicationContext();
        this.handler = coreHandler;
        this.listener = listener;
    }

    void register(Application app) {
        app.registerActivityLifecycleCallbacks(this);
        IntentFilter f = new IntentFilter();
        f.addAction(BluetoothAdapter.ACTION_STATE_CHANGED);
        f.addAction(LocationManager.PROVIDERS_CHANGED_ACTION);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // 시스템 방송만 받는다. 다른 앱이 같은 이름으로 보내도 refresh()는 실제 상태를 다시 읽을 뿐이다
            context.registerReceiver(receiver, f, Context.RECEIVER_EXPORTED);
        } else {
            context.registerReceiver(receiver, f);
        }
    }

    void unregister(Application app) {
        app.unregisterActivityLifecycleCallbacks(this);
        context.unregisterReceiver(receiver);
    }

    /** 스캔 상태는 BleScannerManager가 알려 준다. */
    void setScanRunning(boolean running) {
        scanRunning = running;
        refresh();
    }

    /** 지금 상태(어느 스레드에서나 부를 수 있다). */
    DeviceState current() {
        boolean foreground = resumed > 0;
        return new DeviceState(foreground, foreground, bluetoothEnabled(), CorePermissions.granted(context),
                locationServiceEnabled(), scanRunning);
    }

    /** 상태를 다시 읽고, 바뀌었으면 Core 스레드로 알린다. */
    synchronized void refresh() {
        final DeviceState now = current();
        if (now.equals(last)) return;
        last = now;
        handler.post(new Runnable() {
            @Override public void run() { listener.onDeviceState(now); }
        });
    }

    @SuppressLint("MissingPermission") // Android 11 이하 BLUETOOTH는 설치 시 허용, 12 이상 isEnabled()는 권한이 필요 없다
    private boolean bluetoothEnabled() {
        BluetoothManager m = (BluetoothManager) context.getSystemService(Context.BLUETOOTH_SERVICE);
        BluetoothAdapter a = m == null ? null : m.getAdapter();
        return a != null && a.isEnabled();
    }

    private boolean locationServiceEnabled() {
        LocationManager lm = (LocationManager) context.getSystemService(Context.LOCATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) return lm != null && lm.isLocationEnabled();
        int mode = Settings.Secure.getInt(context.getContentResolver(), Settings.Secure.LOCATION_MODE,
                Settings.Secure.LOCATION_MODE_OFF);
        return mode != Settings.Secure.LOCATION_MODE_OFF;
    }

    @Override public void onActivityResumed(Activity a) { resumed++; refresh(); }
    @Override public void onActivityPaused(Activity a) { resumed = Math.max(0, resumed - 1); refresh(); }
    @Override public void onActivityCreated(Activity a, Bundle b) { }
    @Override public void onActivityStarted(Activity a) { }
    @Override public void onActivityStopped(Activity a) { }
    @Override public void onActivitySaveInstanceState(Activity a, Bundle b) { }
    @Override public void onActivityDestroyed(Activity a) { }
}
