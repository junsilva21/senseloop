package com.senseloop.core.session;

import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.Measurement;
import com.senseloop.core.ble.MeasurementField;
import com.senseloop.core.ble.Validity;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * ACTIVE 단계의 채굴 계산기: HP·기본 피해·추가 타격과 완료 조건을 판정한다
 * (F3 FR-51~59·96, TC-54~64·108, Backend API v1.3 §6).
 *
 * 무엇인지: 4단계의 ACTIVE PhaseTimeline(위치·기기 상태·관측 기록) 위에서 게임 규칙을 계산하는 객체다.
 * 왜 필요한지: HP와 완료 판정은 두 누적시간에서 나온다. 그래서 같은 기록을 쓰는 한곳에서 계산해야
 *   화면 HP, 완료 근거(totalValidScanMs·miningActiveMs·bonusHits), 서버 검증이 서로 어긋나지 않는다.
 * 어떻게 동작하는지:
 *   1) 기본 피해 = 일반 유효시간(ms) × 1초당 피해. GPS 품질 정지·기기 조건 미충족 구간은 유효시간이 아니므로 피해도 없다.
 *   2) 추가 타격은 관측이 들어오는 순간 판정해 기록한다. 화면은 이 판정을 즉시 보여 준다(서버 응답을 기다리지 않음, FR-52).
 *      조건: 구조 파싱 성공 + ACTIVE 일반 유효 구간 + HP > 0 + 마지막 인정 타격과 실제 간격 ≥ 5.000초.
 *   3) 완료 조건은 묻는 시점에 기록 전체로 다시 계산한다. 조건마다 처음 성립한 오프셋을 구하고,
 *      그중 가장 늦은 값이 조건 성립 시각이다. 예를 들어 일반 완료는 max(첫 ACTIVE 적격 관측, total 30초, HP 0)이다.
 *
 * GPS_PENDING 관측은 이 객체에 넣지 않는다. GPS_PENDING 타임라인에 기록하고, ACTIVE 타임라인을 만들 때
 * preActiveTargetObserved로 넘긴다. 그래서 대기 중 파싱이 첫 타격이나 일반 완료 자격이 되지 않는다(FR-09·96).
 *
 * PhaseTimeline과 같은 스레드에서만 호출한다.
 */
public final class MiningSession {

    /** ACTIVE에서 기록한 대상 관측 하나. */
    private static final class ActiveObservation {
        final String eventId;
        final long offsetMs;
        final boolean qualified;
        final Double validTemperature;
        final String measurementId;

        ActiveObservation(String eventId, long offsetMs, boolean qualified, Double validTemperature,
                          String measurementId) {
            this.eventId = eventId;
            this.offsetMs = offsetMs;
            this.qualified = qualified;
            this.validTemperature = validTemperature;
            this.measurementId = measurementId;
        }
    }

    private interface OffsetPredicate {
        boolean test(long offsetMs);
    }

    private final PhaseTimeline timeline;
    private final MiningRules rules;
    private final long activeLimitMs;
    private final List<BonusHit> hits = new ArrayList<BonusHit>();
    private final List<ActiveObservation> observations = new ArrayList<ActiveObservation>();
    private final Set<String> eventIds = new HashSet<String>();

    /**
     * @param activeTimeline ACTIVE 단계 타임라인. GPS 인증 성공 응답을 처음 적용할 때 만든 것
     * @param rules          서버 시작 스냅샷의 공개 게임 설정(곡괭이 고정 포함)
     */
    public MiningSession(PhaseTimeline activeTimeline, MiningRules rules) {
        if (activeTimeline == null || rules == null) throw new IllegalArgumentException("필수 인자 누락");
        if (activeTimeline.getClock().getPhase() != Phase.ACTIVE) {
            throw new IllegalArgumentException("채굴은 ACTIVE 타임라인에서만 계산한다(FR-09)");
        }
        this.timeline = activeTimeline;
        this.rules = rules;
        // ScanTotals.elapsedMs는 min(물은 시각, ACTIVE 한도)이다. 그래서 아주 큰 시각으로 물으면 한도 값이 나온다.
        // PhaseTimeline을 고치지 않고 같은 CoreRules의 한도를 쓰기 위한 방법이다.
        this.activeLimitMs = activeTimeline.totalsAt(Long.MAX_VALUE).getElapsedMs();
    }

