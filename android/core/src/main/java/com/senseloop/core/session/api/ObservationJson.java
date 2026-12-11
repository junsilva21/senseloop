package com.senseloop.core.session.api;

import com.senseloop.core.ble.api.AdvertisementDto;
import com.senseloop.core.ble.api.MeasurementDto;
import com.senseloop.core.ble.api.MeasurementFieldDto;

import java.util.List;

/**
 * 관측 A 한 건(ObservationDto)을 JSON 문자열로 만든다 (Backend API v1.3 §5).
 *
 * 무엇인지: 관측 A 전용 JSON 직렬화기다. SubmissionJson과 같은 방식이며 외부 라이브러리를 쓰지 않는다.
 * 왜 필요한지: 통신 실패·응답 유실 뒤에는 "원 eventId·동일 본문"으로 다시 보내야 한다(§5 관측 접수·전송 원칙).
 *   그래서 관측 큐는 사건 하나의 JSON 문자열을 처음 한 번만 만들어 저장하고, 재전송 때는 그 문자열을 그대로 쓴다.
 *   이 클래스는 같은 DTO에서 항상 같은 바이트를 낸다.
 * 어떻게 동작하는지:
 *   - 키 순서는 §5 관측 A 예시(ev-1)의 순서로 고정한다.
 *   - `| null` 필드는 null을 그대로 쓴다. `?` 필드(gpsFix.sampledAt)는 값이 없으면 키를 뺀다(§1).
 *   - 소수는 SubmissionJson과 같은 규칙으로 쓴다. 정수 값이면 "35", 아니면 Double.toString. NaN·무한대는 거절한다.
 *   - 측정 항목 value가 Integer면 정수로, Double이면 소수 규칙으로 쓴다. 그래서 co2 560은 "560", 온도 19.5는 "19.5"다.
 */
public final class ObservationJson {
    private ObservationJson() {}

    /** 관측 A 사건 하나. events[] 배열의 원소가 된다. */
    public static String write(ObservationDto d) {
        if (d == null) throw new IllegalArgumentException("dto");
        Obj o = new Obj();
        o.str("eventId", d.eventId);
        o.str("sensorId", d.sensorId);
        o.str("ruleVersion", d.ruleVersion);
        o.str("observedAt", d.observedAt);
        o.strOrNull("measuredAt", d.measuredAt);
        o.str("phase", d.phase);
        o.num("offsetMs", d.offsetMs);
        o.bool("targetObserved", d.targetObserved);
        o.bool("packetParsed", d.packetParsed);
        o.dblOrNull("distanceMeters", d.distanceMeters);
        o.dblOrNull("accuracyMeters", d.accuracyMeters);
        o.numOrNull("fixAgeMs", d.fixAgeMs);
        o.raw("measurement", d.measurement == null ? "null" : measurement(d.measurement));
        if (d.advertisement == null) throw new IllegalArgumentException("advertisement는 필수다");
        o.raw("advertisement", advertisement(d.advertisement));
        o.strOrNull("parseErrorCode", d.parseErrorCode);
        o.strOrNull("rawUnavailableReason", d.rawUnavailableReason);
        o.strOrNull("parserVersion", d.parserVersion);
        o.numOrNull("serviceDataLengthBytes", d.serviceDataLengthBytes == null ? null : Long.valueOf(d.serviceDataLengthBytes));
        o.boolOrNull("extraBytesPresent", d.extraBytesPresent);
        o.strOrNull("timestampErrorCode", d.timestampErrorCode);
        o.str("phaseAnchorAt", d.phaseAnchorAt);
        o.raw("gpsFix", d.gpsFix == null ? "null" : gpsFix(d.gpsFix));
        if (d.deviceEvent == null) throw new IllegalArgumentException("deviceEvent는 필수다");
        o.raw("deviceEvent", deviceEvent(d.deviceEvent));
        return o.close();
    }

    /**
     * POST /attempts/{sessionId}/observations 요청 본문. 이미 만든 사건 JSON 문자열을 그대로 이어 붙인다.
     * 그래서 같은 사건은 어느 배치에 들어가도 같은 바이트로 보내진다.
     */
    public static String batchBody(List<String> eventJsons) {
        if (eventJsons == null || eventJsons.isEmpty()) {
            throw new IllegalArgumentException("events는 1건 이상이어야 한다(§5)");
        }
        StringBuilder sb = new StringBuilder("{\"events\":[");
        for (int i = 0; i < eventJsons.size(); i++) {
            if (i > 0) sb.append(',');
            sb.append(eventJsons.get(i));
        }
        return sb.append("]}").toString();
    }

