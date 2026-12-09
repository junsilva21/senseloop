package com.senseloop.core.integration.api;

/**
 * 시작 응답·원세션 조회의 공개 settings (Backend API v1.3 §4, 2026-12-01). 엄격 GPS 수치는 들어 있지 않다.
 * 예전 baseDamagePerSecond·minBonusHitIntervalMs·bonusHitDamage는 없어졌다.
 */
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
    public Integer pickaxeLevel;
    /** 곡괭이 DPS. HP단위/ms(1 HP = 10,000단위). Lv.1/2/3 = 10/12/14 */
    public Integer miningDamageUnitsPerMs;
    /** 로컬 BLE 타격 연출의 최소 간격(ms) */
    public Long minBleAnimationIntervalMs;
}