    // ---------------------------------------------------------------- 입력

    /**
     * ACTIVE 중 받은 광고 한 건을 처리한다. 대상 광고가 아니면 아무것도 기록하지 않고 null을 돌려준다.
     * 다른 센서 광고는 대상 관측이 아니므로 GHOST 제외 사유도 되지 않는다(TC-64).
     *
     * @param eventId          관측 A의 eventId. 세션 안에서 유일해야 한다
     * @param observation      3단계 처리 결과(AdvertisementProcessor.process)
     * @param scanElapsedNanos ScanResult.getTimestampNanos()
     * @throws IllegalArgumentException 이미 쓴 eventId
     */
    public ObservationOutcome onAdvertisement(String eventId, BleObservation observation,
                                              long scanElapsedNanos, String bootId) {
        if (eventId == null || eventId.isEmpty()) throw new IllegalArgumentException("eventId");
        if (observation == null || !observation.isTargetObserved()) return null;
        if (eventIds.contains(eventId)) throw new IllegalArgumentException("이미 쓴 eventId: " + eventId);

        ObservationContext ctx = timeline.recordTargetObservation(scanElapsedNanos, bootId);
        if (ctx == null) {
            return new ObservationOutcome(eventId, null, ObservationOutcome.HitDecision.TIME_UNAVAILABLE, null);
        }
        eventIds.add(eventId);
        Measurement m = observation.getMeasurement();
        Double temp = null;
        String measurementId = null;
        if (m != null) {
            MeasurementField t = m.getTemperature();
            if (t != null && t.getValidity() == Validity.VALID) temp = t.getValue();
            measurementId = m.getMeasurementId();
        }
        observations.add(new ActiveObservation(eventId, ctx.getOffsetMs(), ctx.isActiveQualifiedCandidate(),
                temp, measurementId));

        ObservationOutcome.HitDecision decision = decideHit(observation, ctx, scanElapsedNanos);
        BonusHit hit = null;
        if (decision == ObservationOutcome.HitDecision.ACCEPTED) {
            hit = new BonusHit(eventId, ctx.getOffsetMs(), scanElapsedNanos, rules.getBonusHitDamage());
            hits.add(hit);
        }
        return new ObservationOutcome(eventId, ctx, decision, hit);
    }

    private ObservationOutcome.HitDecision decideHit(BleObservation observation, ObservationContext ctx,
                                                     long scanElapsedNanos) {
        if (!observation.isPacketParsed()) return ObservationOutcome.HitDecision.NOT_PARSED;
        if (!ctx.isActiveQualifiedCandidate()) return ObservationOutcome.HitDecision.NOT_QUALIFIED;
        if (hpAt(ctx.getOffsetMs()).isZero()) return ObservationOutcome.HitDecision.HP_ZERO;
        BonusHit last = hits.isEmpty() ? null : hits.get(hits.size() - 1);
        if (last != null) {
            if (scanElapsedNanos < last.getScanElapsedNanos()) return ObservationOutcome.HitDecision.OUT_OF_ORDER;
            // 실제 간격은 나노초 원값으로 비교한다. ms로 내림한 두 오프셋을 빼면 4,999.6ms가 5,000ms로 보일 수 있다.
            long gapNanos = scanElapsedNanos - last.getScanElapsedNanos();
            if (gapNanos < rules.getMinBonusHitIntervalMs() * 1_000_000L) {
                return ObservationOutcome.HitDecision.TOO_SOON;
            }
        }
        return ObservationOutcome.HitDecision.ACCEPTED;
    }

    // ---------------------------------------------------------------- 조회

    /** 오프셋 t의 HP. t까지의 일반 유효시간과, t 이전(같은 시각 포함)에 인정된 타격으로 계산한다. */
    public HpState hpAt(long offsetMs) {
        long total = timeline.totalsAt(offsetMs).getTotalValidScanMs();
        long baseMilli = total * rules.getBaseDamagePerSecond(); // 1ms × (HP/초) = 1/1000 HP × (HP/초)
        int bonus = 0;
        int count = 0;
        for (BonusHit h : hits) {
            if (h.getOffsetMs() <= offsetMs) {
                bonus += h.getDamage();
                count++;
            }
        }
        long hpMilli = Math.max(0L, rules.initialHpMilli() - baseMilli - bonus * 1000L);
        return new HpState(hpMilli, baseMilli, bonus, count);
    }

