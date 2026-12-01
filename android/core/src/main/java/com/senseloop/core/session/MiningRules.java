package com.senseloop.core.session;

/**
 * 채굴(HP·곡괭이 DPS·BLE 타격 연출 간격) 수치 묶음 (Backend API v1.3 §4 settings·§6, F2 FR-09~13).
 *
 * 무엇인지: 세션 시작 때 서버가 고정한 공개 게임 설정이다. 현행 채택값은 initialHp 75,
 *   miningDamageUnitsPerMs Lv.1/2/3 = 10/12/14, minBleAnimationIntervalMs 5000이다.
 * 단위: 1 HP = 10,000 HP단위다. 그래서 10/12/14 HP단위/ms는 1.0/1.2/1.4 HP/초다.
 *   settings가 정수만 담을 수 있어서 소수 DPS를 이렇게 정수로 나타낸다(API §4 표).
 * 왜 따로 두는지: 이 값들은 엄격 GPS 수치와 달리 공개 설정이다. 그리고 곡괭이는 시작 때 고정되므로
 *   진행 중 강화가 이 세션의 피해를 바꾸지 않아야 한다. 그래서 한 번 만들면 바꿀 수 없는 객체로 둔다.
 */
public final class MiningRules {
    /** 1 HP를 나타내는 HP단위 수 (API §4·§6). */
    public static final long UNITS_PER_HP = 10_000L;

    private final int initialHp;
    private final int miningDamageUnitsPerMs;
    private final long minBleAnimationIntervalMs;
    private final int pickaxeLevel;

    private MiningRules(int initialHp, int miningDamageUnitsPerMs, long minBleAnimationIntervalMs, int pickaxeLevel) {
        if (initialHp <= 0) throw new IllegalArgumentException("initialHp");
        if (miningDamageUnitsPerMs <= 0) throw new IllegalArgumentException("miningDamageUnitsPerMs");
        if (minBleAnimationIntervalMs <= 0) throw new IllegalArgumentException("minBleAnimationIntervalMs");
        if (pickaxeLevel < 1 || pickaxeLevel > 3) throw new IllegalArgumentException("pickaxeLevel은 1~3: " + pickaxeLevel);
        this.initialHp = initialHp;
        this.miningDamageUnitsPerMs = miningDamageUnitsPerMs;
        this.minBleAnimationIntervalMs = minBleAnimationIntervalMs;
        this.pickaxeLevel = pickaxeLevel;
    }

    /**
     * 서버 시작 응답(또는 원세션 조회)의 settings 값으로 만든다.
     * 서버가 고정한 스냅샷이 기준이므로 DPS를 레벨표로 다시 계산하지 않고 그대로 쓴다.
     */
    public static MiningRules fromSettings(int initialHp, int miningDamageUnitsPerMs, long minBleAnimationIntervalMs,
                                           int pickaxeLevel) {
        return new MiningRules(initialHp, miningDamageUnitsPerMs, minBleAnimationIntervalMs, pickaxeLevel);
    }

    /** 현행 채택값(HP 75, 5초 연출 간격)에 곡괭이 레벨표 10/12/14 HP단위/ms를 적용한다. */
    public static MiningRules defaults(int pickaxeLevel) {
        return new MiningRules(75, damageUnitsPerMsForLevel(pickaxeLevel), 5_000L, pickaxeLevel);
    }

    /** 곡괭이 레벨표 (API §4·§7): Lv.1/2/3 = 10/12/14 HP단위/ms = 1.0/1.2/1.4 HP/초. */
    public static int damageUnitsPerMsForLevel(int pickaxeLevel) {
        switch (pickaxeLevel) {
            case 1: return 10;
            case 2: return 12;
            case 3: return 14;
            default: throw new IllegalArgumentException("pickaxeLevel은 1~3: " + pickaxeLevel);
        }
    }

    public int getInitialHp() { return initialHp; }
    public int getMiningDamageUnitsPerMs() { return miningDamageUnitsPerMs; }
    /** BLE 타격 연출의 최소 간격(ms). 연출은 피해를 주지 않는다. */
    public long getMinBleAnimationIntervalMs() { return minBleAnimationIntervalMs; }
    public int getPickaxeLevel() { return pickaxeLevel; }

    /** 시작 HP를 HP단위로. 예: 75 HP → 750,000단위. */
    public long initialHpUnits() { return initialHp * UNITS_PER_HP; }

    /**
     * HP 0 경계: HP가 0이 되는 일반 유효 채굴시간(ms). (10000 × initialHp) ÷ DPS를 올림한 정수다(API §6).
     * 예: 75 HP에서 Lv.1/2/3은 75000/62500/53572ms다.
     */
    public long hpZeroMiningMs() {
        long units = initialHpUnits();
        return (units + miningDamageUnitsPerMs - 1) / miningDamageUnitsPerMs;
    }
}
