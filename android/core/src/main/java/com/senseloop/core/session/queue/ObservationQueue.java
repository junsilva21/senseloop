package com.senseloop.core.session.queue;

import com.senseloop.core.session.ObservationContext;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.api.ObservationDto;
import com.senseloop.core.session.api.ObservationJson;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 관측 A 영속 큐 (F3 FR-92~95, NFR-24, Backend API v1.3 §5 "관측 접수·전송 원칙"·"Core의 큐 처리").
 *
 * 무엇인지: 대상 관측 사건을 단말에 먼저 저장하고, 정해진 시점에 서버로 보내고, 응답에 따라 재시도·종료를 정하는 객체다.
 * 왜 필요한지: 서버는 완료 근거를 받은 뒤 관측 A와 대조한다. 관측 A가 빠지면 최대 1시간 대기한 뒤 FAILED가 될 수 있다(§6).
 *   그리고 미완료 세션의 관측도 분석에 쓰이므로 완료 API와 따로 보내야 한다(FR-92·94).
 * 어떻게 동작하는지:
 *   1) enqueue(): 사건 JSON을 한 번 만들어 저장소에 넣는다. 저장소가 돌아오면 그 사건은 앱이 끝나도 남는다.
 *   2) 전송 시점: 세션의 첫 ACTIVE 적격 후보 관측은 바로 보낼 수 있게 한다. 나머지는 처음 기다리기 시작한 사건부터
 *      최대 10초 안에 묶어 보낸다. 뒤에 사건이 계속 들어와도 이 기한을 뒤로 미루지 않는다. 빈 배치는 만들지 않는다.
 *   3) poll(): 보낼 때가 된 사건이 있으면 한 세션의 사건을 묶은 ObservationBatch를 돌려준다. 호출한 쪽이 HTTP로 보낸다.
 *      한 번에 요청 하나만 내보낸다(직렬). 응답을 알리기 전에는 다음 배치를 만들지 않는다.
 *   4) 응답 처리: STORED/REPLAYED만 저장 확인이다. REJECTED/CONFLICT는 그 원키의 자동 재전송을 끝내고 원본·사유를 남긴다.
 *      통신 실패·응답 유실·저장 불명만 같은 eventId·같은 본문으로 5초→30초→2분→5분(이후 5분) 간격으로 다시 보낸다.
 *   5) 원관측 시각부터 7일이 지나면 자동 송신을 멈춘다(정확히 7일은 아직 보낸다).
 *
 * HTTP 오류 처리(자료에 없어서 Core가 정한 것)
 *   - 5xx·408·429: 저장 불명으로 보고 재시도한다.
 *   - 422(배치 전체 형식 오류): 여러 사건이 함께 있었으면 사건마다 따로 다시 보낸다. 한 사건이 다른 사건까지 막지 않게 하기 위해서다.
 *     사건 하나만 보냈는데도 422면 INVALID로 끝낸다. 같은 본문은 같은 결과가 나오기 때문이다.
 *   - 401·403·404와 그 밖의 4xx: 사건 잘못이 아니라 인증·소유권 문제일 가능성이 크다. 그 세션의 자동 전송을 멈추고(hold)
 *     사건은 PENDING으로 둔다. 재인증·원세션 조회 뒤 resume()을 부르면 다시 보낸다. 앱을 다시 켜도 다시 보낸다.
 *
 * 시계: 전송 시점·재시도 간격은 같은 부팅의 단조 시계(ms)로 잰다. 7일 판정은 서버 시각 추정값으로 한다.
 *   서버 시각을 믿을 수 없으면(기준점 없음·재부팅 직후) 7일을 판정할 수 없으므로 poll()이 아무것도 보내지 않는다.
 *   재실행 복원 절차는 먼저 GET /me/game으로 serverNow를 다시 받으므로 곧 풀린다(Research 업로드 보류와 같은 방식).
 *   재실행하면 대기 중이던 사건은 바로 보낼 수 있는 상태가 된다. 단조 시계 값은 재부팅을 넘어 이어지지 않기 때문이다.
 *   시도 횟수는 저장되므로 그 뒤의 재시도 간격은 이어진다.
 *
 * MiningSession과 같은 스레드에서만 호출한다.
 */
public final class ObservationQueue {