    /** HP가 처음 0이 된 오프셋. ACTIVE 300초 안에 0이 되지 않으면 null. */
    public Long hpZeroOffsetMs() {
        return firstOffsetWhere(new OffsetPredicate() {
            @Override
            public boolean test(long t) { return hpAt(t).isZero(); }
        });
    }

    /**
     * 오프셋 now에서 본 진행 상태와 완료 판정.
     * 완료 조건이 이미 성립했으면 hp·totals를 조건 성립 시각에 고정해 돌려준다.
     */
    public MiningEvaluation evaluate(long nowOffsetMs) {
        Long stop = timeline.getStopOffsetMs();
        StopReason stopReason = timeline.getStopReason();
        Candidate c = candidate();
        // 조건 성립과 정지가 같은 오프셋이면 정지로 본다. 근거 영속 저장은 성립 뒤에 일어나므로 정지보다 앞설 수 없다(FR-14·23).
        if (c != null && c.offsetMs <= nowOffsetMs && (stop == null || c.offsetMs < stop)) {
            return new MiningEvaluation(MiningEvaluation.State.CONDITION_MET, c.claim, c.offsetMs, c.offsetMs,
                    hpAt(c.offsetMs), timeline.totalsAt(c.offsetMs), stopReason, stop);
        }
        long point = Math.max(0L, nowOffsetMs);
        HpState hp = hpAt(point);
        ScanTotals totals = timeline.totalsAt(point);
        MiningEvaluation.State state;
        if (stop != null && stop <= point) {
            state = MiningEvaluation.State.STOPPED;
        } else if (point > activeLimitMs) {
            state = MiningEvaluation.State.TIME_LIMIT_REACHED;
        } else if (hp.isZero()) {
            state = MiningEvaluation.State.HP_ZERO_VERIFYING;
        } else {
            state = MiningEvaluation.State.MINING;
        }
        return new MiningEvaluation(state, null, null, point, hp, totals, stopReason, stop);
    }

    /**
     * 완료 조건이 now까지 성립했으면 완료 근거용 값을 조건 성립 시각에서 잘라 돌려준다. 아니면 null.
     * 이 값을 단말에 영속 저장하고 제출하는 일은 6단계가 한다.
     */
    public CompletionSnapshot completionSnapshot(long nowOffsetMs) {
        MiningEvaluation e = evaluate(nowOffsetMs);
        if (!e.isConditionMet()) return null;
        final long c = e.getConditionMetOffsetMs();
        ScanTotals totals = timeline.totalsAt(c);
        Long hpZero = hpZeroOffsetMs();
        long miningActiveMs = timeline.totalsAt(hpZero == null ? c : Math.min(hpZero, c)).getTotalValidScanMs();

        List<ActiveObservation> upToC = new ArrayList<ActiveObservation>();
        for (ActiveObservation o : observations) if (o.offsetMs <= c) upToC.add(o);
        // 오프셋 순으로 정렬한다. 같은 오프셋이면 처리 순서를 유지한다(정렬이 안정적이라서).
        Collections.sort(upToC, new Comparator<ActiveObservation>() {
            @Override
            public int compare(ActiveObservation a, ActiveObservation b) {
                return a.offsetMs < b.offsetMs ? -1 : (a.offsetMs == b.offsetMs ? 0 : 1);
            }
        });
        List<String> ids = new ArrayList<String>();
        Double lastTemp = null;
        String lastTempId = null;
        for (ActiveObservation o : upToC) {
            ids.add(o.eventId);
            if (o.qualified && o.validTemperature != null) {
                lastTemp = o.validTemperature;
                lastTempId = o.measurementId;
            }
        }
        List<BonusHit> hitsUpToC = new ArrayList<BonusHit>();
        for (BonusHit h : hits) if (h.getOffsetMs() <= c) hitsUpToC.add(h);

        return new CompletionSnapshot(e.getClaim(), c, timeline.getClock().getPhaseAnchorAtEpochMs(),
                totals.getTotalValidScanMs(), totals.getQualifiedNegativeScanMs(), miningActiveMs,
                e.getHp().getDisplayHp(), timeline.isSessionTargetObserved(), timeline.isPreActiveTargetObserved(),
                firstQualifiedObservationOffsetMs() != null, ids, hitsUpToC,
                timeline.gpsIntervalsUntil(c), lastTemp, lastTempId);
    }

