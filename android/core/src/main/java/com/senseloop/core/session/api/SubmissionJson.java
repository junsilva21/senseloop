package com.senseloop.core.session.api;

import java.util.List;
import java.util.Locale;

/**
 * 완료 근거 본문을 JSON 문자열로 만든다 (Backend API v1.3 §6).
 *
 * 무엇인지: CompletionSubmissionDto 전용 JSON 직렬화기다. 외부 라이브러리를 쓰지 않는다.
 * 왜 직접 만드는지: 같은 sessionId의 재제출은 "정확히 같은 JSON/해시"여야 한다(§6). 그래서 본문 문자열을 한 번만 만들어
 *   단말에 저장하고, 재전송 때는 그 문자열을 그대로 보낸다. 이 클래스는 같은 DTO에서 항상 같은 바이트를 낸다.
 *   그리고 Gson 같은 라이브러리를 Core 모듈 의존성에 넣지 않아도 된다.
 * 어떻게 동작하는지:
 *   - 키 순서는 §6 필드 표 순서로 고정한다. JSON 의미에는 영향이 없지만 바이트가 매번 같아진다.
 *   - `| null` 필드(recordId)는 null을 그대로 쓴다. `?` 필드(gpsFixes[].sampledAt)는 값이 없으면 키를 뺀다(§1 표기 규칙).
 *   - 소수 거리·정확도는 정수이면 "35"처럼, 아니면 Java Double.toString으로 쓴다. NaN·무한대는 거절한다.
 *   - evidencePersistedOffsetMs가 null인 봉인본은 그 키를 빼고 쓴다. 봉인본은 서버로 보내지 않는다.
 */
public final class SubmissionJson {
    private SubmissionJson() {}

    public static String write(CompletionSubmissionDto d) {
        if (d == null) throw new IllegalArgumentException("dto");
        Obj o = new Obj();
        o.str("settingsVersion", d.settingsVersion);
        o.str("ruleVersion", d.ruleVersion);
        o.str("coreRuleVersion", d.coreRuleVersion);
        o.str("activeAnchorAt", d.activeAnchorAt);
        o.str("outcomeClaim", d.outcomeClaim);
        o.num("conditionMetOffsetMs", d.conditionMetOffsetMs);
        if (d.evidencePersistedOffsetMs != null) o.num("evidencePersistedOffsetMs", d.evidencePersistedOffsetMs);
        o.num("totalValidScanMs", d.totalValidScanMs);
        o.num("qualifiedNegativeScanMs", d.qualifiedNegativeScanMs);
        o.num("miningActiveMs", d.miningActiveMs);
        o.num("finalHp", d.finalHp);
        o.bool("targetObserved", d.targetObserved);
        o.bool("preActiveTargetObserved", d.preActiveTargetObserved);
        o.bool("activeQualifiedTargetObserved", d.activeQualifiedTargetObserved);
        o.raw("observedEventIds", strings(d.observedEventIds));

        StringBuilder intervals = new StringBuilder("[");
        for (int i = 0; i < d.gpsIntervals.size(); i++) {
            GpsIntervalDto g = d.gpsIntervals.get(i);
            if (i > 0) intervals.append(',');
            Obj x = new Obj();
            x.num("startOffsetMs", g.startOffsetMs);
            x.num("endOffsetMs", g.endOffsetMs);
            x.str("fixId", g.fixId);
            intervals.append(x.close());
        }
        o.raw("gpsIntervals", intervals.append(']').toString());

        Obj m = new Obj();
        m.bool("complete", d.observationManifest.complete);
        m.num("targetEventCount", d.observationManifest.targetEventCount);
        m.raw("eventIds", strings(d.observationManifest.eventIds));
        m.num("sealedAtOffsetMs", d.observationManifest.sealedAtOffsetMs);
        o.raw("observationManifest", m.close());

        StringBuilder uploads = new StringBuilder("[");
        for (int i = 0; i < d.researchUploads.size(); i++) {
            ResearchUploadDto u = d.researchUploads.get(i);
            if (i > 0) uploads.append(',');
            uploads.append(researchUpload(u));
        }
        o.raw("researchUploads", uploads.append(']').toString());

        StringBuilder fixes = new StringBuilder("[");
        for (int i = 0; i < d.gpsFixes.size(); i++) {
            GpsFixDto f = d.gpsFixes.get(i);
            if (i > 0) fixes.append(',');
            Obj x = new Obj();
            x.str("fixId", f.fixId);
            x.num("sampledOffsetMs", f.sampledOffsetMs);
            x.dbl("distanceMeters", f.distanceMeters);
            x.dbl("accuracyMeters", f.accuracyMeters);
            x.num("fixAgeMs", f.fixAgeMs);
            if (f.sampledAt != null) x.str("sampledAt", f.sampledAt); // 생략 가능 필드
            fixes.append(x.close());
        }
        o.raw("gpsFixes", fixes.append(']').toString());

        StringBuilder devices = new StringBuilder("[");
        for (int i = 0; i < d.deviceEvents.size(); i++) {
            DeviceEventDto e = d.deviceEvents.get(i);
            if (i > 0) devices.append(',');
            Obj x = new Obj();
            x.num("offsetMs", e.offsetMs);
            x.str("observedAt", e.observedAt);
            x.bool("foreground", e.foreground);
            x.bool("missionScreenActive", e.missionScreenActive);
            x.bool("bluetoothEnabled", e.bluetoothEnabled);
            x.bool("permissionsGranted", e.permissionsGranted);
            x.bool("locationServiceEnabled", e.locationServiceEnabled);
            x.bool("scanRunning", e.scanRunning);
            devices.append(x.close());
        }
        o.raw("deviceEvents", devices.append(']').toString());
        return o.close();
    }

