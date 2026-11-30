package kr.ac.cbnu.senseloop.corebridge;

import android.content.Context;
import android.os.SystemClock;
import android.provider.Settings;

import com.senseloop.core.integration.MonotonicClock;

/**
 * Core가 쓰는 단조 시계와 부팅 식별자.
 * 단조 시계: SystemClock.elapsedRealtimeNanos(). ScanResult.getTimestampNanos()·Location.getElapsedRealtimeNanos()와 같은 기준이다.
 * 부팅 식별자: Settings.Global.BOOT_COUNT(API 24+). 재부팅하면 값이 바뀌어 이전 기준점을 이어 쓰지 않게 한다(API v1.3 §5).
 *   값을 읽지 못하면 "부팅 시각(벽시계 − 경과)"을 분 단위로 내림한 값을 쓴다. 이 대체값은 사용자가 시계를 바꾸면 달라질 수 있다(불확실, Core 결정).
 */
final class AndroidClock implements MonotonicClock {
    private final String bootId;

    AndroidClock(Context context) {
        this.bootId = readBootId(context);
    }

    @Override public long elapsedRealtimeNanos() { return SystemClock.elapsedRealtimeNanos(); }

    @Override public String bootId() { return bootId; }

    static String readBootId(Context context) {
        int count = Settings.Global.getInt(context.getContentResolver(), Settings.Global.BOOT_COUNT, -1);
        if (count >= 0) return "boot-" + count;
        long bootMinute = (System.currentTimeMillis() - SystemClock.elapsedRealtime()) / 60_000L;
        return "boot-at-" + bootMinute;
    }
}
