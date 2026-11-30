package com.senseloop.core.session.api;

import java.util.Collections;
import java.util.List;

/**
 * Backend API v1.3 §6 완료 근거 제출 본문(POST /api/v1/attempts/{sessionId}/submissions).
 *
 * evidencePersistedOffsetMs가 null인 객체는 "봉인본"이다. 단말 저장 1단계에서만 쓰고 서버로 보내지 않는다.
 * 서버로 보내는 본문은 SubmissionJson.write()로 한 번만 만든 문자열이며, 재제출 때도 그 문자열을 그대로 보낸다(§6).
 */
public final class CompletionSubmissionDto {
    public final String settingsVersion;
    public final String ruleVersion;
    public final String coreRuleVersion;
    public final String activeAnchorAt;
    public final String outcomeClaim;
    public final long conditionMetOffsetMs;
    /** null이면 봉인본(아직 영속 저장 완료 시각을 모름). */
    public final Long evidencePersistedOffsetMs;
    public final long totalValidScanMs;
    public final long qualifiedNegativeScanMs;
    public final long miningActiveMs;
    public final int finalHp;
    public final boolean targetObserved;
    public final boolean preActiveTargetObserved;
    public final boolean activeQualifiedTargetObserved;
    public final List<String> observedEventIds;
    public final List<GpsIntervalDto> gpsIntervals;
    public final ObservationManifestDto observationManifest;
    public final List<BonusHitDto> bonusHits;
    public final List<ResearchUploadDto> researchUploads;
    public final List<GpsFixDto> gpsFixes;
    public final List<DeviceEventDto> deviceEvents;

    CompletionSubmissionDto(String settingsVersion, String ruleVersion, String coreRuleVersion, String activeAnchorAt,
                            String outcomeClaim, long conditionMetOffsetMs, Long evidencePersistedOffsetMs,
                            long totalValidScanMs, long qualifiedNegativeScanMs, long miningActiveMs, int finalHp,
                            boolean targetObserved, boolean preActiveTargetObserved,
                            boolean activeQualifiedTargetObserved, List<String> observedEventIds,
                            List<GpsIntervalDto> gpsIntervals, ObservationManifestDto observationManifest,
                            List<BonusHitDto> bonusHits, List<ResearchUploadDto> researchUploads,
                            List<GpsFixDto> gpsFixes, List<DeviceEventDto> deviceEvents) {
        this.settingsVersion = settingsVersion;
        this.ruleVersion = ruleVersion;
        this.coreRuleVersion = coreRuleVersion;
        this.activeAnchorAt = activeAnchorAt;
        this.outcomeClaim = outcomeClaim;
        this.conditionMetOffsetMs = conditionMetOffsetMs;
        this.evidencePersistedOffsetMs = evidencePersistedOffsetMs;
        this.totalValidScanMs = totalValidScanMs;
        this.qualifiedNegativeScanMs = qualifiedNegativeScanMs;
        this.miningActiveMs = miningActiveMs;
        this.finalHp = finalHp;
        this.targetObserved = targetObserved;
        this.preActiveTargetObserved = preActiveTargetObserved;
        this.activeQualifiedTargetObserved = activeQualifiedTargetObserved;
        this.observedEventIds = Collections.unmodifiableList(observedEventIds);
        this.gpsIntervals = Collections.unmodifiableList(gpsIntervals);
        this.observationManifest = observationManifest;
        this.bonusHits = Collections.unmodifiableList(bonusHits);
        this.researchUploads = Collections.unmodifiableList(researchUploads);
        this.gpsFixes = Collections.unmodifiableList(gpsFixes);
        this.deviceEvents = Collections.unmodifiableList(deviceEvents);
    }

    /** 봉인본이면 true. 봉인본은 서버로 보내지 않는다. */
    public boolean isSealedOnly() { return evidencePersistedOffsetMs == null; }
}
