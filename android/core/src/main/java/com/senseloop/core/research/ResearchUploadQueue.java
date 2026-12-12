package com.senseloop.core.research;

import com.senseloop.core.ble.Measurement;
import com.senseloop.core.ble.MeasurementField;
import com.senseloop.core.ble.Validity;
import com.senseloop.core.session.ResearchUploadState;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 연구실 API2(Mobile 업로드) 단말 큐 (F3 FR-75~83, 통합 FR-F18·F19, 조교 회신 2026-11-23).
 *
 * 무엇인지: 유효한 독립 측정을 영속 저장해 두고, 정해진 간격으로 한 번에 한 건씩 연구실에 보내는 대기열이다.
 * 왜 필요한지: 연구실 서버는 데이터를 검증하지 않고 중복도 지우지 않는다. 그래서 단말이 보낼 대상, 횟수, 간격을 지켜야 한다.
 *
 * 어떻게 동작하는지
 * 1. 넣기(offer): 한 측정의 온도·CO₂(eCO₂)·측정 시각이 모두 VALID이고 관측 MAC이 있을 때만 넣는다.
 *    opensrc3·4의 온도 0은 MeasurementValidator가 무효로 만들므로 여기서 걸러진다.
 *    시각을 아직 검사하지 못한 측정(서버 시각 기준점 없음)은 넣지 않는다. 센서가 같은 측정을 다시 광고하면 그때 다시 판정된다.
 *    키는 measurementId(센서·원 timestamp)다. 같은 값이면 반복 광고(DUPLICATE), 다른 값이면 충돌(CONFLICT)로 넣지 않는다.
 * 2. 꺼내기(next): 직렬이다. 결과를 받기 전에는 다음 건을 꺼내지 않는다. 앱 전체 1초, 같은 센서 10초 간격을 지킨다.
 *    원측정 시각이 오래된 것부터 보낸다. 꺼낼 때 SENDING으로 먼저 저장한 뒤 돌려준다.
 * 3. 결과(onResult): STORED → SUCCEEDED, REJECTED → FAILED(재전송 없음), UNKNOWN → UNKNOWN(재전송 없음),
 *    NOT_SENT → PENDING으로 되돌리고 5초·30초·2분·5분(이후 5분) 뒤 다시 보낸다. 요청이 닿지 않았으므로
 *    이 시도는 1초·10초 간격 계산에 넣지 않는다.
 * 4. 재실행: SENDING으로 남은 항목은 보냈는지 모르므로 UNKNOWN으로 바꾼다. 이전 실행에서 큐에 있던 센서는
 *    직전 전송 시각을 모르므로 시작 시각을 마지막 전송 시각으로 보고 10초를 기다린다.
 * 5. 7일: 원측정 시각부터 7일이 지난 PENDING은 자동 전송하지 않고 EXPIRED로 바꾼다.
 *    7일 판정에는 신뢰 시각이 필요하다. 그래서 신뢰 시각이 없으면(재실행 직후 서버 응답 전) 전송 자체를 보류하고,
 *    서버 시각을 얻은 뒤 먼저 만료를 판정한 다음 보낸다. 보류는 재시도 횟수·간격 계산에 넣지 않는다.
 *
 * 스레드: 한 스레드(Core 스레드)에서만 부른다고 가정한다. 메서드는 synchronized다.
 */
public final class ResearchUploadQueue {

    public interface Clock {
        long nowElapsedMs();

        /** 서버 시각 기준점으로 추정한 지금 시각. 기준점이 없으면 null. */
        Long nowTrustedEpochMs();
    }

    /** offer 결과. */
    public enum Offer { QUEUED, DUPLICATE, CONFLICT, NOT_ELIGIBLE }

    static final long GLOBAL_INTERVAL_MS = 1_000L;
    static final long SENSOR_INTERVAL_MS = 10_000L;
    static final long RETENTION_MS = 7L * 24 * 60 * 60 * 1000;
    static final long[] RETRY_DELAYS_MS = {5_000L, 30_000L, 120_000L, 300_000L};
    static final String DETAIL_RESTARTED = "APP_RESTARTED_WHILE_SENDING";
    static final String DETAIL_EXPIRED = "EXPIRED_7_DAYS";

