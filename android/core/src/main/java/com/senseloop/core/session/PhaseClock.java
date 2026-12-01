package com.senseloop.core.session;

import com.senseloop.core.ble.ServerTimeReference;

/**
 * 한 단계(GPS_PENDING 또는 ACTIVE)의 시간 기준점 (Backend API v1.3 §5 "시간 기준").
 *
 * 무엇인지: 서버 응답을 처음 적용한 순간의 단조 시계 값(anchorElapsedNanos)과, 그 순간의 서버 시각 추정값(phaseAnchorAt)의 짝이다.
 * 왜 필요한지: 관측 A·종료 보고의 offsetMs는 이 기준점부터 잰다. 그리고 서버는 phaseAnchorAt + offsetMs를 observedAt과 대조한다.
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
