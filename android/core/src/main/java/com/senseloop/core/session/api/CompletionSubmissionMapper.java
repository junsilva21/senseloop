package com.senseloop.core.session.api;

import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.session.BonusHit;
import com.senseloop.core.session.CompletionSnapshot;
import com.senseloop.core.session.DeviceEvent;
import com.senseloop.core.session.GpsFixRecord;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.PhaseTimeline;
import com.senseloop.core.session.ResearchUploadState;
import com.senseloop.core.session.SessionContext;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * 5단계의 CompletionSnapshot에 세션 저장값을 더해 Backend API v1.3 §6 완료 근거 본문을 만든다 (F3 FR-63·64).
 *
 * 무엇인지: CompletionSnapshot에 없는 값(세 버전, GPS_PENDING 관측 eventId, manifest, gpsFixes·deviceEvents,
 *   researchUploads[], evidencePersistedOffsetMs)을 채우는 변환기다.
 * 왜 따로 두는지: 본문의 모든 값이 조건 성립 시각(sealedAtOffsetMs)에서 끝나야 서버 대조를 통과한다.
 *   그래서 자르는 기준을 한곳에 모았다. 예를 들어 조건 성립 뒤에 들어온 위치 표본은 gpsFixes에 넣지 않는다.
 * 어떻게 동작하는지(Core가 정한 처리, 자료에는 없음):
 *   - observedEventIds = GPS_PENDING 관측 eventId(받은 순서) + ACTIVE 관측 eventId(오프셋 순). manifest.eventIds도 같다.
 *   - gpsFixes = ACTIVE 표본 중 sampledOffsetMs ≤ 조건 성립 시각인 것 전부. 구간에 쓰이지 않은 품질 불량 표본도 넣는다.
 *     구간이 왜 끊겼는지 서버가 볼 수 있게 하기 위해서다. GPS_PENDING 표본(p0, p1, …)은 기준점이 달라 넣지 않는다.
 *   - deviceEvents = ACTIVE 기기 상태 기록 중 offsetMs ≤ 조건 성립 시각인 것. 첫 원소는 항상 오프셋 0의 초기 상태다(§6).
 *   - manifest.complete = true. 호출한 쪽이 GPS_PENDING 관측 eventId를 빠짐없이 넘겼다는 전제다.
 *   - researchUploads[]는 원측정 시각 → clientUploadId 순으로 정렬한다(§6). 시각은 ms 숫자로 비교한다.
 *     RFC 3339 문자열을 그대로 비교하면 "…29.500Z"가 "…29Z"보다 앞에 오는 문제가 있어서다.
 */
public final class CompletionSubmissionMapper {
    private CompletionSubmissionMapper() {}

