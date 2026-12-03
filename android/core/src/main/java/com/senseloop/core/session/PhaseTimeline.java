package com.senseloop.core.session;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.TreeSet;

/**
 * 한 단계(GPS_PENDING 또는 ACTIVE)에서 일어난 위치 표본·기기 상태·대상 관측을 기록하고,
 * 그 기록으로 유효 구간과 두 누적시간을 계산한다 (F3 FR-17~30·59·96, Backend API v1.3 §5·6).
 *
 * 무엇인지: 이벤트 기록부다. 누적값을 매번 더해 두지 않고, 묻는 시점에 기록 전체로 다시 계산한다.
 * 왜 이렇게 하는지: 같은 기록이면 언제 계산해도 같은 값이 나온다(FR-25 재구성). 그리고 늦게 도착한
 *   관측(스캔 시각이 마지막 처리 시각보다 이른 경우)도 정확한 시각으로 negative를 끊을 수 있다.
 * 어떻게 동작하는지: 시간은 모두 이 단계 기준점부터의 정수 ms 오프셋이다. 표본 적용·신선도 만료·기기 상태 변화
 *   시각에서 구간을 나눈다. 각 조각의 조건을 판정해 일반 유효면 total에, 엄격이면서 최초 대상 관측 전이면
 *   negative에 더한다. ACTIVE 300초와 정지 시각 뒤는 계산하지 않는다.
 *
 * 한 스레드에서만 호출한다고 가정한다. Android에서는 메인 스레드 Handler 하나로 모든 이벤트를 넘긴다.
 */
public final class PhaseTimeline {

    /** 위치 표본 적용 결과. */
    public enum FixResult {
        APPLIED,
        /** 다른 부팅이거나 단계 기준점보다 이른 적용 시각. */
        REJECTED_TIME,
        /** 앞서 처리한 이벤트보다 이른 적용 시각이거나, 이미 적용한 표본보다 오래된 표본. */
        REJECTED_OUT_OF_ORDER,
        /** 좌표·정확도가 유한하지 않거나 범위 밖(FR-15). */
        REJECTED_INVALID,
        /** 표본 시각이 적용 시각보다 늦음(시간 모순, FR-15). */
        REJECTED_FUTURE_SAMPLE,
        /** ACTIVE 활동이 이미 정지됨. */
        IGNORED_AFTER_STOP
    }

    private final PhaseClock clock;
    private final CoreRules rules;
    private final double sensorLatitude;
    private final double sensorLongitude;
    private final DistanceCalculator distanceCalculator;
    private final boolean preActiveTargetObserved;

    private final List<GpsFixRecord> fixes = new ArrayList<GpsFixRecord>();
    private final List<DeviceEvent> deviceEvents = new ArrayList<DeviceEvent>();
    private long lastEventOffsetMs = 0L;
    private StopReason stopReason;
    private Long stopOffsetMs;
    private Long firstTargetObservationOffsetMs;

    /**
     * @param initialState            기준점 순간(오프셋 0)의 기기 상태. 완료 제출의 첫 deviceEvent가 된다
     * @param preActiveTargetObserved ACTIVE 타임라인을 만들 때, GPS_PENDING에서 이미 대상을 관측했는가.
     *                                true면 이 세션의 negative는 처음부터 0이다(API v1.3 §6, FR-96)
     */
    public PhaseTimeline(PhaseClock clock, CoreRules rules, double sensorLatitude, double sensorLongitude,
                         DistanceCalculator distanceCalculator, DeviceState initialState,
                         boolean preActiveTargetObserved) {
        if (clock == null || rules == null || distanceCalculator == null || initialState == null) {
            throw new IllegalArgumentException("필수 인자 누락");
        }
        if (preActiveTargetObserved && clock.getPhase() != Phase.ACTIVE) {
            throw new IllegalArgumentException("pre_active 관측 표시는 ACTIVE 타임라인에만 넘긴다");
        }
        this.clock = clock;
        this.rules = rules;
        this.sensorLatitude = sensorLatitude;
        this.sensorLongitude = sensorLongitude;
        this.distanceCalculator = distanceCalculator;
        this.preActiveTargetObserved = preActiveTargetObserved;
        deviceEvents.add(new DeviceEvent(0L, clock.epochMsAt(0L), initialState));
        maybeStop(initialState.stopReason(), 0L);
    }