    private final ResearchUploadStore store;
    private final Clock clock;
    private final Map<String, ResearchUpload> entries = new LinkedHashMap<String, ResearchUpload>();
    private final Map<String, Long> dueElapsedMs = new HashMap<String, Long>();
    private final Map<String, Long> lastSensorSendMs = new HashMap<String, Long>();
    private final long startedElapsedMs;
    /** 재실행 때 이미 큐에 있던 센서. 직전 전송 시각을 모르므로 시작 시각을 마지막 전송으로 본다 */
    private final java.util.Set<String> sensorsAtStart = new java.util.HashSet<String>();
    private Long lastSendMs;
    private ResearchUpload inFlight;
    /** 보내기 직전의 마지막 전송 시각. 요청이 나가지 않았으면(NOT_SENT) 이 값으로 되돌린다 */
    private Long lastSendBefore;
    private Long lastSensorSendBefore;
    private long nextSeq;

    public ResearchUploadQueue(ResearchUploadStore store, Clock clock) {
        if (store == null || clock == null) throw new IllegalArgumentException("store·clock");
        this.store = store;
        this.clock = clock;
        this.startedElapsedMs = clock.nowElapsedMs();
        long maxSeq = -1;
        for (ResearchUpload e : store.loadAll()) {
            if (e.getState() == ResearchUpload.State.SENDING) {
                e = e.withState(ResearchUpload.State.UNKNOWN, e.getFailedAttempts(), clock.nowTrustedEpochMs(), null,
                        DETAIL_RESTARTED);
                store.update(e);
            }
            entries.put(e.getMeasurementId(), e);
            sensorsAtStart.add(e.getSensor());
            if (e.getState() == ResearchUpload.State.PENDING) dueElapsedMs.put(e.getMeasurementId(), startedElapsedMs);
            maxSeq = Math.max(maxSeq, e.getSeq());
        }
        nextSeq = maxSeq + 1;
    }

    // ---------------------------------------------------------------- 넣기

    /**
     * @param sessionId 이 측정을 받은 SenseLoop 세션(없으면 null)
     * @param mac       단말이 관측한 센서 주소(AdvertisementInput.getMac())
     * @param rssi      수신 세기(없으면 null)
     */
    public synchronized Offer offer(Measurement m, String mac, Integer rssi, String sessionId) {
        if (m == null) throw new IllegalArgumentException("measurement");
        if (mac == null || mac.isEmpty()) return Offer.NOT_ELIGIBLE;
        MeasurementField temp = m.getTemperature();
        MeasurementField co2 = m.getCo2Family();
        MeasurementField time = m.getTimestamp();
        if (temp == null || co2 == null || time == null) return Offer.NOT_ELIGIBLE;
        if (temp.getValidity() != Validity.VALID || co2.getValidity() != Validity.VALID
                || time.getValidity() != Validity.VALID) {
            return Offer.NOT_ELIGIBLE;
        }
        String tempText = BigDecimal.valueOf(temp.getRawValue(), 2).toPlainString();
        long co2Value = co2.getRawValue();
        ResearchUpload existing = entries.get(m.getMeasurementId());
        if (existing != null) {
            return existing.sameRequestValues(tempText, co2Value) ? Offer.DUPLICATE : Offer.CONFLICT;
        }
        long timeUnix = m.getTimestampUnsigned();
        ResearchUpload e = new ResearchUpload(UUID.randomUUID().toString(), m.getMeasurementId(), nextSeq++,
                sessionId, m.getLabId(), mac, tempText, co2Value, timeUnix, rssi, timeUnix * 1000L,
                ResearchUpload.State.PENDING, 0, 0, clock.nowTrustedEpochMs(), null, null);
        store.insert(e);
        entries.put(e.getMeasurementId(), e);
        dueElapsedMs.put(e.getMeasurementId(), clock.nowElapsedMs());
        return Offer.QUEUED;
    }

    // ---------------------------------------------------------------- 꺼내기와 결과