    /**
     * @param ctx                       시작 응답에서 받은 세션 고정값
     * @param snapshot                  MiningSession.completionSnapshot()의 결과
     * @param activeTimeline            snapshot을 만든 ACTIVE 타임라인(MiningSession.getTimeline())
     * @param pendingObservedEventIds   GPS_PENDING에서 기록한 대상 관측 eventId 전부. 관측이 없었으면 빈 목록
     * @param researchUploads           동결 순간의 Research 항목 상태. 없으면 빈 목록
     * @param evidencePersistedOffsetMs 단말 영속 저장을 마친 순간의 ACTIVE 오프셋. 봉인본을 만들 때는 null
     * @throws IllegalArgumentException 값들이 서로 맞지 않을 때(아래 검사)
     */
    public static CompletionSubmissionDto toDto(SessionContext ctx, CompletionSnapshot snapshot,
                                                PhaseTimeline activeTimeline, List<String> pendingObservedEventIds,
                                                List<ResearchUploadState> researchUploads,
                                                Long evidencePersistedOffsetMs) {
        if (ctx == null || snapshot == null || activeTimeline == null
                || pendingObservedEventIds == null || researchUploads == null) {
            throw new IllegalArgumentException("필수 인자 누락");
        }
        if (activeTimeline.getClock().getPhase() != Phase.ACTIVE
                || activeTimeline.getClock().getPhaseAnchorAtEpochMs() != snapshot.getActiveAnchorAtEpochMs()) {
            throw new IllegalArgumentException("snapshot을 만든 ACTIVE 타임라인이 아니다");
        }
        final long sealedAt = snapshot.getConditionMetOffsetMs();
        if (evidencePersistedOffsetMs != null && evidencePersistedOffsetMs < sealedAt) {
            throw new IllegalArgumentException("근거 저장 시각이 조건 성립 시각보다 이르다");
        }

        // GPS_PENDING 관측 eventId와 preActiveTargetObserved는 같은 사실을 말해야 한다.
        if (snapshot.isPreActiveTargetObserved() == pendingObservedEventIds.isEmpty()) {
            throw new IllegalArgumentException(snapshot.isPreActiveTargetObserved()
                    ? "GPS_PENDING 관측이 있었는데 eventId가 없다(manifest가 불완전해진다)"
                    : "GPS_PENDING 관측 eventId가 있는데 ACTIVE 타임라인은 pre_active 관측을 모른다");
        }
        List<String> observed = new ArrayList<String>();
        Set<String> seen = new HashSet<String>();
        for (String id : pendingObservedEventIds) addUnique(observed, seen, id);
        for (String id : snapshot.getActiveObservedEventIds()) addUnique(observed, seen, id);

        List<GpsFixRecord> fixes = new ArrayList<GpsFixRecord>();
        for (GpsFixRecord f : activeTimeline.getFixes()) {
            if (f.getSampledOffsetMs() <= sealedAt) fixes.add(f);
        }
        List<DeviceEvent> devices = new ArrayList<DeviceEvent>();
        for (DeviceEvent e : activeTimeline.getDeviceEvents()) {
            if (e.getOffsetMs() <= sealedAt) devices.add(e);
        }

        List<BonusHitDto> hits = new ArrayList<BonusHitDto>();
        for (BonusHit h : snapshot.getBonusHits()) hits.add(new BonusHitDto(h.getEventId(), h.getOffsetMs()));

        return new CompletionSubmissionDto(
                ctx.getSettingsVersion(),
                ctx.getRuleVersion(),
                ctx.getCoreRuleVersion(),
                ApiFormats.rfc3339UtcMillis(snapshot.getActiveAnchorAtEpochMs()),
                snapshot.getClaim().name(),
                sealedAt,
                evidencePersistedOffsetMs,
                snapshot.getTotalValidScanMs(),
                snapshot.getQualifiedNegativeScanMs(),
                snapshot.getMiningActiveMs(),
                snapshot.getFinalHp(),
                snapshot.isTargetObserved(),
                snapshot.isPreActiveTargetObserved(),
                snapshot.isActiveQualifiedTargetObserved(),
                observed,
                SessionDtoMapper.toIntervalDtos(snapshot.getGpsIntervals()),
                new ObservationManifestDto(true, new ArrayList<String>(observed), sealedAt),
                hits,
                toResearchDtos(researchUploads),
                SessionDtoMapper.toFixDtos(fixes),
                SessionDtoMapper.toDeviceEventDtos(devices));
    }

    private static void addUnique(List<String> out, Set<String> seen, String id) {
        if (id == null || id.isEmpty()) throw new IllegalArgumentException("빈 eventId");
        if (!seen.add(id)) throw new IllegalArgumentException("eventId 중복: " + id);
        out.add(id);
    }

    static List<ResearchUploadDto> toResearchDtos(List<ResearchUploadState> uploads) {
        List<ResearchUploadState> sorted = new ArrayList<ResearchUploadState>(uploads);
        Set<String> ids = new HashSet<String>();
        for (ResearchUploadState u : sorted) {
            if (u == null) throw new IllegalArgumentException("null Research 항목");
            if (!ids.add(u.getClientUploadId())) {
                throw new IllegalArgumentException("clientUploadId 중복: " + u.getClientUploadId());
            }
        }
        Collections.sort(sorted, new Comparator<ResearchUploadState>() {
            @Override
            public int compare(ResearchUploadState a, ResearchUploadState b) {
                if (a.getMeasuredAtEpochMs() != b.getMeasuredAtEpochMs()) {
                    return a.getMeasuredAtEpochMs() < b.getMeasuredAtEpochMs() ? -1 : 1;
                }
                return a.getClientUploadId().compareTo(b.getClientUploadId());
            }
        });
        List<ResearchUploadDto> out = new ArrayList<ResearchUploadDto>();
        for (ResearchUploadState u : sorted) {
            out.add(new ResearchUploadDto(u.getClientUploadId(), u.getMeasurementId(),
                    ApiFormats.rfc3339UtcMillis(u.getMeasuredAtEpochMs()), u.getStatusRevision(),
                    u.getStatus().name(), ApiFormats.rfc3339UtcMillis(u.getReportedAtEpochMs()), u.getRecordId()));
        }
        return out;
    }
}
