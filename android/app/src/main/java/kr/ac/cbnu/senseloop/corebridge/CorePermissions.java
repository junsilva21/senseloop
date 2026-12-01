package kr.ac.cbnu.senseloop.corebridge;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;

/**
 * Core가 실행 중에 받아야 하는 권한 (F3 FR-13, TC-12·13).
 * Android 12 이상: BLUETOOTH_SCAN + 정밀 위치(FINE, COARSE와 함께 요청).
 * Android 11 이하: 정밀 위치. BLUETOOTH·BLUETOOTH_ADMIN은 설치 시 허용되는 권한이라 요청하지 않는다.
 * 근사 위치만 허용하면 정밀 권한 부족으로 본다(TC-12).
 */
public final class CorePermissions {
    public static final int REQUEST_CODE = 4101;

    private CorePermissions() {}

    static String[] requested() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return new String[]{Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION};
        }
        return new String[]{Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION};
    }

    /** 스캔과 정밀 GPS에 필요한 권한이 모두 허용됐는가 */
    public static boolean granted(Context context) {
        if (!has(context, Manifest.permission.ACCESS_FINE_LOCATION)) return false;
        return Build.VERSION.SDK_INT < Build.VERSION_CODES.S || has(context, Manifest.permission.BLUETOOTH_SCAN);
    }

    /** 부족한 권한을 요청한다. 결과는 Activity의 onRequestPermissionsResult로 가지만, Core는 화면 복귀 때 다시 확인한다. */
    public static void requestIfMissing(Activity activity) {
        if (!granted(activity)) activity.requestPermissions(requested(), REQUEST_CODE);
    }

    private static boolean has(Context context, String permission) {
        return context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }
}