    // ---------------------------------------------------------------- 작은 JSON 도구

    /** 키를 넣은 순서대로 쓰는 JSON 객체. */
    public static String researchStatusReport(String reportId, ResearchUploadDto upload) {
        Obj body = new Obj();
        body.str("reportId", reportId);
        body.raw("researchUpload", researchUpload(upload));
        return body.close();
    }

    private static String researchUpload(ResearchUploadDto upload) {
        Obj item = new Obj();
        item.str("clientUploadId", upload.clientUploadId);
        item.str("measurementId", upload.measurementId);
        item.str("measuredAt", upload.measuredAt);
        item.num("statusRevision", upload.statusRevision);
        item.str("status", upload.status);
        item.str("reportedAt", upload.reportedAt);
        item.strOrNull("recordId", upload.recordId);
        return item.close();
    }

    private static final class Obj {
        private final StringBuilder sb = new StringBuilder("{");
        private boolean first = true;

        private void key(String k) {
            if (!first) sb.append(',');
            first = false;
            quote(sb, k);
            sb.append(':');
        }

        void str(String k, String v) {
            if (v == null) throw new IllegalArgumentException("필수 문자열 필드가 null: " + k);
            key(k);
            quote(sb, v);
        }

        void strOrNull(String k, String v) {
            key(k);
            if (v == null) sb.append("null"); else quote(sb, v);
        }

        void num(String k, long v) {
            key(k);
            sb.append(v);
        }

        void dbl(String k, double v) {
            key(k);
            sb.append(formatDouble(v));
        }

        void bool(String k, boolean v) {
            key(k);
            sb.append(v ? "true" : "false");
        }

        void raw(String k, String json) {
            key(k);
            sb.append(json);
        }

        String close() {
            return sb.append('}').toString();
        }
    }

    private static String strings(List<String> values) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < values.size(); i++) {
            if (i > 0) sb.append(',');
            quote(sb, values.get(i));
        }
        return sb.append(']').toString();
    }

    static String formatDouble(double v) {
        if (Double.isNaN(v) || Double.isInfinite(v)) {
            throw new IllegalArgumentException("JSON에 쓸 수 없는 수: " + v);
        }
        if (v == Math.rint(v) && Math.abs(v) < 1e15) {
            return Long.toString((long) v);
        }
        return Double.toString(v);
    }

    static void quote(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        sb.append('"');
    }
}
