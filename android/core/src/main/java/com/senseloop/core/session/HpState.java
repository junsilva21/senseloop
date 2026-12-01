package com.senseloop.core.session;

/**
 * 한 시점의 HP (Backend API v1.3 §6, F2 FR-09).
 *
 * 계산식: HP단위 = max(0, 10000 × initialHp − miningActiveMs × miningDamageUnitsPerMs).
 *   miningActiveMs는 그 시점까지의 일반 유효시간과 HP 0 경계 중 작은 값이다. 그래서 HP 0 뒤에는 채굴시간이 늘지 않는다.
 * BLE 추가 피해는 없다. BLE 광고는 타격 연출만 만든다.
 * 화면 표시용 정수 HP는 올림한 값이다(예: 6단위 → 1HP). 그래서 표시가 0이면 내부도 정확히 0이다.
 */
public final class HpState {
    private final long hpUnits;
    private final long miningActiveMs;

    HpState(long hpUnits, long miningActiveMs) {
        this.hpUnits = hpUnits;
        this.miningActiveMs = miningActiveMs;
    }

    /** 남은 HP(HP단위, 1 HP = 10,000). 0 미만이 되지 않는다. */
    public long getHpUnits() { return hpUnits; }

    /** 화면·완료 근거 finalHp에 쓰는 정수 HP(올림). */
    public int getDisplayHp() {
        return (int) ((hpUnits + MiningRules.UNITS_PER_HP - 1) / MiningRules.UNITS_PER_HP);
    }

    public boolean isZero() { return hpUnits == 0L; }

    /** 이 시점까지 피해를 만든 일반 유효 채굴시간(ms). HP 0 경계에서 멈춘다(API miningActiveMs). */
    public long getMiningActiveMs() { return miningActiveMs; }
}
