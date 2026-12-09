package com.senseloop.core.session;

import com.senseloop.core.ble.ServerTimeReference;

/**
 * 한 단계(GPS_PENDING 또는 ACTIVE)의 시간 기준점 (Backend API v1.3 §5 "시간 기준").
 *
 * 무엇인지: 단계 시작 시각(phaseAnchorAt)과, 그 시각에 해당하는 단말 단조 시계 값(anchorElapsedNanos)의 짝이다.
 * 왜 필요한지: 관측 A·종료 보고의 offsetMs는 이 기준점부터 잰다. 그리고 서버는 phaseAnchorAt + offsetMs를 observedAt과 대조한다.
 *   서버는 phaseAnchorAt이 자기가 기록한 단계 시작 시각(GPS_PENDING은 startedAt, ACTIVE는 activeAt)과
 *   밀리초까지 같은지도 검사한다. 그래서 실제 세션은 anchoredAt()으로 서버 시각에 맞춘 기준점을 쓴다.
 * 어떻게 동작하는지: 한 번 만들면 바꾸지 않는다. 같은 응답이 다시 와도 기준점을 다시 정하지 않는다.
 *   벽시계를 쓰지 않으므로 사용자가 시계를 바꿔도 오프셋이 변하지 않는다(FR-29).
 *   부팅이 바뀌면 단조 시계가 이어지지 않으므로 오프셋을 계산하지 않는다(null).
 */
public final class PhaseClock {
    private final Phase phase;
    private final long anchorElapsedNanos;
    private final String bootId;
    private final long phaseAnchorAtEpochMs;

    /** 저장해 둔 값으로 되살릴 때 쓴다(같은 부팅의 재실행). */
    public PhaseClock(Phase phase, long anchorElapsedNanos, String bootId, long phaseAnchorAtEpochMs) {
        if (phase == null) throw new IllegalArgumentException("phase");
        if (bootId == null || bootId.isEmpty()) throw new IllegalArgumentException("bootId");
        this.phase = phase;
        this.anchorElapsedNanos = anchorElapsedNanos;
        this.bootId = bootId;
        this.phaseAnchorAtEpochMs = phaseAnchorAtEpochMs;
    }

    /**
     * 서버 응답을 처음 적용하는 순간에 기준점을 만든다.
     *
     * @param reference 그 응답의 serverNow로 만든 서버 시각 기준점
     * @throws IllegalStateException 기준점으로 서버 시각을 추정할 수 없을 때(다른 부팅 등)
     */
    public static PhaseClock start(Phase phase, long applyElapsedNanos, String bootId, ServerTimeReference reference) {
        Long anchorAt = reference.estimateServerNowMs(applyElapsedNanos, bootId);
        if (anchorAt == null) throw new IllegalStateException("서버 시각 기준점을 믿을 수 없어 단계 기준점을 만들 수 없다");
        return new PhaseClock(phase, applyElapsedNanos, bootId, anchorAt);
    }

    /**
     * 서버가 정한 단계 시작 시각(startedAt 또는 activeAt)에 기준점을 맞춘다.
     *
     * 어떻게 계산하는지: reference는 "서버 시각 serverNow일 때 단조 시계가 t였다"는 짝이다.
     *   단계 시작 시각은 serverNow보다 (serverNow − phaseAnchorAt)만큼 이르다.
     *   그래서 단조 기준점도 t에서 그만큼 뺀 값으로 둔다. 이렇게 하면 offsetMs가 서버 기준 경과 시간이 된다.
     *
     * @param phaseAnchorAtEpochMs 서버 응답의 startedAt(GPS_PENDING) 또는 activeAt(ACTIVE)을 ms로 자른 값
     * @param reference            같은 응답(또는 그 뒤 응답)의 serverNow로 만든 서버 시각 기준점
     * @throws IllegalStateException    reference가 다른 부팅에서 만들어졌을 때
     * @throws IllegalArgumentException 단계 시작 시각이 serverNow보다 늦을 때(서버 응답이 모순됨)
     */
    public static PhaseClock anchoredAt(Phase phase, long phaseAnchorAtEpochMs, String bootId,
                                        ServerTimeReference reference) {
        if (reference == null) throw new IllegalArgumentException("reference");
        if (!reference.getBootId().equals(bootId)) {
            throw new IllegalStateException("서버 시각 기준점이 다른 부팅에서 만들어져 단계 기준점을 만들 수 없다");
        }
        long behindMs = reference.getServerNowEpochMs() - phaseAnchorAtEpochMs;
        if (behindMs < 0) throw new IllegalArgumentException("단계 시작 시각이 serverNow보다 늦다");
        long anchorNanos = reference.getElapsedRealtimeNanosAtReceipt() - behindMs * 1_000_000L;
        return new PhaseClock(phase, anchorNanos, bootId, phaseAnchorAtEpochMs);
    }

    /**
     * 단조 시각을 이 단계의 오프셋(ms, 내림)으로 바꾼다.
     * 다른 부팅이거나 기준점보다 이른 시각이면 null이다.
     */
    public Long offsetMs(long elapsedNanos, String currentBootId) {
        if (!bootId.equals(currentBootId)) return null;
        if (elapsedNanos < anchorElapsedNanos) return null;
        return (elapsedNanos - anchorElapsedNanos) / 1_000_000L;
    }

    /** phaseAnchorAt + offsetMs. observedAt에 쓴다. */
    public long epochMsAt(long offsetMs) {
        return phaseAnchorAtEpochMs + offsetMs;
    }

    public Phase getPhase() { return phase; }
    public long getAnchorElapsedNanos() { return anchorElapsedNanos; }
    public String getBootId() { return bootId; }
    public long getPhaseAnchorAtEpochMs() { return phaseAnchorAtEpochMs; }
}
