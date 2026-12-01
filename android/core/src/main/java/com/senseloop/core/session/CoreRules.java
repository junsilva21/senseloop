package com.senseloop.core.session;

/**
 * Core가 현장 판정에 쓰는 수치 묶음 (F3 표3A, Backend API v1.3 §4).
 *
 * 엄격 GPS 수치(정확도 20m, 거리+정확도 40m, 미관측 70초)는 플레이어 화면·REST 응답·일반 로그에 내보내지 않는다(OP-12).
 * 그래서 이 객체를 문자열로 찍지 않도록 toString()을 두지 않는다.
 * 수치를 바꾸면 version도 바꾸고, 서버 시작 요청의 coreRuleVersion으로 보낸다.
 */
public final class CoreRules {
    /**
     * API v1.3 예시 값. 실제 배포 버전 이름은 팀 설정으로 정한다.
     * v2: HP 75·DPS 단위/ms·엄격 70초·bonusHits 제거(2026-12-01 확정 계약). 서버 신규 시작 버전과 같아야 한다.
     */
    public static final String DEFAULT_VERSION = "ghost-core-v2";

    private final String version;
    private final double generalRadiusMeters;
    private final double generalAccuracyMeters;
    private final long maxFixAgeMs;
    private final double strictAccuracyMeters;
    private final double strictDistancePlusAccuracyMeters;
    private final long minScanMs;
    private final long minNegativeScanMs;
    private final long activeLimitMs;

    public CoreRules(String version, double generalRadiusMeters, double generalAccuracyMeters, long maxFixAgeMs,
                     double strictAccuracyMeters, double strictDistancePlusAccuracyMeters,
                     long minScanMs, long minNegativeScanMs, long activeLimitMs) {
        if (version == null || version.isEmpty()) throw new IllegalArgumentException("version");
        this.version = version;
        this.generalRadiusMeters = generalRadiusMeters;
        this.generalAccuracyMeters = generalAccuracyMeters;
        this.maxFixAgeMs = maxFixAgeMs;
        this.strictAccuracyMeters = strictAccuracyMeters;
        this.strictDistancePlusAccuracyMeters = strictDistancePlusAccuracyMeters;
        this.minScanMs = minScanMs;
        this.minNegativeScanMs = minNegativeScanMs;
        this.activeLimitMs = activeLimitMs;
    }

    /** 채택값: 50m/30m/30초, 20m/40m, 30초/70초, ACTIVE 300초. */
    public static CoreRules defaults() {
        return new CoreRules(DEFAULT_VERSION, 50.0, 30.0, 30_000L, 20.0, 40.0, 30_000L, 70_000L, 300_000L);
    }

    public String getVersion() { return version; }
    public double getGeneralRadiusMeters() { return generalRadiusMeters; }
    public double getGeneralAccuracyMeters() { return generalAccuracyMeters; }
    public long getMaxFixAgeMs() { return maxFixAgeMs; }
    double getStrictAccuracyMeters() { return strictAccuracyMeters; }
    double getStrictDistancePlusAccuracyMeters() { return strictDistancePlusAccuracyMeters; }
    public long getMinScanMs() { return minScanMs; }
    long getMinNegativeScanMs() { return minNegativeScanMs; }
    public long getActiveLimitMs() { return activeLimitMs; }
}