    /**
     * 지금 보낼 한 건. 보낼 것이 없거나 간격이 덜 찼거나 이전 결과를 기다리는 중이면 null.
     * 돌려주기 전에 SENDING으로 저장한다. 호출한 쪽은 반드시 onResult로 결과를 알려야 한다.
     */
    public synchronized ResearchUpload next() {
        if (inFlight != null) return null;
        long now = clock.nowElapsedMs();
        if (lastSendMs != null && now - lastSendMs < GLOBAL_INTERVAL_MS) return null;
        Long nowEpoch = clock.nowTrustedEpochMs();
        if (nowEpoch == null) return null; // 7일 경과를 판정할 수 없으므로 서버 시각을 얻을 때까지 보내지 않는다
        expireOld(nowEpoch);
        for (ResearchUpload e : pendingInSendOrder()) {
            Long due = dueElapsedMs.get(e.getMeasurementId());
            if (due == null || due > now) continue;
            if (now - lastSensorSend(e.getSensor()) < SENSOR_INTERVAL_MS) continue;
            ResearchUpload sending = e.withState(ResearchUpload.State.SENDING, e.getFailedAttempts(),
                    clock.nowTrustedEpochMs(), null, null);
            store.update(sending);
            put(sending);
            dueElapsedMs.remove(e.getMeasurementId());
            lastSendBefore = lastSendMs;
            lastSensorSendBefore = lastSensorSendMs.get(e.getSensor());
            lastSendMs = now;
            lastSensorSendMs.put(e.getSensor(), now);
            inFlight = sending;
            return sending;
        }
        return null;
    }

    public synchronized void onResult(ResearchUpload sent, ResearchResult result) {
        if (sent == null || result == null) throw new IllegalArgumentException("sent·result");
        if (inFlight == null || !inFlight.getMeasurementId().equals(sent.getMeasurementId())) {
            throw new IllegalStateException("보낸 적 없는 항목의 결과: " + sent.getMeasurementId());
        }
        inFlight = null;
        ResearchUpload current = entries.get(sent.getMeasurementId());
        Long at = clock.nowTrustedEpochMs();
        ResearchUpload next;
        switch (result.getKind()) {
            case STORED:
                next = current.withState(ResearchUpload.State.SUCCEEDED, current.getFailedAttempts(), at,
                        result.getRecordId(), null);
                break;
            case REJECTED:
                next = current.withState(ResearchUpload.State.FAILED, current.getFailedAttempts(), at, null,
                        result.getDetail());
                break;
            case UNKNOWN:
                next = current.withState(ResearchUpload.State.UNKNOWN, current.getFailedAttempts(), at, null,
                        result.getDetail());
                break;
            case NOT_SENT:
            default:
                // 요청이 연구실에 닿지 않았으므로 전송 간격 계산에서 빼고 이전 전송 시각으로 되돌린다.
                lastSendMs = lastSendBefore;
                if (lastSensorSendBefore == null) lastSensorSendMs.remove(current.getSensor());
                else lastSensorSendMs.put(current.getSensor(), lastSensorSendBefore);
                int attempts = current.getFailedAttempts() + 1;
                next = current.withState(ResearchUpload.State.PENDING, attempts, at, null, result.getDetail());
                dueElapsedMs.put(next.getMeasurementId(), clock.nowElapsedMs() + retryDelay(attempts));
                break;
        }
        store.update(next);
        put(next);
    }

    /**
     * 다음에 next()가 무언가를 돌려줄 수 있는 가장 이른 단조 시각. 결과 대기 중이거나 보낼 것이 없으면 null.
     * 신뢰 시각이 없어 보류 중일 때도 이 계산값을 돌려준다(그 시각에 깨어나도 next()는 시각을 얻기 전까지 null이다).
     */
    public synchronized Long nextWakeElapsedMs() {
        if (inFlight != null) return null;
        Long earliest = null;
        for (ResearchUpload e : entries.values()) {
            if (e.getState() != ResearchUpload.State.PENDING) continue;
            Long due = dueElapsedMs.get(e.getMeasurementId());
            if (due == null) continue;
            long at = Math.max(due, lastSensorSend(e.getSensor()) + SENSOR_INTERVAL_MS);
            if (lastSendMs != null) at = Math.max(at, lastSendMs + GLOBAL_INTERVAL_MS);
            if (earliest == null || at < earliest) earliest = at;
        }
        return earliest;
    }

    // ---------------------------------------------------------------- 조회

    public synchronized ResearchUpload get(String measurementId) {
        return entries.get(measurementId);
    }

    public synchronized List<ResearchUpload> all() {
        return new ArrayList<ResearchUpload>(entries.values());
    }