    /** 시계 두 개. Android: elapsed = SystemClock.elapsedRealtime(), trustedEpoch = ServerTimeReference 추정값. */
    public interface Clock {
        /** 같은 부팅의 단조 시계(ms). 전송 시점·재시도 간격에 쓴다. */
        long nowElapsedMs();

        /** 추정한 현재 서버 시각(epoch ms). 기준점이 없거나 믿을 수 없으면 null. 7일 판정에 쓴다. */
        Long nowTrustedEpochMs();
    }

    /** 후속 관측의 최대 대기(F3 FR-93 채택 초기 시험값). */
    public static final long BATCH_WINDOW_MS = 10_000L;
    /** 저장 불명 뒤 재시도 간격. 네 번째 이후는 마지막 값(5분)을 계속 쓴다(§5, 통합 FR-F15). */
    static final long[] RETRY_DELAYS_MS = {5_000L, 30_000L, 120_000L, 300_000L};
    /** 원관측 시각부터 자동 송신을 허용하는 기간 7일(정확 경계 포함). */
    public static final long RETENTION_MS = 7L * 24 * 60 * 60 * 1000;
    /** 한 요청에 담을 최대 사건 수. 자료에는 없고 Core가 정한 값이다(요청 크기를 제한하기 위해). */
    public static final int MAX_BATCH_EVENTS = 50;

    static final String REASON_HTTP_422 = "HTTP_422";

    private final ObservationQueueStore store;
    private final Clock clock;

    private final Map<String, QueuedObservation> entries = new HashMap<String, QueuedObservation>();
    private final Map<String, Long> dueElapsedMs = new HashMap<String, Long>();
    private final Set<String> isolated = new HashSet<String>();
    private final Map<String, Integer> heldSessions = new HashMap<String, Integer>();
    private ObservationBatch inFlight;
    private long nextSeq;
    private long nextBatchId = 1;

    /**
     * 저장소에 남은 기록을 읽어 큐를 만든다. 앱을 처음 켤 때와 재실행할 때 모두 이 생성자를 쓴다.
     * PENDING 사건은 바로 보낼 수 있는 상태가 된다.
     */
    public ObservationQueue(ObservationQueueStore store, Clock clock) {
        if (store == null || clock == null) throw new IllegalArgumentException("필수 인자 누락");
        this.store = store;
        this.clock = clock;
        long now = clock.nowElapsedMs();
        long maxSeq = -1;
        for (QueuedObservation e : store.loadAll()) {
            entries.put(key(e.getSessionId(), e.getEventId()), e);
            if (e.getState() == QueuedObservation.State.PENDING) dueElapsedMs.put(key(e), now);
            maxSeq = Math.max(maxSeq, e.getSeq());
        }
        nextSeq = maxSeq + 1;
    }

    // ---------------------------------------------------------------- 입력

    /**
     * 관측 A 한 건을 큐에 넣는다. 보통은 이 메서드를 쓴다.
     *
     * @param dto SessionDtoMapper.toObservationDto()의 결과
     * @param ctx 같은 관측의 근거(MiningSession.onAdvertisement()의 결과 또는 GPS_PENDING 타임라인의 recordTargetObservation())
     */
    public QueuedObservation enqueue(String sessionId, ObservationDto dto, ObservationContext ctx) {
        if (dto == null || ctx == null) throw new IllegalArgumentException("dto·ctx");
        if (!ctx.getPhase().name().equals(dto.phase) || ctx.getOffsetMs() != dto.offsetMs) {
            throw new IllegalArgumentException("dto와 ctx가 같은 관측이 아니다");
        }
        return enqueue(sessionId, dto.eventId, ctx.getPhase(), ctx.isActiveQualifiedCandidate(),
                ctx.getObservedAtEpochMs(), ObservationJson.write(dto));
    }

