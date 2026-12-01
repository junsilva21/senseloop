package com.senseloop.core.session;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.AdvertisementProcessor;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.session.api.ObservationDto;
import com.senseloop.core.session.api.ObservationJson;
import com.senseloop.core.session.api.SessionDtoMapper;
import com.senseloop.core.session.queue.InMemoryObservationQueueStore;
import com.senseloop.core.session.queue.ObservationBatch;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.queue.QueuedObservation;
import org.junit.Test;

import java.util.Collections;
import java.util.List;
import java.util.Map;

import static com.senseloop.core.session.Timelines.*;
import static org.junit.Assert.*;

/** 실제 관측 A JSON: API v1.3 §5 예시 ev-1을 기록에서 만들어 큐에 넣고, 보내는 본문이 예시와 같은가. */
public class ObservationQueueJsonTest {

    static final String V13_RAW = "DAlkZW1vLXNlbnNvcgMDGhgLFhoYMAKeB/2EAms=";

    /** API v1.3 §5 관측 A 요청 예시의 events[0] (문서 그대로). */
    static final String V13_EV1 = "{\"eventId\":\"ev-1\",\"sensorId\":\"sensor 01\",\"ruleVersion\":\"rule-1\","
            + "\"observedAt\":\"2026-11-22T06:00:30Z\",\"measuredAt\":\"2026-11-22T06:00:29Z\",\"phase\":\"ACTIVE\","
            + "\"offsetMs\":30000,\"targetObserved\":true,\"packetParsed\":true,\"distanceMeters\":35,"
            + "\"accuracyMeters\":10,\"fixAgeMs\":1000,\"measurement\":{\"measurementId\":\"sample-1\",\"co2Kind\":\"CO2\","
            + "\"fields\":[{\"name\":\"temp\",\"value\":19.5,\"unit\":\"C\",\"valid\":true,\"errorCode\":null},"
            + "{\"name\":\"co2\",\"value\":560,\"unit\":\"ppm\",\"valid\":true,\"errorCode\":null}]},"
            + "\"advertisement\":{\"bleName\":\"demo-sensor\",\"serviceUuids\":[\"181A\"],\"mac\":null,\"rssiDbm\":-61,"
            + "\"rawEncoding\":\"BASE64\",\"rawData\":\"" + V13_RAW + "\",\"rawRef\":null},"
            + "\"parseErrorCode\":null,\"rawUnavailableReason\":null,\"parserVersion\":\"parser-v1\","
            + "\"serviceDataLengthBytes\":8,\"extraBytesPresent\":false,\"timestampErrorCode\":null,"
            + "\"phaseAnchorAt\":\"2026-11-22T06:00:00Z\",\"gpsFix\":{\"fixId\":\"f2\",\"sampledOffsetMs\":30000,"
            + "\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000,\"sampledAt\":\"2026-11-22T06:00:29Z\"},"
            + "\"deviceEvent\":{\"offsetMs\":30000,\"observedAt\":\"2026-11-22T06:00:30Z\",\"foreground\":true,"
            + "\"missionScreenActive\":true,\"bluetoothEnabled\":true,\"permissionsGranted\":true,"
            + "\"locationServiceEnabled\":true,\"scanRunning\":true}}";

    static final class FixedClock implements ObservationQueue.Clock {
        @Override public long nowElapsedMs() { return 30_000; }
        @Override public Long nowTrustedEpochMs() { return ANCHOR_AT_MS + 30_000; }
    }

    private static PhaseTimeline exampleTimeline() {
        PhaseTimeline t = active();
        for (long at = 0; at <= 30_000; at += 15_000) {
            t.applyLocation(new LocationSample(35, 0, 10, ns(at) - 1_000_000_000L, ANCHOR_AT_MS + at - 1_000),
                    ns(at), BOOT);
        }
        return t;
    }

    private static BleObservation ev1Advertisement() {
        byte[] ad = java.util.Base64.getDecoder().decode(V13_RAW);
        return AdvertisementProcessor.process(new SensorTarget("sensor 01", "demo-sensor", PacketType.GENERAL),
                AdvertisementInput.fromAdvertisingBytes(ad, null, -61, ns(30_000), 0L), ANCHOR_AT_MS + 30_000);
    }

