package com.senseloop.core.session.api;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.AdvertisementProcessor;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.ble.ServerTimeReference;
import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.DistanceCalculator;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.session.ObservationContext;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.PhaseClock;
import com.senseloop.core.session.PhaseTimeline;
import org.junit.Test;

import java.util.List;

import static org.junit.Assert.*;

/** API v1.3 §5 관측 A 예시(ev-1, s2)를 Core 기록에서 그대로 만들어 낼 수 있는가. */
public class SessionDtoMapperTest {

    static final String BOOT = "boot-1";
    static final long ANCHOR_NS = 10_000_000_000L;
    static final long ACTIVE_AT_MS = 1_795_327_200_000L; // 2026-11-22T06:00:00Z
    static final String V13_RAW = "DAlkZW1vLXNlbnNvcgMDGhgLFhoYMAKeB/2EAms=";
    static final DistanceCalculator LAT_AS_DISTANCE = new DistanceCalculator() {
        @Override
        public double distanceMeters(double sLat, double sLon, double lat, double lon) { return lat; }
    };

    static long ns(long offsetMs) { return ANCHOR_NS + offsetMs * 1_000_000L; }

    private static PhaseTimeline exampleTimeline() {
        PhaseClock clock = PhaseClock.start(Phase.ACTIVE, ANCHOR_NS, BOOT,
                new ServerTimeReference(ACTIVE_AT_MS, ANCHOR_NS, BOOT));
        PhaseTimeline t = new PhaseTimeline(clock, CoreRules.defaults(), 36.628, 127.457,
                LAT_AS_DISTANCE, DeviceState.allOk(), false);
        // 예시의 f0·f1·f2: 15초마다, 거리 35m·정확도 10m·나이 1초
        for (long at = 0; at <= 30_000; at += 15_000) {
            long sampledAtMs = ACTIVE_AT_MS + at - 1_000;
            t.applyLocation(new LocationSample(35, 0, 10, ns(at) - 1_000_000_000L, sampledAtMs), ns(at), BOOT);
        }
        return t;
    }

    @Test
    public void v13Example_ev1_fieldsMatch() {
        PhaseTimeline t = exampleTimeline();
        byte[] ad = java.util.Base64.getDecoder().decode(V13_RAW);
        SensorTarget target = new SensorTarget("sensor 01", "demo-sensor", PacketType.GENERAL);
        BleObservation ble = AdvertisementProcessor.process(target,
                AdvertisementInput.fromAdvertisingBytes(ad, null, -61, ns(30_000), 0L), ACTIVE_AT_MS + 30_000);
        ObservationContext ctx = t.recordTargetObservation(ns(30_000), BOOT);

        ObservationDto d = SessionDtoMapper.toObservationDto("ev-1", "sensor 01", "rule-1", ble, ctx);

        assertEquals("ev-1", d.eventId);
        assertEquals("sensor 01", d.sensorId);
        assertEquals("rule-1", d.ruleVersion);
        assertEquals("2026-11-22T06:00:30Z", d.observedAt);
        assertEquals("2026-11-22T06:00:29Z", d.measuredAt);
        assertEquals("ACTIVE", d.phase);
        assertEquals(30_000, d.offsetMs);
        assertTrue(d.targetObserved);
        assertTrue(d.packetParsed);
        assertEquals(35.0, d.distanceMeters, 0.0);
        assertEquals(10.0, d.accuracyMeters, 0.0);
        assertEquals(Long.valueOf(1_000), d.fixAgeMs);
        assertEquals("2026-11-22T06:00:00Z", d.phaseAnchorAt);
        assertEquals(Integer.valueOf(8), d.serviceDataLengthBytes);
        assertEquals(Boolean.FALSE, d.extraBytesPresent);
        assertNull(d.timestampErrorCode);
        assertEquals(V13_RAW, d.advertisement.rawData);

        assertEquals("f2", d.gpsFix.fixId);
        assertEquals(30_000, d.gpsFix.sampledOffsetMs);
        assertEquals(35.0, d.gpsFix.distanceMeters, 0.0);
        assertEquals(10.0, d.gpsFix.accuracyMeters, 0.0);
        assertEquals(1_000, d.gpsFix.fixAgeMs);
        assertEquals("2026-11-22T06:00:29Z", d.gpsFix.sampledAt);

        assertEquals(30_000, d.deviceEvent.offsetMs);
        assertEquals("2026-11-22T06:00:30Z", d.deviceEvent.observedAt);
        assertTrue(d.deviceEvent.foreground && d.deviceEvent.missionScreenActive && d.deviceEvent.bluetoothEnabled
                && d.deviceEvent.permissionsGranted && d.deviceEvent.locationServiceEnabled && d.deviceEvent.scanRunning);
    }