    // ---------------------------------------------------------------- 입력

    /**
     * 위치 표본을 적용한다. 적용 시각은 Core가 표본을 받아 처리하는 순간의 SystemClock.elapsedRealtimeNanos()다.
     * 표본 나이는 (적용 시각 − 표본 시각)을 ms로 올림해 보수적으로 잡는다.
     */
    public FixResult applyLocation(LocationSample sample, long applyElapsedNanos, String bootId) {
        if (stopOffsetMs != null) return FixResult.IGNORED_AFTER_STOP;
        Long offset = clock.offsetMs(applyElapsedNanos, bootId);
        if (offset == null) return FixResult.REJECTED_TIME;
        if (offset < lastEventOffsetMs) return FixResult.REJECTED_OUT_OF_ORDER;
        if (!sample.hasValidCoordinates()) return FixResult.REJECTED_INVALID;
        double accuracy = sample.getAccuracyMeters();
        if (Double.isNaN(accuracy) || Double.isInfinite(accuracy) || accuracy < 0) return FixResult.REJECTED_INVALID;
        if (sample.getSampleElapsedRealtimeNanos() > applyElapsedNanos) return FixResult.REJECTED_FUTURE_SAMPLE;
        GpsFixRecord current = currentFix();
        if (current != null && sample.getSampleElapsedRealtimeNanos() <= current.getSampleElapsedRealtimeNanos()) {
            return FixResult.REJECTED_OUT_OF_ORDER; // 같은 표본의 재전달이나 더 오래된 표본
        }
        double distance = distanceCalculator.distanceMeters(sensorLatitude, sensorLongitude,
                sample.getLatitude(), sample.getLongitude());
        if (Double.isNaN(distance) || Double.isInfinite(distance) || distance < 0) return FixResult.REJECTED_INVALID;

        long ageNanos = applyElapsedNanos - sample.getSampleElapsedRealtimeNanos();
        long ageMs = (ageNanos + 999_999L) / 1_000_000L; // 올림
        String fixId = (clock.getPhase() == Phase.ACTIVE ? "f" : "p") + fixes.size();
        fixes.add(new GpsFixRecord(fixId, offset, distance, accuracy, ageMs,
                sample.getSampledAtEpochMs(), sample.getSampleElapsedRealtimeNanos()));
        lastEventOffsetMs = offset;
        if (GpsJudge.isActualExit(rules, distance, accuracy, ageMs)) {
            maybeStop(StopReason.OUT_OF_RANGE, offset);
        }
        return FixResult.APPLIED;
    }

    /**
     * 기기 상태 변화를 기록한다. 이전과 같은 상태면 기록하지 않는다.
     *
     * @return 기록했으면 true
     * @throws IllegalArgumentException 앞서 처리한 이벤트보다 이른 시각(호출 순서 오류)
     */
    public boolean applyDeviceState(DeviceState state, long elapsedNanos, String bootId) {
        Long offset = clock.offsetMs(elapsedNanos, bootId);
        if (offset == null) return false;
        if (offset < lastEventOffsetMs) throw new IllegalArgumentException("기기 상태 이벤트 시각이 거꾸로 왔다");
        if (state.equals(currentDeviceState())) return false;
        deviceEvents.add(new DeviceEvent(offset, clock.epochMsAt(offset), state));
        lastEventOffsetMs = offset;
        maybeStop(state.stopReason(), offset);
        return true;
    }

    /**
     * 대상 광고를 관측했음을 기록하고, 관측 A에 붙일 근거를 돌려준다.
     * 관측 시각은 ScanResult.getTimestampNanos()다. 마지막 처리 시각보다 이를 수 있으며, 그래도 그 시각 기준으로 기록한다.
     * ACTIVE에서는 최초 관측 시각부터 negative 누적을 영구히 멈춘다(API v1.3 §6, FR-27·59).
     *
     * @return 다른 부팅이거나 기준점보다 이른 관측이면 null
     */
    public ObservationContext recordTargetObservation(long observedElapsedNanos, String bootId) {
        Long offset = clock.offsetMs(observedElapsedNanos, bootId);
        if (offset == null) return null;
        if (firstTargetObservationOffsetMs == null || offset < firstTargetObservationOffsetMs) {
            firstTargetObservationOffsetMs = offset;
        }
        return contextAt(offset);
    }