    /**
     * 완료 근거 researchUploads[]에 넣을 이 세션의 항목 상태(API v1.3 §6·§8).
     * 큐 상태를 API 상태로 바꾸는 규칙(Core 결정)
     * - PENDING이고 실패가 없으면 NOT_ATTEMPTED, 실패가 있었으면 PENDING. SENDING은 PENDING.
     * - EXPIRED는 자동 전송이 끝났으므로 FAILED로 보낸다(사유는 큐에 EXPIRED_7_DAYS로 남는다).
     * - reportedAt은 상태가 바뀐 신뢰 시각이고, 없으면 원측정 시각을 쓴다.
     */
    public synchronized List<ResearchUploadState> statesForSession(String sessionId) {
        List<ResearchUploadState> out = new ArrayList<ResearchUploadState>();
        if (sessionId == null) return out;
        for (ResearchUpload e : entries.values()) {
            if (sessionId.equals(e.getSessionId())) out.add(toState(e));
        }
        return out;
    }

    static ResearchUploadState toState(ResearchUpload e) {
        ResearchUploadState.Status status;
        switch (e.getState()) {
            case SUCCEEDED: status = ResearchUploadState.Status.SUCCEEDED; break;
            case FAILED:
            case EXPIRED: status = ResearchUploadState.Status.FAILED; break;
            case UNKNOWN: status = ResearchUploadState.Status.UNKNOWN; break;
            case SENDING: status = ResearchUploadState.Status.PENDING; break;
            case PENDING:
            default:
                status = e.getFailedAttempts() == 0 ? ResearchUploadState.Status.NOT_ATTEMPTED
                        : ResearchUploadState.Status.PENDING;
                break;
        }
        long reportedAt = e.getStatusAtEpochMs() != null
                ? Math.max(e.getStatusAtEpochMs(), e.getMeasuredAtEpochMs()) : e.getMeasuredAtEpochMs();
        // An unsent item can expire directly from NOT_ATTEMPTED. Reserve a PENDING
        // revision so the backend accepts FAILED after an earlier frozen snapshot.
        long revision = e.getState() == ResearchUpload.State.EXPIRED
                ? Math.max(2, e.getStatusRevision()) : e.getStatusRevision();
        return new ResearchUploadState(e.getClientUploadId(), e.getMeasurementId(), e.getMeasuredAtEpochMs(),
                revision, status, reportedAt, e.getRecordId());
    }

    // ---------------------------------------------------------------- 내부

    private void expireOld(long nowEpoch) {
        for (ResearchUpload e : new ArrayList<ResearchUpload>(entries.values())) {
            if (e.getState() != ResearchUpload.State.PENDING) continue;
            if (nowEpoch - e.getMeasuredAtEpochMs() <= RETENTION_MS) continue;
            ResearchUpload expired = e.withState(ResearchUpload.State.EXPIRED, e.getFailedAttempts(), nowEpoch, null,
                    DETAIL_EXPIRED);
            store.update(expired);
            put(expired);
            dueElapsedMs.remove(e.getMeasurementId());
        }
    }

    private List<ResearchUpload> pendingInSendOrder() {
        List<ResearchUpload> out = new ArrayList<ResearchUpload>();
        for (ResearchUpload e : entries.values()) {
            if (e.getState() == ResearchUpload.State.PENDING) out.add(e);
        }
        Collections.sort(out, new Comparator<ResearchUpload>() {
            @Override
            public int compare(ResearchUpload a, ResearchUpload b) {
                int c = Long.compare(a.getMeasuredAtEpochMs(), b.getMeasuredAtEpochMs());
                return c != 0 ? c : Long.compare(a.getSeq(), b.getSeq());
            }
        });
        return out;
    }

    private long lastSensorSend(String sensor) {
        Long last = lastSensorSendMs.get(sensor);
        if (last != null) return last;
        // 재실행 직후, 이전 실행에서 큐에 있던 센서는 직전 전송 시각을 모르므로 시작 시각을 마지막 전송으로 본다(보수적).
        return sensorsAtStart.contains(sensor) ? startedElapsedMs : Long.MIN_VALUE / 2;
    }

    private void put(ResearchUpload e) {
        entries.put(e.getMeasurementId(), e);
    }

    static long retryDelay(int failedAttempts) {
        int i = Math.max(0, Math.min(failedAttempts - 1, RETRY_DELAYS_MS.length - 1));
        return RETRY_DELAYS_MS[i];
    }
}
