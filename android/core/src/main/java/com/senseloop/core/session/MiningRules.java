package com.senseloop.core.session;

/**
 * 채굴(HP·기본 피해·추가 타격) 수치 묶음 (F3 FR-51~54, 표3A, Backend API v1.3 §4 settings).
 *
 * 무엇인지: 세션 시작 때 서버가 고정한 공개 게임 설정이다. initialHp 60, baseDamagePerSecond 1,
 *   minBonusHitIntervalMs 5000, pickaxeLevel 1~3, bonusHitDamage 2/4/5가 채택 초기값이다.
 * 왜 따로 두는지: 이 값들은 엄격 GPS 수치와 달리 공개 설정이고, 소유자도 기능2(게임)다.
 *   그리고 곡괭이는 시작 때 고정되므로 진행 중 강화가 이 세션의 피해를 바꾸지 않아야 한다(FR-54).
 *   그래서 한 번 만들면 바꿀 수 없는 객체로 둔다.
 */
public final class MiningRules {
    private final int initialHp;
    private final int baseDamagePerSecond;
    private final long minBonusHitIntervalMs;
    private final int pickaxeLevel;
    private final int bonusHitDamage;

    private MiningRules(int initialHp, int baseDamagePerSecond, long minBonusHitIntervalMs,
                        int pickaxeLevel, int bonusHitDamage) {
        if (initialHp <= 0) throw new IllegalArgumentException("initialHp");
        if (baseDamagePerSecond <= 0) throw new IllegalArgumentException("baseDamagePerSecond");
        if (minBonusHitIntervalMs <= 0) throw new IllegalArgumentException("minBonusHitIntervalMs");
        if (pickaxeLevel < 1 || pickaxeLevel > 3) throw new IllegalArgumentException("pickaxeLevel은 1~3: " + pickaxeLevel);
        if (bonusHitDamage <= 0) throw new IllegalArgumentException("bonusHitDamage");
        this.initialHp = initialHp;
        this.baseDamagePerSecond = baseDamagePerSecond;
        this.minBonusHitIntervalMs = minBonusHitIntervalMs;
        this.pickaxeLevel = pickaxeLevel;
        this.bonusHitDamage = bonusHitDamage;
    }

    /**
     * 서버 시작 응답(또는 원세션 조회)의 settings 값으로 만든다.
     * 서버가 고정한 스냅샷이 기준이므로 bonusHitDamage를 등급표로 다시 계산하지 않고 그대로 쓴다.
     */
    public static MiningRules fromSettings(int initialHp, int baseDamagePerSecond, long minBonusHitIntervalMs,
                                           int pickaxeLevel, int bonusHitDamage) {
        return new MiningRules(initialHp, baseDamagePerSecond, minBonusHitIntervalMs, pickaxeLevel, bonusHitDamage);
    }

    /** 채택 초기값(HP 60, 1초당 1HP, 5초 간격)에 곡괭이 등급표 Lv.1/2/3 = 2/4/5HP를 적용한다. */
    public static MiningRules defaults(int pickaxeLevel) {
        return new MiningRules(60, 1, 5_000L, pickaxeLevel, bonusDamageForLevel(pickaxeLevel));
    }

    /** 곡괭이 등급표 (F3 FR-54, API v1.3 §4). */
    public static int bonusDamageForLevel(int pickaxeLevel) {
        switch (pickaxeLevel) {
            case 1: return 2;
            case 2: return 4;
            case 3: return 5;
            default: throw new IllegalArgumentException("pickaxeLevel은 1~3: " + pickaxeLevel);
        }
    }

    public int getInitialHp() { return initialHp; }
    public int getBaseDamagePerSecond() { return baseDamagePerSecond; }
    public long getMinBonusHitIntervalMs() { return minBonusHitIntervalMs; }
    public int getPickaxeLevel() { return pickaxeLevel; }
    public int getBonusHitDamage() { return bonusHitDamage; }

    /** 시작 HP를 1/1000 HP 단위로. */
    long initialHpMilli() { return initialHp * 1000L; }
}