    // ---------------------------------------------------------------- 조회

    /** 오프셋 t 시점의 관측 근거. 기록은 남기지 않는다. */
    public ObservationContext contextAt(long offsetMs) {
        GpsFixRecord fix = fixAt(offsetMs);
        Long fixAge = fix == null ? null : fix.ageAt(offsetMs);
        DeviceState device = deviceStateAt(offsetMs);
        DeviceEvent deviceEvent = new DeviceEvent(offsetMs, clock.epochMsAt(offsetMs), device);
        boolean qualified = clock.getPhase() == Phase.ACTIVE
                && offsetMs <= rules.getActiveLimitMs()
                && (stopOffsetMs == null || offsetMs < stopOffsetMs)
                && device.isAllOk()
                && fix != null
                && GpsJudge.isGeneral(rules, fix.getDistanceMeters(), fix.getAccuracyMeters(), fixAge);
        return new ObservationContext(clock.getPhase(), offsetMs, clock.epochMsAt(offsetMs),
                clock.getPhaseAnchorAtEpochMs(), fix, fixAge, deviceEvent, qualified);
    }

    /** 오프셋 t까지의 두 누적시간. GPS_PENDING 타임라인은 항상 0이다(FR-09). */
    public ScanTotals totalsAt(long untilOffsetMs) {
        long elapsed = Math.max(0L, Math.min(untilOffsetMs, rules.getActiveLimitMs()));
        long total = 0L;
        long negative = 0L;
        long negativeEnd = negativeCutoffOffset();
        for (Segment s : segments(untilOffsetMs)) {
            if (!s.general) continue;
            total += s.end - s.start;
            if (s.strict) negative += Math.max(0L, Math.min(s.end, negativeEnd) - s.start);
        }
        return new ScanTotals(elapsed, total, negative, rules.getMinScanMs(), rules.getMinNegativeScanMs());
    }

    /** 단조 시각으로 묻는 편의 메서드. 다른 부팅이면 null. */
    public ScanTotals totalsAtElapsed(long elapsedNanos, String bootId) {
        Long offset = clock.offsetMs(elapsedNanos, bootId);
        return offset == null ? null : totalsAt(offset);
    }

    /** 오프셋 t까지의 일반 유효 구간(API gpsIntervals). 같은 표본으로 이어진 조각은 합친다. */
    public List<GpsInterval> gpsIntervalsUntil(long untilOffsetMs) {
        List<GpsInterval> out = new ArrayList<GpsInterval>();
        long start = -1;
        long end = -1;
        String fixId = null;
        for (Segment s : segments(untilOffsetMs)) {
            if (!s.general) continue;
            if (fixId != null && fixId.equals(s.fixId) && end == s.start) {
                end = s.end;
            } else {
                if (fixId != null) out.add(new GpsInterval(start, end, fixId));
                start = s.start;
                end = s.end;
                fixId = s.fixId;
            }
        }
        if (fixId != null) out.add(new GpsInterval(start, end, fixId));
        return out;
    }

    /** 오프셋 t가 ACTIVE 활동 기한 안인가. 정확히 300.000초는 포함한다(FR-30). */
    public boolean isWithinActiveLimit(long offsetMs) {
        return offsetMs >= 0 && offsetMs <= rules.getActiveLimitMs();
    }

    public PhaseClock getClock() { return clock; }
    public List<GpsFixRecord> getFixes() { return Collections.unmodifiableList(fixes); }
    public List<DeviceEvent> getDeviceEvents() { return Collections.unmodifiableList(deviceEvents); }
    public StopReason getStopReason() { return stopReason; }
    public Long getStopOffsetMs() { return stopOffsetMs; }
    public boolean isPreActiveTargetObserved() { return preActiveTargetObserved; }
    /** 이 타임라인에서 처음 대상을 관측한 오프셋. 없으면 null. */
    public Long getFirstTargetObservationOffsetMs() { return firstTargetObservationOffsetMs; }

