package com.senseloop.core.integration;

import com.senseloop.core.ble.ServerTimeReference;

/**
 * 가장 최근에 받은 serverNow로 지금 서버 시각을 추정한다 (Backend API v1.3 §4 "서버 시각 재획득").
 *
 * 왜 필요한지: 관측 큐는 7일 판정에 믿을 수 있는 서버 시각이 있어야 전송한다(ObservationQueue.Clock).
 *   Research 큐(7단계)의 미래 +30초 검사도 같은 값을 쓴다.
 * 어떻게: 시작·GPS·원세션 조회·/me/game 응답의 serverNow를 받을 때마다 같은 부팅의 단조 시계와 짝지어 갱신한다.
 *   재부팅 뒤에는 추정하지 않는다(null). 단계 기준점(PhaseClock)은 이 값으로 바꾸지 않는다.
 * 스레드: 어느 스레드에서 불러도 된다.
 */
public final class ServerTimeTracker {
    private final MonotonicClock clock;
    private volatile ServerTimeReference reference;

    public ServerTimeTracker(MonotonicClock clock) {
        if (clock == null) throw new IllegalArgumentException("clock");
        this.clock = clock;
    }

    /** serverNow가 null이거나 형식이 틀리면 무시한다. */
    public void update(String serverNow) {
        Long epoch;
        try {
            epoch = Rfc3339.parseEpochMs(serverNow);
        } catch (IllegalArgumentException e) {
            return;
        }
        if (epoch == null) return;
        reference = new ServerTimeReference(epoch, clock.elapsedRealtimeNanos(), clock.bootId());
    }

    /** 추정한 지금 서버 시각(epoch ms). 기준점이 없거나 재부팅 뒤면 null. */
    public Long nowEpochMs() {
        ServerTimeReference r = reference;
        return r == null ? null : r.estimateServerNowMs(clock.elapsedRealtimeNanos(), clock.bootId());
    }
}