    /**
     * 이미 만든 사건 JSON으로 큐에 넣는다.
     *
     * @throws IllegalArgumentException 같은 세션에 같은 eventId가 이미 있음
     */
    public QueuedObservation enqueue(String sessionId, String eventId, Phase phase,
                                     boolean activeQualifiedCandidate, long observedAtEpochMs, String eventJson) {
        if (entries.containsKey(key(sessionId, eventId))) {
            throw new IllegalArgumentException("이미 큐에 있는 eventId: " + eventId);
        }
        long now = clock.nowElapsedMs();
        boolean immediate = phase == Phase.ACTIVE && activeQualifiedCandidate && !hasQualifiedEntry(sessionId);
        long due = immediate ? now : now + BATCH_WINDOW_MS;
        if (!immediate) {
            // 처음 기다리기 시작한 사건의 기한에 맞춘다. 그래서 뒤에 들어온 사건이 기한을 늦추지 않는다.
            for (QueuedObservation e : entries.values()) {
                if (!e.getSessionId().equals(sessionId) || !isWaitingFresh(e)) continue;
                due = Math.min(due, dueElapsedMs.get(key(e)));
            }
        }
        QueuedObservation entry = new QueuedObservation(sessionId, eventId, nextSeq, phase,
                activeQualifiedCandidate, observedAtEpochMs, eventJson, QueuedObservation.State.PENDING,
                0, null, null, null);
        store.insert(entry); // 돌아오면 영속 저장이 끝난 것이다
        nextSeq++;
        entries.put(key(entry), entry);
        dueElapsedMs.put(key(entry), due);
        return entry;
    }

    // ---------------------------------------------------------------- 전송

    /**
     * 지금 보낼 배치. 보낼 것이 없거나 응답을 기다리는 요청이 있으면 null.
     * 배치를 돌려주면 그 요청의 결과를 알릴 때까지 다음 배치를 만들지 않는다.
     */
    public ObservationBatch poll() {
        if (inFlight != null) return null;
        Long epoch = clock.nowTrustedEpochMs();
        if (epoch == null) return null;
        long now = clock.nowElapsedMs();
        expireOld(epoch);

        List<QueuedObservation> pending = sortedPending();
        String sessionId = null;
        for (QueuedObservation e : pending) {
            if (!heldSessions.containsKey(e.getSessionId()) && dueElapsedMs.get(key(e)) <= now) {
                sessionId = e.getSessionId();
                break;
            }
        }
        if (sessionId == null) return null;

        // 같은 세션에서 보낼 때가 된 사건과, 아직 한 번도 보내지 않은 사건을 함께 담는다.
        // 아직 기한 전인 새 사건을 일찍 보내는 것은 "최대 10초" 규칙에 어긋나지 않는다.
        // 재시도 사건은 기다리는 간격을 지키기 위해 기한이 된 것만 담는다.
        List<QueuedObservation> members = new ArrayList<QueuedObservation>();
        for (QueuedObservation e : pending) {
            if (!e.getSessionId().equals(sessionId)) continue;
            boolean due = dueElapsedMs.get(key(e)) <= now;
            if (due || e.getFailedAttempts() == 0) members.add(e);
        }
        QueuedObservation first = null;
        for (QueuedObservation e : members) {
            if (dueElapsedMs.get(key(e)) <= now) { first = e; break; }
        }
        List<QueuedObservation> batch = new ArrayList<QueuedObservation>();
        if (isolated.contains(key(first))) {
            batch.add(first); // 422 뒤에는 사건마다 따로 보낸다
        } else {
            for (QueuedObservation e : members) {
                if (isolated.contains(key(e))) continue;
                if (batch.size() >= MAX_BATCH_EVENTS) break;
                batch.add(e);
            }
        }
        List<String> ids = new ArrayList<String>();
        List<String> bodies = new ArrayList<String>();
        for (QueuedObservation e : batch) {
            ids.add(e.getEventId());
            bodies.add(e.getEventJson());
        }
        inFlight = new ObservationBatch(nextBatchId++, sessionId, ids, ObservationJson.batchBody(bodies));
        return inFlight;
    }

    /**
     * 다음에 poll()을 불러 볼 단조 시각(ms). 응답을 기다리는 중이거나 보낼 것이 없으면 null.
     * Android에서는 Handler.postDelayed로 이 시각에 poll()을 다시 부른다.
     */
    public Long nextWakeElapsedMs() {
        if (inFlight != null) return null;
        Long min = null;
        for (QueuedObservation e : entries.values()) {
            if (e.getState() != QueuedObservation.State.PENDING || heldSessions.containsKey(e.getSessionId())) continue;
            long d = dueElapsedMs.get(key(e));
            if (min == null || d < min) min = d;
        }
        return min;
    }

    // ---------------------------------------------------------------- 응답

