package com.senseloop.core.session;

import java.util.Collections;
import java.util.List;

/**
 * 완료 조건이 성립한 순간에 고정한 게임·시간 근거 (Backend API v1.3 §6 완료 근거 제출의 일부).
 *
 * 무엇인지: 완료 근거 JSON 중 5단계가 정할 수 있는 값이다. 조건 성립 시각(conditionMetOffsetMs) 기준으로 모두 잘라 둔다.
 * 왜 조건 성립 시각에서 자르는지: API 예시(s1·s2)처럼 total·intervals·manifest 범위가 조건 성립 시각에서 끝나야 하고,
 *   조건 성립 뒤 새 활동은 인정하지 않기 때문이다(FR-30, API v1.3 §6 observationManifest).
 *
 * 들어 있지 않은 것(6단계 몫): settingsVersion·ruleVersion·coreRuleVersion(세션 저장값), evidencePersistedOffsetMs, GPS_PENDING 관측 eventId,
 *   observationManifest.complete, gpsFixes·deviceEvents의 직렬화, researchUploads[]. 그리고 단말 영속 저장 자체.
 */
public final class CompletionSnapshot {
    private final OutcomeClaim claim;
    private final long conditionMetOffsetMs;
    private final long activeAnchorAtEpochMs;
    private final long totalValidScanMs;
    private final long qualifiedNegativeScanMs;
    private final long miningActiveMs;
    private final int finalHp;
    private final boolean targetObserved;
    private final boolean preActiveTargetObserved;
    private final boolean activeQualifiedTargetObserved;
    private final List<String> activeObservedEventIds;
    private final List<BonusHit> bonusHits;
    private final List<GpsInterval> gpsIntervals;
    private final Double lastValidTemperatureCelsius;
    private final String lastValidTemperatureMeasurementId;

    CompletionSnapshot(OutcomeClaim claim, long conditionMetOffsetMs, long activeAnchorAtEpochMs,
                       long totalValidScanMs, long qualifiedNegativeScanMs,
                       long miningActiveMs, int finalHp, boolean targetObserved, boolean preActiveTargetObserved,
                       boolean activeQualifiedTargetObserved, List<String> activeObservedEventIds,
                       List<BonusHit> bonusHits, List<GpsInterval> gpsIntervals,
                       Double lastValidTemperatureCelsius, String lastValidTemperatureMeasurementId) {
        this.claim = claim;
        this.conditionMetOffsetMs = conditionMetOffsetMs;
        this.activeAnchorAtEpochMs = activeAnchorAtEpochMs;
        this.totalValidScanMs = totalValidScanMs;
        this.qualifiedNegativeScanMs = qualifiedNegativeScanMs;
        this.miningActiveMs = miningActiveMs;
        this.finalHp = finalHp;
        this.targetObserved = targetObserved;
        this.preActiveTargetObserved = preActiveTargetObserved;
        this.activeQualifiedTargetObserved = activeQualifiedTargetObserved;
        this.activeObservedEventIds = Collections.unmodifiableList(activeObservedEventIds);
        this.bonusHits = Collections.unmodifiableList(bonusHits);
        this.gpsIntervals = Collections.unmodifiableList(gpsIntervals);
        this.lastValidTemperatureCelsius = lastValidTemperatureCelsius;
        this.lastValidTemperatureMeasurementId = lastValidTemperatureMeasurementId;
    }

    /** API outcomeClaim. */
    public OutcomeClaim getClaim() { return claim; }
    /** API conditionMetOffsetMs. observationManifest.sealedAtOffsetMs에도 같은 값을 쓴다. */
    public long getConditionMetOffsetMs() { return conditionMetOffsetMs; }
    /** API activeAnchorAt (ACTIVE의 phaseAnchorAt). */
    public long getActiveAnchorAtEpochMs() { return activeAnchorAtEpochMs; }
    /** API totalValidScanMs. */
    public long getTotalValidScanMs() { return totalValidScanMs; }
    /** API qualifiedNegativeScanMs. 대상을 관측한 시각 뒤로는 늘지 않은 값이다(API v1.3 §6). */
    public long getQualifiedNegativeScanMs() { return qualifiedNegativeScanMs; }
    /** API miningActiveMs. HP가 0이 되기 전까지의 일반 유효시간, 즉 기본 피해를 만든 시간이다. */
    public long getMiningActiveMs() { return miningActiveMs; }
    /** API finalHp. 조건 성립 시각의 표시 HP이며 완료 조건상 0이다. */
    public int getFinalHp() { return finalHp; }
    /** API targetObserved. 세션 전체(GPS_PENDING 포함)에서 대상을 관측했는가. */
    public boolean isTargetObserved() { return targetObserved; }
    /** API preActiveTargetObserved. */
    public boolean isPreActiveTargetObserved() { return preActiveTargetObserved; }
    /** API activeQualifiedTargetObserved. Core가 본 후보이며 최종 자격은 서버가 정한다. */
    public boolean isActiveQualifiedTargetObserved() { return activeQualifiedTargetObserved; }
    /**
     * 조건 성립 시각까지의 ACTIVE 대상 관측 eventId(오프셋 순). 적격·비적격·파싱 실패를 모두 넣는다.
     * API observedEventIds·manifest.eventIds에는 6단계에서 GPS_PENDING 관측 eventId를 앞에 더한다.
     */
    public List<String> getActiveObservedEventIds() { return activeObservedEventIds; }
    /** API bonusHits[] (eventId, offsetMs). */
    public List<BonusHit> getBonusHits() { return bonusHits; }
    /** API gpsIntervals[]. 조건 성립 시각에서 끝난다. */
    public List<GpsInterval> getGpsIntervals() { return gpsIntervals; }
    /**
     * 조건 성립 시각까지의 ACTIVE 적격 관측 중 마지막 유효 온도(℃). 없으면 null이고, 이때 기능2가 EARTH를 적용한다(FR-47).
     * 최종 속성 판정은 서버가 검증·저장한 관측 A로 다시 한다.
     */
    public Double getLastValidTemperatureCelsius() { return lastValidTemperatureCelsius; }
    public String getLastValidTemperatureMeasurementId() { return lastValidTemperatureMeasurementId; }
}
