package com.senseloop.core.session;

/**
 * 한 시점의 HP (F3 FR-51). HP = max(0, 60 − 기본 피해 − 추가 피해).
 *
 * 내부 값은 1/1000 HP 단위다. 그래서 일반 유효시간 1ms가 기본 피해 1/1000 HP가 된다.
 * 이렇게 하면 0.5초 같은 초 미만 유효시간도 버리지 않고, HP 0이 되는 순간이 ms 단위로 정확해진다.
 * 화면 표시용 정수 HP는 올림한 값이다(예: 내부 0.001HP → 표시 1HP). 그래서 표시가 0이면 내부도 정확히 0이다.
 * 초 미만 피해 표현은 앱·서버 공동 설계 대상이다(FR-51 3항). 이 단위는 Core가 정한 것이다(자료에는 없음).
 */
public final class HpState {
    private final long hpMilli;
    private final long baseDamageMilli;
    private final int bonusDamage;
    private final int bonusHitCount;

    HpState(long hpMilli, long baseDamageMilli, int bonusDamage, int bonusHitCount) {
        this.hpMilli = hpMilli;
        this.baseDamageMilli = baseDamageMilli;
        this.bonusDamage = bonusDamage;
        this.bonusHitCount = bonusHitCount;
    }

    /** 남은 HP(1/1000 HP). 0 미만이 되지 않는다. */
    public long getHpMilli() { return hpMilli; }

    /** 화면·완료 근거 finalHp에 쓰는 정수 HP(올림). */
    public int getDisplayHp() { return (int) ((hpMilli + 999L) / 1000L); }

    public boolean isZero() { return hpMilli == 0L; }

    /** 일반 유효시간에서 나온 기본 피해(1/1000 HP). HP 0을 넘는 부분도 그대로 센다. */
    public long getBaseDamageMilli() { return baseDamageMilli; }

    /** 인정된 추가 타격 피해의 합(HP). */
    public int getBonusDamage() { return bonusDamage; }

    public int getBonusHitCount() { return bonusHitCount; }
}
