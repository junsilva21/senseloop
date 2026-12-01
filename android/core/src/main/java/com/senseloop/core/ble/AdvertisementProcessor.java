package com.senseloop.core.ble;

/**
 * 광고 한 건을 대상 식별 → 구조 파싱 → 항목 검사 순서로 처리한다.
 * 앞 단계가 성공해도 뒤 단계 실패가 앞 단계 사실을 지우지 않는다 (F3 FR-34·40).
 * 예를 들어 이름과 UUID가 맞으면 길이가 틀려도 관측 사실은 남는다.
 */
public final class AdvertisementProcessor {
    private AdvertisementProcessor() {}

    /**
     * @param referenceNowMs 미래 시각 판정 기준(epoch ms). 신뢰할 기준점이 없으면 null
     */
    public static BleObservation process(SensorTarget target, AdvertisementInput input, Long referenceNowMs) {
        if (!TargetMatcher.isTarget(target, input.getLocalName(), input.getServiceUuids())) {
            return BleObservation.notTarget(input);
        }
        RawPacket raw = PacketParser.parse(target.getPacketType(), input.getEnvironmentalServiceData());
        if (!raw.isPacketParsed()) {
            return BleObservation.observedButNotParsed(input, raw);
        }
        Measurement measurement = MeasurementValidator.validate(raw, target, referenceNowMs);
        return BleObservation.parsed(input, raw, measurement);
    }
}