    @Test
    public void v13CompletionExample_intervalsAndInitialDeviceEvent() {
        PhaseTimeline t = exampleTimeline();
        t.applyLocation(new LocationSample(35, 0, 10, ns(45_000) - 1_000_000_000L, null), ns(45_000), BOOT);
        // 예시 s2: gpsIntervals [0,15000)f0 [15000,30000)f1 [30000,45000)f2 [45000,58000)f3
        List<GpsIntervalDto> iv = SessionDtoMapper.toIntervalDtos(t.gpsIntervalsUntil(58_000));
        assertEquals(4, iv.size());
        long[][] expect = {{0, 15_000}, {15_000, 30_000}, {30_000, 45_000}, {45_000, 58_000}};
        for (int i = 0; i < 4; i++) {
            assertEquals(expect[i][0], iv.get(i).startOffsetMs);
            assertEquals(expect[i][1], iv.get(i).endOffsetMs);
            assertEquals("f" + i, iv.get(i).fixId);
        }
        assertEquals(58_000, t.totalsAt(58_000).getTotalValidScanMs());

        List<DeviceEventDto> ev = SessionDtoMapper.toDeviceEventDtos(t.getDeviceEvents());
        assertEquals(1, ev.size());
        assertEquals(0, ev.get(0).offsetMs);
        assertEquals("2026-11-22T06:00:00Z", ev.get(0).observedAt);
    }

    @Test
    public void noFix_observationHasNullGpsFields() {
        PhaseClock clock = PhaseClock.start(Phase.ACTIVE, ANCHOR_NS, BOOT,
                new ServerTimeReference(ACTIVE_AT_MS, ANCHOR_NS, BOOT));
        PhaseTimeline t = new PhaseTimeline(clock, CoreRules.defaults(), 0, 0, LAT_AS_DISTANCE,
                DeviceState.allOk(), false);
        byte[] ad = java.util.Base64.getDecoder().decode(V13_RAW);
        BleObservation ble = AdvertisementProcessor.process(
                new SensorTarget("sensor 01", "demo-sensor", PacketType.GENERAL),
                AdvertisementInput.fromAdvertisingBytes(ad, null, null, ns(5_000), 0L), null);
        ObservationDto d = SessionDtoMapper.toObservationDto("ev-2", "sensor 01", "rule-1", ble,
                t.recordTargetObservation(ns(5_000), BOOT));
        assertNull(d.gpsFix);
        assertNull(d.distanceMeters);
        assertNull(d.accuracyMeters);
        assertNull(d.fixAgeMs);
        assertNotNull(d.deviceEvent);
    }

    @Test
    public void rfc3339Millis_formats() {
        assertEquals("2026-11-22T06:00:30Z", ApiFormats.rfc3339UtcMillis(1_795_327_230_000L));
        assertEquals("2026-11-22T06:00:30.250Z", ApiFormats.rfc3339UtcMillis(1_795_327_230_250L));
        assertEquals("2026-11-22T06:00:30.005Z", ApiFormats.rfc3339UtcMillis(1_795_327_230_005L));
    }
}