    /** HTTP 200 응답의 results[]를 알린다. 배치에 있었는데 results[]에 없는 사건은 저장 불명으로 보고 다시 보낸다. */
    public void onResults(ObservationBatch batch, List<EventResult> results) {
        requireInFlight(batch);
        Map<String, EventResult> byId = new HashMap<String, EventResult>();
        if (results != null) {
            for (EventResult r : results) {
                if (r != null && r.getEventId() != null && !byId.containsKey(r.getEventId())) {
                    byId.put(r.getEventId(), r);
                }
            }
        }
        for (String id : batch.getEventIds()) {
            QueuedObservation e = entries.get(key(batch.getSessionId(), id));
            EventResult r = byId.get(id);
            QueuedObservation.State next = r == null ? null : finalStateFor(r.getStatus());
            if (next == null) {
                fail(e); // 응답에 없음·알 수 없는 status: 저장을 확인하지 못했다
            } else {
                save(e.withFinal(next, r.getStatus(), r.getReasonCode(), r.getQualification()));
            }
        }
        inFlight = null;
    }

    /** 요청이 서버에 닿았는지 알 수 없는 실패(연결 실패, 시간 초과, 응답 유실). 배치의 모든 사건을 다시 보낸다. */
    public void onTransportFailure(ObservationBatch batch) {
        requireInFlight(batch);
        for (String id : batch.getEventIds()) fail(entries.get(key(batch.getSessionId(), id)));
        inFlight = null;
    }

    /**
     * 응답을 기다리던 묶음을 결과를 모르는 실패로 돌린다. 기다리던 묶음이 없으면 아무것도 하지 않는다.
     * 결과를 받을 쪽(컨트롤러)이 없어질 때 부른다. 그러지 않으면 poll()이 그 묶음을 계속 기다려 새 묶음을 만들지 않는다.
     * 같은 eventId를 다시 보내므로, 서버가 이미 저장했으면 중복으로 처리한다.
     */
    public void releaseInFlight() {
        if (inFlight != null) onTransportFailure(inFlight);
    }

    /** HTTP 200이 아닌 응답. 처리 규칙은 클래스 설명의 "HTTP 오류 처리"다. */
    public void onHttpError(ObservationBatch batch, int httpStatus) {
        requireInFlight(batch);
        if (httpStatus >= 500 || httpStatus == 408 || httpStatus == 429) {
            for (String id : batch.getEventIds()) fail(entries.get(key(batch.getSessionId(), id)));
        } else if (httpStatus == 422) {
            long now = clock.nowElapsedMs();
            if (batch.size() > 1) {
                for (String id : batch.getEventIds()) {
                    String k = key(batch.getSessionId(), id);
                    isolated.add(k);
                    dueElapsedMs.put(k, now);
                }
            } else {
                QueuedObservation e = entries.get(key(batch.getSessionId(), batch.getEventIds().get(0)));
                save(e.withFinal(QueuedObservation.State.INVALID, null, REASON_HTTP_422, null));
            }
        } else {
            heldSessions.put(batch.getSessionId(), httpStatus);
        }
        inFlight = null;
    }

    /** hold한 세션의 자동 전송을 다시 시작한다(재인증·원세션 조회를 마친 뒤). 기다리던 사건은 바로 보낼 수 있다. */
    public void resume(String sessionId) {
        if (heldSessions.remove(sessionId) == null) return;
        long now = clock.nowElapsedMs();
        for (QueuedObservation e : entries.values()) {
            if (e.getSessionId().equals(sessionId) && e.getState() == QueuedObservation.State.PENDING) {
                dueElapsedMs.put(key(e), now);
            }
        }
    }

    // ---------------------------------------------------------------- 조회

    /**
     * 이 세션의 GPS_PENDING 관측 eventId(큐에 들어온 순서). CompletionFreezer.freeze()의 pendingObservedEventIds로 넘긴다.
     * 서버 응답과 상관없이 Core가 기록한 관측을 모두 넣는다. manifest는 단말이 본 관측 목록이기 때문이다.
     */
    public List<String> pendingPhaseEventIds(String sessionId) {
        List<String> out = new ArrayList<String>();
        for (QueuedObservation e : sorted(sessionId)) {
            if (e.getPhase() == Phase.GPS_PENDING) out.add(e.getEventId());
        }
        return out;
    }

    /** 이 세션의 기록 전부(큐에 들어온 순서). */
    public List<QueuedObservation> entries(String sessionId) {
        return sorted(sessionId);
    }

