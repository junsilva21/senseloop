package com.senseloop.core.session;

/**
 * 위치 표본 하나를 일반·엄격 GPS 조건으로 판정한다 (F3 FR-17~19·22).
 *
 * 모든 경계는 양끝을 포함한다. 예를 들어 d=50.000m, accuracy=30.000m, age=30.000초는 일반 GPS에 들어간다.
 * 비교 전에 반올림하지 않는다. 그래서 표시값 반올림이 판정을 바꾸지 않는다.
 */
public final class GpsJudge {
    private GpsJudge() {}

    /** 거리·정확도 값 자체가 판정에 쓸 수 있는 수인가 (유한하고 0 이상). FR-15. */
    public static boolean isUsableMeasurement(double distanceMeters, double accuracyMeters) {
        return isFiniteNonNegative(distanceMeters) && isFiniteNonNegative(accuracyMeters);
    }

    /** 일반 GPS: 0 ≤ age ≤ 30초, d ≤ 50m, accuracy ≤ 30m. FR-17·18. */
    public static boolean isGeneral(CoreRules rules, double distanceMeters, double accuracyMeters, long ageMs) {
        return isUsableMeasurement(distanceMeters, accuracyMeters)
                && isFresh(rules, ageMs)
                && distanceMeters <= rules.getGeneralRadiusMeters()
                && accuracyMeters <= rules.getGeneralAccuracyMeters();
    }

    /**
     * 엄격 GPS: 일반 GPS이면서 accuracy ≤ 20m, 같은 표본의 d + accuracy ≤ 40m. FR-19.
     * d와 accuracy는 반드시 같은 표본의 값이어야 한다. 서로 다른 표본을 더하지 않는다.
     */
    public static boolean isStrict(CoreRules rules, double distanceMeters, double accuracyMeters, long ageMs) {
        return isGeneral(rules, distanceMeters, accuracyMeters, ageMs)
                && accuracyMeters <= rules.getStrictAccuracyMeters()
                && distanceMeters + accuracyMeters <= rules.getStrictDistancePlusAccuracyMeters();
    }

    /**
     * 실제 일반 반경 이탈: 신선하고(age ≤ 30초) accuracy ≤ 30m인 표본에서 d > 50m. FR-22.
     * accuracy가 30m를 넘거나 오래된 표본은 반경 밖으로 보여도 이탈로 확정하지 않는다(품질 정지로 다룬다).
     */
    public static boolean isActualExit(CoreRules rules, double distanceMeters, double accuracyMeters, long ageMs) {
        return isUsableMeasurement(distanceMeters, accuracyMeters)
                && isFresh(rules, ageMs)
                && accuracyMeters <= rules.getGeneralAccuracyMeters()
                && distanceMeters > rules.getGeneralRadiusMeters();
    }

    static boolean isFresh(CoreRules rules, long ageMs) {
        return ageMs >= 0 && ageMs <= rules.getMaxFixAgeMs();
    }

    private static boolean isFiniteNonNegative(double v) {
        return !Double.isNaN(v) && !Double.isInfinite(v) && v >= 0;
    }
}
