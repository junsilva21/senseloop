package com.senseloop.core.session.api;

import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.session.ObservationContext;
import com.senseloop.core.session.StopReason;

/**
 * 비정상 종료 보고 본문을 만든다 (POST /api/v1/attempts/{sessionId}/terminations, Backend API §6 종료 보고).
 *
 * 무엇인지: 완료 조건 전에 활동이 멈춘 사실(StopReason)을 서버에 알리는 요청 JSON이다.
 * 왜 필요한지: 보고하지 않으면 서버는 ACTIVE 300초와 제출 유예 600초가 지나야 세션을 EXPIRED로 닫는다.
 *   그동안 점유·예약이 풀리지 않고, 화면은 실패 원인을 보여 주지 못한다.
 * 어떻게 동작하는지:
 *   - 종료 시각은 관측 A와 같은 단계 기준점(phaseAnchorAt)과 오프셋(offsetMs)으로 나타낸다.
 *     occurredAt = phaseAnchorAt + offsetMs이고, deviceEvent도 같은 오프셋·같은 시각의 기기 상태다.
 *     서버는 이 세 값과 사유별 기기 신호(예: BLUETOOTH_OFF면 bluetoothEnabled=false)를 대조한다.
 *   - OUT_OF_RANGE에서는 거리와 표본 나이가 필수다. 원 표본 시각을 모르면 sampledAt 키만 생략한다.
 *   - 키 순서는 고정한다. 결과를 모를 때 같은 requestId로 다시 보내는데, 서버는 본문이 같아야 원결과를 돌려준다.
 */
public final class TerminationJson {
    private TerminationJson() {}

    /**
     * @param requestId 멱등 키(UUID). 재전송 때 바꾸지 않는다
     * @param reason    정지 원인. 이름이 그대로 reasonCode가 된다
     * @param ctx       정지 오프셋의 근거(PhaseTimeline.contextAt(stopOffsetMs))
     */
    public static String write(String requestId, StopReason reason, ObservationContext ctx) {
        if (requestId == null || reason == null || ctx == null) throw new IllegalArgumentException("필수 인자 누락");
        if (ctx.getDeviceEvent() == null) throw new IllegalArgumentException("deviceEvent는 필수다");
        GpsFixDto fix = SessionDtoMapper.toDto(ctx.getGpsFix());
        StringBuilder sb = new StringBuilder("{");
        str(sb, "requestId", requestId).append(',');
        str(sb, "reasonCode", reason.name()).append(',');
        str(sb, "occurredAt", ApiFormats.rfc3339UtcMillis(ctx.getObservedAtEpochMs())).append(',');
        str(sb, "phase", ctx.getPhase().name()).append(',');
        str(sb, "phaseAnchorAt", ApiFormats.rfc3339UtcMillis(ctx.getPhaseAnchorAtEpochMs())).append(',');
        SubmissionJson.quote(sb, "offsetMs");
        sb.append(':').append(ctx.getOffsetMs()).append(',');
        SubmissionJson.quote(sb, "deviceEvent");
        sb.append(':').append(ObservationJson.deviceEvent(SessionDtoMapper.toDto(ctx.getDeviceEvent()))).append(',');
        SubmissionJson.quote(sb, "gpsFix");
        boolean includeFix = fix != null && (reason == StopReason.OUT_OF_RANGE || fix.sampledAt != null);
        sb.append(':').append(includeFix ? ObservationJson.gpsFix(fix) : "null");
        return sb.append('}').toString();
    }

    private static StringBuilder str(StringBuilder sb, String key, String value) {
        SubmissionJson.quote(sb, key);
        sb.append(':');
        SubmissionJson.quote(sb, value);
        return sb;
    }
}