    private static String measurement(MeasurementDto m) {
        Obj o = new Obj();
        o.str("measurementId", m.measurementId);
        o.strOrNull("co2Kind", m.co2Kind);
        StringBuilder fields = new StringBuilder("[");
        for (int i = 0; i < m.fields.size(); i++) {
            MeasurementFieldDto f = m.fields.get(i);
            if (i > 0) fields.append(',');
            Obj x = new Obj();
            x.str("name", f.name);
            x.raw("value", number(f.value));
            x.strOrNull("unit", f.unit);
            x.bool("valid", f.valid);
            x.strOrNull("errorCode", f.errorCode);
            fields.append(x.close());
        }
        o.raw("fields", fields.append(']').toString());
        return o.close();
    }

    private static String advertisement(AdvertisementDto a) {
        Obj o = new Obj();
        o.strOrNull("bleName", a.bleName);
        StringBuilder uuids = new StringBuilder("[");
        for (int i = 0; i < a.serviceUuids.size(); i++) {
            if (i > 0) uuids.append(',');
            SubmissionJson.quote(uuids, a.serviceUuids.get(i));
        }
        o.raw("serviceUuids", uuids.append(']').toString());
        o.strOrNull("mac", a.mac);
        o.numOrNull("rssiDbm", a.rssiDbm == null ? null : Long.valueOf(a.rssiDbm));
        o.strOrNull("rawEncoding", a.rawEncoding);
        o.strOrNull("rawData", a.rawData);
        o.strOrNull("rawRef", a.rawRef);
        return o.close();
    }

    /** gpsFix 객체. 종료 보고(TerminationJson)도 같은 형식을 쓴다. */
    static String gpsFix(GpsFixDto f) {
        Obj o = new Obj();
        o.str("fixId", f.fixId);
        o.num("sampledOffsetMs", f.sampledOffsetMs);
        o.raw("distanceMeters", SubmissionJson.formatDouble(f.distanceMeters));
        o.raw("accuracyMeters", SubmissionJson.formatDouble(f.accuracyMeters));
        o.num("fixAgeMs", f.fixAgeMs);
        if (f.sampledAt != null) o.str("sampledAt", f.sampledAt); // 생략 가능 필드
        return o.close();
    }

    /** deviceEvent 객체. 종료 보고(TerminationJson)도 같은 형식을 쓴다. */
    static String deviceEvent(DeviceEventDto e) {
        Obj o = new Obj();
        o.num("offsetMs", e.offsetMs);
        o.str("observedAt", e.observedAt);
        o.bool("foreground", e.foreground);
        o.bool("missionScreenActive", e.missionScreenActive);
        o.bool("bluetoothEnabled", e.bluetoothEnabled);
        o.bool("permissionsGranted", e.permissionsGranted);
        o.bool("locationServiceEnabled", e.locationServiceEnabled);
        o.bool("scanRunning", e.scanRunning);
        return o.close();
    }

    private static String number(Number n) {
        if (n == null) return "null";
        if (n instanceof Double || n instanceof Float) return SubmissionJson.formatDouble(n.doubleValue());
        return Long.toString(n.longValue());
    }

    /** 키를 넣은 순서대로 쓰는 JSON 객체. SubmissionJson의 내부 도구와 같은 규칙이다. */
    private static final class Obj {
        private final StringBuilder sb = new StringBuilder("{");
        private boolean first = true;

        private void key(String k) {
            if (!first) sb.append(',');
            first = false;
            SubmissionJson.quote(sb, k);
            sb.append(':');
        }

        void str(String k, String v) {
            if (v == null) throw new IllegalArgumentException("필수 문자열 필드가 null: " + k);
            key(k);
            SubmissionJson.quote(sb, v);
        }

        void strOrNull(String k, String v) {
            key(k);
            if (v == null) sb.append("null"); else SubmissionJson.quote(sb, v);
        }

        void num(String k, long v) {
            key(k);
            sb.append(v);
        }

        void numOrNull(String k, Long v) {
            key(k);
            sb.append(v == null ? "null" : v.toString());
        }

        void dblOrNull(String k, Double v) {
            key(k);
            sb.append(v == null ? "null" : SubmissionJson.formatDouble(v));
        }

        void bool(String k, boolean v) {
            key(k);
            sb.append(v ? "true" : "false");
        }

        void boolOrNull(String k, Boolean v) {
            key(k);
            sb.append(v == null ? "null" : (v ? "true" : "false"));
        }

        void raw(String k, String json) {
            key(k);
            sb.append(json);
        }

        String close() {
            return sb.append('}').toString();
        }
    }
}