    /** 인정된 추가 타격 목록(인정 순서 = 시간 순서). */
    public List<BonusHit> getBonusHits() { return Collections.unmodifiableList(hits); }

    /** ACTIVE 적격 대상 관측(active_qualified 후보) 중 가장 이른 오프셋. 없으면 null. */
    public Long firstQualifiedObservationOffsetMs() {
        Long first = null;
        for (ActiveObservation o : observations) {
            if (o.qualified && (first == null || o.offsetMs < first)) first = o.offsetMs;
        }
        return first;
    }

    public PhaseTimeline getTimeline() { return timeline; }
    public MiningRules getRules() { return rules; }

    // ---------------------------------------------------------------- 내부

    private static final class Candidate {
        final OutcomeClaim claim;
        final long offsetMs;

        Candidate(OutcomeClaim claim, long offsetMs) {
            this.claim = claim;
            this.offsetMs = offsetMs;
        }
    }

    /**
     * 기록 전체로 본 완료 조건 성립 시각. 성립하지 않으면 null.
     * - 일반 완료(FR-57): ACTIVE 적격 관측 + total ≥ 30초 + HP 0. 엄격 GPS·75초·측정 유효는 요구하지 않는다.
     * - GHOST 후보(FR-58·59): 세션 전체(GPS_PENDING 포함) 미관측 + total ≥ 30초 + negative ≥ 75초 + HP 0.
     *   대상을 한 번이라도 관측했으면 그 뒤 광고가 없어도 영구 제외한다.
     * 두 경로는 동시에 성립하지 않는다. 일반 완료에는 관측이 필요하고, GHOST에는 관측이 없어야 하기 때문이다.
     */
    private Candidate candidate() {
        Long total30 = firstOffsetWhere(new OffsetPredicate() {
            @Override
            public boolean test(long t) { return timeline.totalsAt(t).meetsMinScan(); }
        });
        if (total30 == null) return null;
        Long hpZero = hpZeroOffsetMs();
        if (hpZero == null) return null;

        Long observed = firstQualifiedObservationOffsetMs();
        if (observed != null) {
            return new Candidate(OutcomeClaim.OBSERVED_COMPLETE, max(observed, total30, hpZero));
        }
        if (timeline.isSessionTargetObserved()) {
            return null; // GPS_PENDING 관측이나 비적격 관측만 있음: GHOST 제외, 일반 완료는 새 적격 관측을 기다린다(FR-56 4항)
        }
        Long negative75 = firstOffsetWhere(new OffsetPredicate() {
            @Override
            public boolean test(long t) { return timeline.totalsAt(t).meetsMinNegativeScan(); }
        });
        if (negative75 == null) return null;
        return new Candidate(OutcomeClaim.NEGATIVE_COMPLETE, max(negative75, total30, hpZero));
    }

    /**
     * [0, ACTIVE 한도]에서 조건이 처음 참이 되는 오프셋을 이분 탐색으로 찾는다. 없으면 null.
     * 조건은 시간에 대해 한 번 참이 되면 계속 참이어야 한다. 누적시간과 피해는 줄지 않으므로 이 성질을 만족한다.
     */
    private Long firstOffsetWhere(OffsetPredicate p) {
        if (!p.test(activeLimitMs)) return null;
        long lo = 0L;
        long hi = activeLimitMs;
        while (lo < hi) {
            long mid = lo + (hi - lo) / 2;
            if (p.test(mid)) hi = mid; else lo = mid + 1;
        }
        return lo;
    }

    private static long max(long a, long b, long c) {
        return Math.max(a, Math.max(b, c));
    }
}
