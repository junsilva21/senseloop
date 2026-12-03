package com.senseloop.core.session.store;

import com.senseloop.core.session.CompletionSnapshot;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.MiningSession;
import com.senseloop.core.session.ResearchUploadState;
import com.senseloop.core.session.SessionContext;
import com.senseloop.core.session.api.CompletionSubmissionDto;
import com.senseloop.core.session.api.CompletionSubmissionMapper;
import com.senseloop.core.session.api.SubmissionJson;

import java.util.List;

/**
 * 완료 조건이 성립한 순간 완료 근거를 단말에 영속 저장하고, 제출할 본문을 한 번만 만든다
 * (F3 FR-63·66, Backend API v1.3 §6 "evidencePersistedOffsetMs", "같은 sessionId의 재제출은 정확히 같은 JSON").
 *
 * 무엇인지: 6단계의 첫 부분이다. MiningSession이 CONDITION_MET을 알리면 이 객체의 freeze()를 부른다.
 * 왜 필요한지: 서버는 두 시각을 따로 본다. 하나는 조건 성립 시각(conditionMetOffsetMs), 다른 하나는 단말 영속 저장을
 *   마친 시각(evidencePersistedOffsetMs)이다. 둘 다 ACTIVE 300초 안이어야 정시 근거다(§6 검증·저장·시간 경계).
 *   그리고 응답 유실 뒤 재제출할 때는 처음과 같은 바이트를 보내야 한다.
 * 어떻게 동작하는지(2단계 저장, Core가 정한 처리, 자료에는 없음):
 *   1) 지금 시각으로 completionSnapshot을 만들고, evidencePersistedOffsetMs가 빠진 봉인본을 저장한다(saveSealed).
 *   2) saveSealed가 돌아온 직후의 ACTIVE 오프셋을 잰다. 이 값이 실제로 영속 저장을 마친 시각이다.
 *      - 300초 이하면 그 값을 넣은 최종 본문 JSON을 만들어 저장한다(saveFrozen). 결과는 FROZEN이다.
 *      - 300초를 넘으면 LATE로 기록하고 제출하지 않는다.
 *   저장 전에 잰 시각을 쓰지 않는 이유: 저장이 끝나기 전 시각을 "저장을 마친 시각"으로 보내면 사실과 다르기 때문이다.
 *   예를 들어 299.999초에 저장을 시작해 300.002초에 끝났다면 정시 근거가 아니다.
 *
 * 이미 기록이 있으면 다시 계산하지 않는다. FROZEN이면 저장된 문자열을 그대로 돌려준다. 그래서 조건 성립 뒤에 들어온
 * 관측이나 재호출이 본문을 바꾸지 못한다.
 *
 * 호출하는 쪽이 할 일: CONDITION_MET을 본 즉시 스캔·위치 구독을 멈추고(5단계 README) freeze()를 부른다.
 * 이 객체는 MiningSession과 같은 스레드에서 부른다.
 */
public final class CompletionFreezer {

    /** 현재 ACTIVE 오프셋(ms). 같은 부팅이 아니면 null. Android에서는 activeClock.offsetMs(SystemClock.elapsedRealtimeNanos(), bootId). */
    public interface ActiveOffsetClock {
        Long nowOffsetMs();
    }

    private final SessionContext context;
    private final CoreRules coreRules;
    private final CompletionEvidenceStore store;
    private final ActiveOffsetClock clock;

    /**
     * @param coreRules ACTIVE 타임라인을 만들 때 쓴 것과 같은 객체
     * @throws IllegalStateException 세션의 coreRuleVersion을 이 앱의 Core 규칙이 지원하지 않음.
     *         이때는 새 근거를 만들지 않는다(API v1.3 §4 시작 버전 가드)
     */
    public CompletionFreezer(SessionContext context, CoreRules coreRules, CompletionEvidenceStore store,
                             ActiveOffsetClock clock) {
        if (context == null || coreRules == null || store == null || clock == null) {
            throw new IllegalArgumentException("필수 인자 누락");
        }
        if (!coreRules.getVersion().equals(context.getCoreRuleVersion())) {
            throw new IllegalStateException("세션의 coreRuleVersion을 지원하지 않는다. 새 근거를 만들지 않는다");
        }
        this.context = context;
        this.coreRules = coreRules;
        this.store = store;
        this.clock = clock;
    }

    /**
     * @param mining                  이 세션의 MiningSession
     * @param pendingObservedEventIds GPS_PENDING에서 기록한 대상 관측 eventId 전부(없으면 빈 목록)
     * @param researchUploads         지금 시점의 Research 항목 상태(없으면 빈 목록)
     */
    public FreezeResult freeze(MiningSession mining, List<String> pendingObservedEventIds,
                               List<ResearchUploadState> researchUploads) {
        if (mining == null) throw new IllegalArgumentException("mining");
        String sessionId = context.getSessionId();

        StoredCompletion existing = store.load(sessionId);
        if (existing != null) return fromStored(existing);

        Long now = clock.nowOffsetMs();
        if (now == null) return new FreezeResult(FreezeResult.Status.CLOCK_UNAVAILABLE, null, null);
        CompletionSnapshot snapshot = mining.completionSnapshot(now);
        if (snapshot == null) return new FreezeResult(FreezeResult.Status.NOT_READY, null, null);

        CompletionSubmissionDto sealed = CompletionSubmissionMapper.toDto(context, snapshot, mining.getTimeline(),
                pendingObservedEventIds, researchUploads, null);
        store.saveSealed(sessionId, SubmissionJson.write(sealed));

        Long persisted = clock.nowOffsetMs();
        if (persisted == null) {
            // 같은 프로세스에서 부팅이 바뀔 수는 없지만, 시계를 믿을 수 없으면 정시라고 주장하지 않는다.
            return new FreezeResult(FreezeResult.Status.PERSIST_INCOMPLETE, null, null);
        }
        if (persisted > coreRules.getActiveLimitMs()) {
            store.markLate(sessionId, persisted);
            return new FreezeResult(FreezeResult.Status.LATE, null, persisted);
        }
        CompletionSubmissionDto body = CompletionSubmissionMapper.toDto(context, snapshot, mining.getTimeline(),
                pendingObservedEventIds, researchUploads, persisted);
        String json = SubmissionJson.write(body);
        store.saveFrozen(sessionId, json, persisted);
        return new FreezeResult(FreezeResult.Status.FROZEN, json, persisted);
    }

    /** 저장된 기록만 읽는다. 앱 재실행 뒤 같은 본문을 다시 보낼 때 쓴다(복원 절차 자체는 6단계 뒷부분). */
    public FreezeResult loadExisting() {
        StoredCompletion existing = store.load(context.getSessionId());
        return existing == null ? null : fromStored(existing);
    }

    private static FreezeResult fromStored(StoredCompletion r) {
        switch (r.getState()) {
            case FROZEN:
                return new FreezeResult(FreezeResult.Status.FROZEN, r.getSubmissionJson(),
                        r.getEvidencePersistedOffsetMs());
            case LATE:
                return new FreezeResult(FreezeResult.Status.LATE, null, r.getEvidencePersistedOffsetMs());
            default:
                return new FreezeResult(FreezeResult.Status.PERSIST_INCOMPLETE, null, null);
        }
    }
}
