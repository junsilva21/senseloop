package com.senseloop.core.ble;

import java.util.HashMap;
import java.util.Map;

/**
 * 반복 광고와 독립 측정을 가른다 (F3 FR-49~50, 통합 FR-A05).
 * 같은 센서·같은 원 timestamp·같은 값이면 같은 측정의 반복 광고다.
 * 같은 센서·같은 timestamp인데 값이 다르면 충돌이며, 덮어쓰거나 두 건으로 세지 않는다.
 * 측정 시각이 다르면 값이 같아도 별개의 독립 측정이다.
 *
 * 이 구현은 메모리 안에서만 기억한다. Research 큐의 영속 중복키((sensor, timestamp), 앱별)는
 * 6~7단계에서 단말 DB로 따로 만든다.
 */
public final class MeasurementDeduplicator {
    public enum Status {
        /** 처음 보는 독립 측정 */
        NEW,
        /** 이미 본 측정의 반복 광고. 독립 측정 수·Research 큐를 늘리지 않는다 */
        DUPLICATE,
        /** 같은 키에 다른 값. 원본을 보존하고 Research 전송을 보류한다 */
        CONFLICT
    }

    private final Map<String, String> signatureById = new HashMap<String, String>();

    public Status register(Measurement measurement) {
        String id = measurement.getMeasurementId();
        String signature = measurement.valueSignature();
        String previous = signatureById.get(id);
        if (previous == null) {
            signatureById.put(id, signature);
            return Status.NEW;
        }
        return previous.equals(signature) ? Status.DUPLICATE : Status.CONFLICT;
    }

    public int independentMeasurementCount() { return signatureById.size(); }
}
