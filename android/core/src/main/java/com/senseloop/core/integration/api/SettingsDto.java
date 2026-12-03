package com.senseloop.core.integration.api;

/** 시작 응답·원세션 조회의 공개 settings (Backend API v1.3 §4). 엄격 GPS 수치는 들어 있지 않다. */
public final class SettingsDto {
    public String version;
    public String ruleVersion;
    public Long gpsDeadlineMs;
    public Long activeLimitMs;
    public Long submissionGraceMs;
    public Integer startRadiusMeters;
    public Integer startAccuracyMeters;
    public Long maxFixAgeMs;
    public Long minScanMs;
    public Integer initialHp;
    public Integer baseDamagePerSecond;
    public Long minBonusHitIntervalMs;
    public Integer pickaxeLevel;
    public Integer bonusHitDamage;
}