    /** 이 세션에 자동 전송을 기다리는 사건이 없는가. 재실행 복원에서 원세션 기록을 정리할 때 쓴다. */
    public boolean isSettled(String sessionId) {
        for (QueuedObservation e : entries.values()) {
            if (e.getSessionId().equals(sessionId) && e.getState() == QueuedObservation.State.PENDING) return false;
        }
        return true;
    }

    /** hold된 세션이면 마지막 HTTP 상태, 아니면 null. */
    public Integer heldStatus(String sessionId) {
        return heldSessions.get(sessionId);
    }

    // ---------------------------------------------------------------- 내부

    private static QueuedObservation.State finalStateFor(String status) {
        if (EventResult.STORED.equals(status) || EventResult.REPLAYED.equals(status)) {
            return QueuedObservation.State.CONFIRMED;
        }
        if (EventResult.REJECTED.equals(status)) return QueuedObservation.State.REJECTED;
        if (EventResult.CONFLICT.equals(status)) return QueuedObservation.State.CONFLICT;
        return null;
    }

    private void fail(QueuedObservation e) {
        QueuedObservation next = e.withFailure();
        save(next);
        int i = Math.min(next.getFailedAttempts(), RETRY_DELAYS_MS.length) - 1;
        dueElapsedMs.put(key(next), clock.nowElapsedMs() + RETRY_DELAYS_MS[i]);
    }

    private void save(QueuedObservation e) {
        store.update(e); // 돌아오면 영속 저장이 끝난 것이다
        entries.put(key(e), e);
        if (e.getState() != QueuedObservation.State.PENDING) {
            dueElapsedMs.remove(key(e));
            isolated.remove(key(e));
        }
    }

    private void expireOld(long epochNow) {
        for (QueuedObservation e : new ArrayList<QueuedObservation>(entries.values())) {
            if (e.getState() == QueuedObservation.State.PENDING
                    && epochNow - e.getObservedAtEpochMs() > RETENTION_MS) {
                save(e.withFinal(QueuedObservation.State.EXPIRED, e.getServerStatus(), e.getReasonCode(),
                        e.getQualification()));
            }
        }
    }

    private boolean hasQualifiedEntry(String sessionId) {
        for (QueuedObservation e : entries.values()) {
            if (e.getSessionId().equals(sessionId) && e.getPhase() == Phase.ACTIVE && e.isActiveQualifiedCandidate()) {
                return true;
            }
        }
        return false;
    }

    /** 아직 한 번도 보내지 않았고 배치에 실려 나가지도 않은 PENDING 사건인가. 10초 기한의 기준이 된다. */
    private boolean isWaitingFresh(QueuedObservation e) {
        return e.getState() == QueuedObservation.State.PENDING && e.getFailedAttempts() == 0
                && !(inFlight != null && inFlight.getSessionId().equals(e.getSessionId())
                && inFlight.getEventIds().contains(e.getEventId()));
    }

    private void requireInFlight(ObservationBatch batch) {
        if (batch == null || inFlight == null || batch.getBatchId() != inFlight.getBatchId()) {
            throw new IllegalStateException("응답을 기다리는 배치가 아니다");
        }
    }

    private List<QueuedObservation> sortedPending() {
        List<QueuedObservation> out = new ArrayList<QueuedObservation>();
        for (QueuedObservation e : entries.values()) {
            if (e.getState() == QueuedObservation.State.PENDING) out.add(e);
        }
        sortBySeq(out);
        return out;
    }

    private List<QueuedObservation> sorted(String sessionId) {
        List<QueuedObservation> out = new ArrayList<QueuedObservation>();
        for (QueuedObservation e : entries.values()) {
            if (e.getSessionId().equals(sessionId)) out.add(e);
        }
        sortBySeq(out);
        return out;
    }

    private static void sortBySeq(List<QueuedObservation> list) {
        Collections.sort(list, new Comparator<QueuedObservation>() {
            @Override
            public int compare(QueuedObservation a, QueuedObservation b) {
                return a.getSeq() < b.getSeq() ? -1 : (a.getSeq() == b.getSeq() ? 0 : 1);
            }
        });
    }

    private static String key(QueuedObservation e) {
        return key(e.getSessionId(), e.getEventId());
    }

    private static String key(String sessionId, String eventId) {
        return sessionId + "\u0000" + eventId;
    }
}
