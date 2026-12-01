package kr.ac.cbnu.senseloop.corebridge;

import android.annotation.SuppressLint;
import android.content.Context;
import android.location.Location;
import android.os.Looper;

import com.google.android.gms.location.FusedLocationProviderClient;
import com.google.android.gms.location.LocationCallback;
import com.google.android.gms.location.LocationRequest;
import com.google.android.gms.location.LocationResult;
import com.google.android.gms.location.LocationServices;
import com.google.android.gms.location.Priority;
import com.senseloop.core.session.LocationSample;

/**
 * FusedLocationProviderClient로 위치 표본을 받아 Core 형식(LocationSample)으로 넘긴다 (F3 FR-15·NFR-01, 레포 규칙).
 *
 * 표본 시각: Location.getElapsedRealtimeNanos()(단조 시계)를 쓴다. 콜백을 받은 시각이 아니다(TC-17).
 * 정확도: 값이 없으면 NaN으로 넘긴다. Core가 그 표본을 받아들이지 않는다(FR-15).
 * 갱신 주기: 1초 요청·최소 0.5초. 자료에는 없는 Core 초기값이며 현장 시험에서 정한다(Q-15, OP-06).
 */
final class FusedLocationSource {
    static final long INTERVAL_MS = 1_000L;
    static final long MIN_INTERVAL_MS = 500L;

    interface Listener {
        void onLocation(LocationSample sample);
    }

    private final FusedLocationProviderClient client;
    private final Listener listener;
    private LocationCallback callback;

    FusedLocationSource(Context context, Listener listener) {
        this.client = LocationServices.getFusedLocationProviderClient(context.getApplicationContext());
        this.listener = listener;
    }

    /** looper: 콜백을 받을 스레드(Core 작업 스레드). 권한이 없으면 false. */
    // 권한은 CorePermissions로 확인한 뒤에만 부른다. 그래도 실행 중 철회될 수 있어 SecurityException을 잡는다
    @SuppressLint("MissingPermission")
    boolean start(Looper looper) {
        if (callback != null) return true;
        LocationRequest request = new LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, INTERVAL_MS)
                .setMinUpdateIntervalMillis(MIN_INTERVAL_MS)
                .build();
        LocationCallback cb = new LocationCallback() {
            @Override public void onLocationResult(LocationResult result) {
                for (Location loc : result.getLocations()) {
                    listener.onLocation(new LocationSample(loc.getLatitude(), loc.getLongitude(),
                            loc.hasAccuracy() ? loc.getAccuracy() : Double.NaN,
                            loc.getElapsedRealtimeNanos(), loc.getTime()));
                }
            }
        };
        try {
            client.requestLocationUpdates(request, cb, looper);
        } catch (SecurityException e) {
            return false;
        }
        callback = cb;
        return true;
    }

    void stop() {
        if (callback == null) return;
        client.removeLocationUpdates(callback);
        callback = null;
    }
}