    /** 세션 전체에서 대상을 한 번이라도 관측했는가(session_target_observed). GHOST를 영구 제외한다(FR-59). */
    public boolean isSessionTargetObserved() {
        return preActiveTargetObserved || firstTargetObservationOffsetMs != null;
    }

    // ---------------------------------------------------------------- 내부

    private void maybeStop(StopReason reason, long offset) {
        // 정지는 ACTIVE에서만 판단한다. GPS_PENDING은 센서로 걸어가는 중이므로 반경 밖이 정상이고, 180초 기한은 서버가 관리한다.
        if (reason == null || clock.getPhase() != Phase.ACTIVE || stopOffsetMs != null) return;
        stopReason = reason;
        stopOffsetMs = offset;
    }

    private long negativeCutoffOffset() {
        if (clock.getPhase() != Phase.ACTIVE || preActiveTargetObserved) return 0L;
        return firstTargetObservationOffsetMs == null ? Long.MAX_VALUE : firstTargetObservationOffsetMs;
    }

    private GpsFixRecord currentFix() {
        return fixes.isEmpty() ? null : fixes.get(fixes.size() - 1);
    }

    private DeviceState currentDeviceState() {
        return deviceEvents.get(deviceEvents.size() - 1).getState();
    }

    /** 오프셋 t 이전(같은 시각 포함)에 마지막으로 적용된 표본. */
    private GpsFixRecord fixAt(long offsetMs) {
        GpsFixRecord found = null;
        for (GpsFixRecord f : fixes) {
            if (f.getSampledOffsetMs() <= offsetMs) found = f; else break;
        }
        return found;
    }

    private DeviceState deviceStateAt(long offsetMs) {
        DeviceState found = deviceEvents.get(0).getState();
        for (DeviceEvent e : deviceEvents) {
            if (e.getOffsetMs() <= offsetMs) found = e.getState(); else break;
        }
        return found;
    }

    private static final class Segment {
        final long start;
        final long end;
        final String fixId;
        final boolean general;
        final boolean strict;

        Segment(long start, long end, String fixId, boolean general, boolean strict) {
            this.start = start;
            this.end = end;
            this.fixId = fixId;
            this.general = general;
            this.strict = strict;
        }
    }

    /**
     * [0, 끝) 구간을 조건이 일정한 조각으로 나눈다.
     * 끝 = min(물은 시각, ACTIVE 300초, 정지 시각). GPS_PENDING이면 조각이 없다.
     */
    private List<Segment> segments(long untilOffsetMs) {
        List<Segment> out = new ArrayList<Segment>();
        if (clock.getPhase() != Phase.ACTIVE) return out;
        long end = Math.min(untilOffsetMs, rules.getActiveLimitMs());
        if (stopOffsetMs != null) end = Math.min(end, stopOffsetMs);
        if (end <= 0) return out;

        TreeSet<Long> points = new TreeSet<Long>();
        points.add(0L);
        points.add(end);
        for (GpsFixRecord f : fixes) {
            addIfInside(points, f.getSampledOffsetMs(), end);
            addIfInside(points, f.freshUntilOffset(rules), end);
        }
        for (DeviceEvent e : deviceEvents) addIfInside(points, e.getOffsetMs(), end);

        Long prev = null;
        for (Long p : points) {
            if (prev != null) {
                long a = prev;
                GpsFixRecord fix = fixAt(a);
                boolean general = deviceStateAt(a).isAllOk()
                        && fix != null
                        && a < fix.freshUntilOffset(rules) // 조각 전체가 신선해야 한다. 만료 순간 뒤는 불인정(FR-17)
                        && fix.meetsGeneralByValue(rules);
                boolean strict = general && fix.meetsStrictByValue(rules);
                out.add(new Segment(a, p, fix == null ? null : fix.getFixId(), general, strict));
            }
            prev = p;
        }
        return out;
    }

    private static void addIfInside(TreeSet<Long> points, long p, long end) {
        if (p > 0 && p < end) points.add(p);
    }
}
