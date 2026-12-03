package com.senseloop.core.integration;

/**
 * 서버 시각 문자열(RFC 3339)을 epoch ms로 바꾼다.
 *
 * 왜 직접 만들었는지: Core 모듈은 java.time을 쓰지 않는다(3단계부터 지킨 규칙, 인수인계 Q-16).
 * 받는 형식: yyyy-MM-ddTHH:mm:ss, 소수 초(선택), Z 또는 ±HH:MM. 예: 2026-11-22T05:59:50Z, 2026-11-22T14:59:50.250+09:00
 */
public final class Rfc3339 {
    private Rfc3339() {}

    /** 형식이 틀리면 IllegalArgumentException. null이면 null. */
    public static Long parseEpochMs(String text) {
        if (text == null) return null;
        String s = text.trim();
        if (s.length() < 20 || s.charAt(4) != '-' || s.charAt(7) != '-' || (s.charAt(10) != 'T' && s.charAt(10) != 't')
                || s.charAt(13) != ':' || s.charAt(16) != ':') {
            throw new IllegalArgumentException("RFC 3339 형식이 아니다: " + text);
        }
        int year = num(s, 0, 4), month = num(s, 5, 7), day = num(s, 8, 10);
        int hour = num(s, 11, 13), minute = num(s, 14, 16), second = num(s, 17, 19);
        if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59) {
            throw new IllegalArgumentException("시각 값 범위 오류: " + text);
        }
        int i = 19;
        long millis = 0;
        if (i < s.length() && s.charAt(i) == '.') {
            int start = ++i;
            while (i < s.length() && Character.isDigit(s.charAt(i))) i++;
            if (i == start) throw new IllegalArgumentException("소수 초 오류: " + text);
            String frac = (s.substring(start, i) + "000").substring(0, 3); // ms 아래는 버린다
            millis = Integer.parseInt(frac);
        }
        if (i >= s.length()) throw new IllegalArgumentException("시간대 없음: " + text);
        long offsetMs;
        char z = s.charAt(i);
        if ((z == 'Z' || z == 'z') && i == s.length() - 1) {
            offsetMs = 0;
        } else if ((z == '+' || z == '-') && s.length() == i + 6 && s.charAt(i + 3) == ':') {
            int oh = num(s, i + 1, i + 3), om = num(s, i + 4, i + 6);
            if (oh > 23 || om > 59) throw new IllegalArgumentException("시간대 오류: " + text);
            offsetMs = (oh * 60L + om) * 60_000L * (z == '+' ? 1 : -1);
        } else {
            throw new IllegalArgumentException("시간대 오류: " + text);
        }
        long days = daysFromCivil(year, month, day);
        long local = ((days * 24 + hour) * 60 + minute) * 60_000L + second * 1000L + millis;
        return local - offsetMs;
    }

    private static int num(String s, int from, int to) {
        int v = 0;
        for (int k = from; k < to; k++) {
            char c = s.charAt(k);
            if (c < '0' || c > '9') throw new IllegalArgumentException("숫자가 아니다: " + s);
            v = v * 10 + (c - '0');
        }
        return v;
    }

    /** 1970-01-01부터의 날짜 수 (proleptic Gregorian, Howard Hinnant의 civil 알고리즘). */
    static long daysFromCivil(long y, long m, long d) {
        y -= m <= 2 ? 1 : 0;
        long era = (y >= 0 ? y : y - 399) / 400;
        long yoe = y - era * 400;
        long doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
        long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        return era * 146097 + doe - 719468;
    }
}