    @SuppressWarnings("unchecked")
    @Test
    public void v13Example_ev1_queuedBodyMatchesDocument() {
        PhaseTimeline t = exampleTimeline();
        ObservationContext ctx = t.recordTargetObservation(ns(30_000), BOOT);
        ObservationDto dto = SessionDtoMapper.toObservationDto("ev-1", "sensor 01", "rule-1", ev1Advertisement(), ctx);

        ObservationQueue q = new ObservationQueue(new InMemoryObservationQueueStore(), new FixedClock());
        QueuedObservation e = q.enqueue("s2", dto, ctx);
        assertTrue(e.isActiveQualifiedCandidate());
        assertEquals(ANCHOR_AT_MS + 30_000, e.getObservedAtEpochMs());
        ObservationBatch b = q.poll(); // 첫 ACTIVE 적격 후보이므로 바로 나간다
        assertNotNull(b);

        Map<String, Object> body = (Map<String, Object>) TestJson.parse(b.getRequestJson());
        List<Object> events = (List<Object>) body.get("events");
        assertEquals(1, events.size());
        Map<String, Object> ours = (Map<String, Object>) events.get(0);
        Map<String, Object> doc = (Map<String, Object>) TestJson.parse(V13_EV1);

        // 문서 예시의 measurementId("sample-1")·parserVersion("parser-v1")은 Mock 값이다. Core 값인지만 확인하고 맞춰 비교한다.
        Map<String, Object> m = (Map<String, Object>) ours.get("measurement");
        assertEquals("sensor 01@1795327229", m.get("measurementId"));
        assertEquals("core-parser-1", ours.get("parserVersion"));
        m.put("measurementId", "sample-1");
        ours.put("parserVersion", "parser-v1");

        assertEquals(doc, ours);
        assertEquals(doc.keySet().toString(), ours.keySet().toString()); // 키 순서도 예시와 같다
    }

    @Test
    public void sameDto_alwaysSameBytes() {
        PhaseTimeline t = exampleTimeline();
        ObservationContext ctx = t.recordTargetObservation(ns(30_000), BOOT);
        ObservationDto dto = SessionDtoMapper.toObservationDto("ev-1", "sensor 01", "rule-1", ev1Advertisement(), ctx);
        assertEquals(ObservationJson.write(dto), ObservationJson.write(dto));
        assertEquals("{\"events\":[" + ObservationJson.write(dto) + "]}",
                ObservationJson.batchBody(Collections.singletonList(ObservationJson.write(dto))));
    }

    @Test
    public void numberFormat_isByteExact() {
        PhaseTimeline t = active();
        fix(t, 0, 12.5, 10); // sampledAt 없는 표본
        ObservationContext ctx = t.recordTargetObservation(ns(1_000), BOOT);
        ObservationDto dto = SessionDtoMapper.toObservationDto("ev-3", "sensor 01", "rule-1", Ads.parsed(2000, Ads.TS), ctx);
        String json = ObservationJson.write(dto);
        assertTrue(json, json.contains("{\"name\":\"temp\",\"value\":20,"));   // 20.0이 아니라 20
        assertTrue(json, json.contains("{\"name\":\"co2\",\"value\":560,"));   // 560.0이 아니라 560
        assertTrue(json, json.contains("\"distanceMeters\":12.5,"));
        assertTrue(json, json.contains("\"accuracyMeters\":10,"));
        assertFalse(json, json.contains("sampledAt")); // ? 필드는 값이 없으면 키를 뺀다
    }

    @SuppressWarnings("unchecked")
    @Test
    public void noFixAndLengthError_writeNulls() {
        PhaseTimeline t = active(); // 표본 없음
        ObservationContext ctx = t.recordTargetObservation(ns(5_000), BOOT);
        ObservationDto dto = SessionDtoMapper.toObservationDto("ev-9", "sensor 01", "rule-1", Ads.lengthError(), ctx);
        Map<String, Object> o = (Map<String, Object>) TestJson.parse(ObservationJson.write(dto));
        assertTrue(o.containsKey("gpsFix"));
        assertNull(o.get("gpsFix"));
        assertNull(o.get("distanceMeters"));
        assertNull(o.get("fixAgeMs"));
        assertNull(o.get("measurement"));
        assertNull(o.get("measuredAt"));
        assertEquals(Boolean.FALSE, o.get("packetParsed"));
        assertEquals("INVALID_LENGTH", o.get("parseErrorCode"));
        assertNull(((Map<String, Object>) o.get("advertisement")).get("rawData"));
        assertEquals("RAW_AD_BYTES_UNAVAILABLE", o.get("rawUnavailableReason"));
    }

    @Test
    public void pendingPhaseObservation_isNotImmediate_andFeedsFreezerList() {
        PhaseTimeline pendingTimeline = pending();
        ObservationContext ctx = pendingTimeline.recordTargetObservation(ns(2_000), BOOT);
        assertFalse(ctx.isActiveQualifiedCandidate());
        ObservationDto dto = SessionDtoMapper.toObservationDto("pv-1", "sensor 01", "rule-1", Ads.parsed(), ctx);
        ObservationQueue q = new ObservationQueue(new InMemoryObservationQueueStore(), new FixedClock());
        q.enqueue("s9", dto, ctx);
        assertNull(q.poll()); // GPS_PENDING 관측은 10초 배치로 간다
        assertEquals(Collections.singletonList("pv-1"), q.pendingPhaseEventIds("s9"));
    }

    @Test(expected = IllegalArgumentException.class)
    public void dtoAndContextMustBeSameObservation() {
        PhaseTimeline t = exampleTimeline();
        ObservationContext ctx30 = t.recordTargetObservation(ns(30_000), BOOT);
        ObservationContext ctx31 = t.recordTargetObservation(ns(31_000), BOOT);
        ObservationDto dto = SessionDtoMapper.toObservationDto("ev-1", "sensor 01", "rule-1", ev1Advertisement(), ctx30);
        new ObservationQueue(new InMemoryObservationQueueStore(), new FixedClock()).enqueue("s2", dto, ctx31);
    }
}
