package com.senseloop.core.ble;

/**
 * 서버 시각 기준점 (F2 GC-01, F3 FR-46 5항, 통합 FR-F02·F18).
 * 서버 응답의 serverNow와, 그 응답을 받은 순간의 단말 단조 시계 값을 함께 저장한다.
 * 그다음 같은 부팅 안에서 단조 시계의 경과만 더해 현재 서버 시각을 추정한다.
 *
 * serverNow는 서버가 응답을 만든 시각이고 단말은 그보다 늦게 받는다.
 * 따라서 추정값은 실제 서버 시각보다 같거나 이르다. 그 결과 미래 측정을 더 엄격하게 거르는 쪽(보수적)으로 기운다.
 */
public final class ServerTimeReference {
    private final long serverNowEpochMs;
    private final long elapsedRealtimeNanosAtReceipt;
    private final String bootId;

    /**
     * @param serverNowEpochMs              서버 응답 serverNow를 epoch ms로 바꾼 값
     * @param elapsedRealtimeNanosAtReceipt 응답 수신 순간의 SystemClock.elapsedRealtimeNanos()
     * @param bootId                        부팅 식별자 (예: Settings.Global.BOOT_COUNT 문자열). 재부팅 판별용
     */
    public ServerTimeReference(long serverNowEpochMs, long elapsedRealtimeNanosAtReceipt, String bootId) {
        if (bootId == null || bootId.isEmpty()) throw new IllegalArgumentException("bootId");
        this.serverNowEpochMs = serverNowEpochMs;
        this.elapsedRealtimeNanosAtReceipt = elapsedRealtimeNanosAtReceipt;
        this.bootId = bootId;
    }

    /**
     * 현재 서버 시각 추정값(epoch ms). 기준점을 믿을 수 없으면 null을 돌려준다.
     * 재부팅으로 부팅 식별자가 바뀌었거나 단조 시계가 거꾸로 갔으면 연속성이 깨진 것이다.
     */
    public Long estimateServerNowMs(long currentElapsedRealtimeNanos, String currentBootId) {
        if (!bootId.equals(currentBootId)) return null;
        long elapsedNanos = currentElapsedRealtimeNanos - elapsedRealtimeNanosAtReceipt;
        if (elapsedNanos < 0) return null;
        return serverNowEpochMs + elapsedNanos / 1_000_000L;
    }

    public long getServerNowEpochMs() { return serverNowEpochMs; }
    public long getElapsedRealtimeNanosAtReceipt() { return elapsedRealtimeNanosAtReceipt; }
    public String getBootId() { return bootId; }
}
