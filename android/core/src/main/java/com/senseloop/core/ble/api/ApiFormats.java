package com.senseloop.core.ble.api;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

/**
 * 서버로 보낼 값의 문자열 형식 (Backend API v1.2 §1).
 *
 * 자료에는 없지만, java.util.Base64와 java.time은 Android API 26 이상에서만 쓸 수 있다.
 * 최소 지원 Android 버전(Q-16)이 아직 정해지지 않았으므로 두 기능을 직접 구현하거나 오래된 API로 만든다.
 */
public final class ApiFormats {
    private ApiFormats() {}

    private static final char[] BASE64 =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".toCharArray();
    private static final String BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb";

    /** 표준 Base64(RFC 4648, '=' 채움, 줄바꿈 없음). */
    public static String base64(byte[] data) {
        StringBuilder sb = new StringBuilder((data.length + 2) / 3 * 4);
        for (int i = 0; i < data.length; i += 3) {
            int b0 = data[i] & 0xFF;
            int b1 = i + 1 < data.length ? data[i + 1] & 0xFF : 0;
            int b2 = i + 2 < data.length ? data[i + 2] & 0xFF : 0;
            sb.append(BASE64[b0 >>> 2]);
            sb.append(BASE64[((b0 & 0x03) << 4) | (b1 >>> 4)]);
            sb.append(i + 1 < data.length ? BASE64[((b1 & 0x0F) << 2) | (b2 >>> 6)] : '=');
            sb.append(i + 2 < data.length ? BASE64[b2 & 0x3F] : '=');
        }
        return sb.toString();
    }

    /** epoch 초를 RFC 3339 UTC 문자열로 바꾼다. 예: 1795327229 → "2026-11-22T06:00:29Z". */
    public static String rfc3339UtcSeconds(long epochSeconds) {
        // SimpleDateFormat은 스레드 안전하지 않으므로 호출마다 만든다.
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(epochSeconds * 1000L));
    }

    /**
     * epoch ms를 RFC 3339 UTC 문자열로 바꾼다. ms가 0이면 초까지만, 아니면 소수점 세 자리까지 쓴다.
     * 예: 1795327230000 → "2026-11-22T06:00:30Z", 1795327230250 → "2026-11-22T06:00:30.250Z".
     */
    public static String rfc3339UtcMillis(long epochMs) {
        String pattern = epochMs % 1000L == 0 ? "yyyy-MM-dd'T'HH:mm:ss'Z'" : "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'";
        SimpleDateFormat f = new SimpleDateFormat(pattern, Locale.ROOT);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(epochMs));
    }

    /**
     * 128비트 UUID 문자열을 서버 표기로 바꾼다 (Core 결정, 인수인계 10.4 #6).
     * Bluetooth Base UUID에 속하는 16비트 값은 v1.2 예시처럼 대문자 4자리("181A"),
     * 32비트 값은 대문자 8자리, 나머지는 소문자 128비트 그대로 보낸다.
     */
    public static String shortUuid(String uuid128) {
        String u = uuid128.toLowerCase(Locale.ROOT);
        if (u.length() == 36 && u.endsWith(BASE_UUID_SUFFIX)) {
            String head = u.substring(0, 8);
            if (head.startsWith("0000")) return head.substring(4).toUpperCase(Locale.ROOT);
            return head.toUpperCase(Locale.ROOT);
        }
        return u;
    }
}
