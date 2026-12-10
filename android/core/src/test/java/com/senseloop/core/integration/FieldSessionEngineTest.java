package com.senseloop.core.integration;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.SensorBindingDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.SettingsDto;
import com.senseloop.core.session.CoreRules;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.DistanceCalculator;
import com.senseloop.core.session.LocationSample;
import com.senseloop.core.session.MiningEvaluation;
import com.senseloop.core.session.ObservationOutcome;
import com.senseloop.core.session.Phase;
import com.senseloop.core.session.PhaseTimeline;
import com.senseloop.core.session.queue.InMemoryObservationQueueStore;
import com.senseloop.core.session.queue.ObservationQueue;
import com.senseloop.core.session.queue.QueuedObservation;
import com.senseloop.core.session.store.FreezeResult;
import com.senseloop.core.session.store.InMemoryCompletionEvidenceStore;

import org.junit.Before;
import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * FieldSessionEngine: 시작 응답 → GPS_PENDING → GPS 인증 → ACTIVE → 완료 근거 동결 순서를 가짜 시계로 확인한다.
 * 수치는 Backend API v1.3 §4 시작 응답 예시와 §6 완료 예시(s2 일반 관측 58초, s1 GHOST 75초)에 맞췄다.
 */
public class FieldSessionEngineTest {

    static final String BOOT = "boot-1";
    static final double LAT = 36.628, LON = 127.457;
    /** 시험용 거리: 센서와 표본의 위도 차이(숫자)를 그대로 미터로 본다. 예를 들어 위도를 35만큼 옮긴 표본은 35m다. */
    static final DistanceCalculator LAT_DIFF_METERS = new DistanceCalculator() {
        @Override public double distanceMeters(double sLat, double sLon, double lat, double lon) {
            return Math.abs(lat - sLat);
        }
    };

    static final class FakeClock implements MonotonicClock {
        long nanos = 50_000_000_000L;
        String boot = BOOT;
        @Override public long elapsedRealtimeNanos() { return nanos; }
        @Override public String bootId() { return boot; }
        void advanceMs(long ms) { nanos += ms * 1_000_000L; }
    }

    FakeClock clock;
    ObservationQueue queue;
    InMemoryCompletionEvidenceStore evidence;
    int nextEvent;
    final FieldSessionEngine.EventIds ids = new FieldSessionEngine.EventIds() {
        @Override public String next() { return "ev-" + (++nextEvent); }
    };

    @Before
    public void setUp() {
        clock = new FakeClock();
        evidence = new InMemoryCompletionEvidenceStore();
        queue = new ObservationQueue(new InMemoryObservationQueueStore(), new ObservationQueue.Clock() {
            @Override public long nowElapsedMs() { return clock.nanos / 1_000_000L; }
            @Override public Long nowTrustedEpochMs() { return 1_795_327_200_000L; }
        });
    }

    static SessionViewDto startView(String coreRuleVersion) {
        SessionViewDto v = new SessionViewDto();
        v.sessionId = "s1";
        v.sensorId = "sensor 01";
        v.status = "GPS_PENDING";
        v.startedAt = "2026-11-22T05:59:50Z";
        v.gpsDeadlineAt = "2026-11-22T06:02:50Z";
        v.serverNow = "2026-11-22T05:59:50Z";
        v.coreRuleVersion = coreRuleVersion;
        SensorBindingDto b = new SensorBindingDto();
        b.labId = "sensor 01";
        b.bleName = "demo-sensor";
        b.packetType = "GENERAL";
        b.latitude = LAT;
        b.longitude = LON;
        v.sensorBinding = b;
        SettingsDto s = new SettingsDto();
        s.version = "cfg-2";
        s.ruleVersion = "rule-2";
        s.initialHp = 75;
        s.pickaxeLevel = 1;
        s.miningDamageUnitsPerMs = 10;
        s.minBleAnimationIntervalMs = 5000L;
        v.settings = s;
        return v;
    }

    static SessionViewDto activeView(String serverNow) {
        SessionViewDto v = new SessionViewDto();
        v.sessionId = "s1";
        v.sensorId = "sensor 01";
        v.status = "ACTIVE";
        v.activeAt = serverNow; // 서버는 GPS 인증을 받은 시각을 activeAt으로 기록하고 그 직후 응답한다
        v.serverNow = serverNow;
        v.coreRuleVersion = CoreRules.DEFAULT_VERSION;
        return v;
    }

    FieldSessionEngine start() {
        return FieldSessionEngine.start(startView(CoreRules.DEFAULT_VERSION), clock, CoreRules.defaults(),
                LAT_DIFF_METERS, DeviceState.allOk(), queue, evidence, ids);
    }

    /** 지금보다 ageMs 전에 찍힌 표본. distance는 LAT_DIFF_METERS 기준 미터. */
    LocationSample sample(double distance, double accuracy, long ageMs) {
        return new LocationSample(LAT + distance, LON, accuracy, clock.nanos - ageMs * 1_000_000L, null);
    }

    /** Local Name + UUID 목록(181A) + Service Data(181A + 8바이트) 광고 전체 AD 바이트. */
    static byte[] adBytes(String name, int co2, int tempX100, long ts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] n = name.getBytes(StandardCharsets.UTF_8);
        out.write(n.length + 1);
        out.write(0x09);
        out.write(n, 0, n.length);
        out.write(3); out.write(0x03); out.write(0x1A); out.write(0x18);
        out.write(11); out.write(0x16); out.write(0x1A); out.write(0x18);
        out.write(co2 & 0xFF); out.write((co2 >> 8) & 0xFF);
        out.write(tempX100 & 0xFF); out.write((tempX100 >> 8) & 0xFF);
        for (int i = 0; i < 4; i++) out.write((int) ((ts >> (8 * i)) & 0xFF));
        return out.toByteArray();
    }

    AdvertisementInput ad(String name) {
        return ad(name, clock.nanos);
    }

    /** 스캔 시각(scanNanos)이 지금과 다른 광고. BLE 콜백이 늦게 도착한 경우를 흉내 낸다. */
    AdvertisementInput ad(String name, long scanNanos) {
        return AdvertisementInput.fromAdvertisingBytes(adBytes(name, 560, 1950, 1_795_327_229L),
                "D8:3A:DD:00:00:01", -61, scanNanos, 0L);
    }

    // ---------------------------------------------------------------- 시작·GPS_PENDING

    @Test
    public void unsupportedCoreRuleVersion_createsNoEngine() {
        try {
            FieldSessionEngine.start(startView("ghost-core-v0"), clock, CoreRules.defaults(), LAT_DIFF_METERS,
                    DeviceState.allOk(), queue, evidence, ids);
            fail();
        } catch (FieldSessionEngine.UnsupportedCoreRuleVersionException expected) {
            // §4: 지원하지 않는 버전이면 새 근거를 만들지 않는다
        }
    }

    @Test
    public void startRequiresGpsPendingAndBinding() {
        SessionViewDto v = startView(CoreRules.DEFAULT_VERSION);
        v.status = "ACTIVE";
        try {
            FieldSessionEngine.start(v, clock, CoreRules.defaults(), LAT_DIFF_METERS, DeviceState.allOk(), queue,
                    evidence, ids);
            fail();
        } catch (IllegalArgumentException expected) { }
        SessionViewDto w = startView(CoreRules.DEFAULT_VERSION);
        w.sensorBinding.latitude = null;
        try {
            FieldSessionEngine.start(w, clock, CoreRules.defaults(), LAT_DIFF_METERS, DeviceState.allOk(), queue,
                    evidence, ids);
            fail();
        } catch (IllegalArgumentException expected) { }
    }

    @Test
    public void gpsCandidate_onlyForGeneralGpsSample() {
        FieldSessionEngine e = start();
        assertNull("표본 없음", e.gpsAuthCandidate("r1"));

        e.onLocation(sample(20, 30.001, 1000));
        assertNull("정확도 30m 초과", e.gpsAuthCandidate("r1"));

        clock.advanceMs(10);
        e.onLocation(sample(50.001, 10, 1000));
        assertNull("거리 50m 초과", e.gpsAuthCandidate("r1"));

        clock.advanceMs(10);
        e.onLocation(sample(50.0, 30.0, 1000));
        clock.advanceMs(9_000);
        GpsAuthRequest r = e.gpsAuthCandidate("r1");
        assertNotNull("경계 50m·30m 포함", r);
        assertEquals("r1", r.requestId);
        assertEquals(10_000L, r.fixAgeMs);
        assertEquals(30.0, r.accuracyMeters, 0.0);
        // 시작 응답 serverNow 05:59:50 + 경과 9.02초 − 나이 10초 = 05:59:49.020
        assertEquals("2026-11-22T05:59:49.020Z", r.measuredAt);

        clock.advanceMs(20_001);
        assertNull("나이 30초 초과", e.gpsAuthCandidate("r1"));

        // 나이는 ms로 올림한다(보수적): 1,000.5ms → 1,001ms
        e.onLocation(new LocationSample(LAT + 10, LON, 10, clock.nanos - 1_000_500_000L, null));
        assertEquals(1_001L, e.gpsAuthCandidate("r2").fixAgeMs);
        assertEquals(Phase.GPS_PENDING, e.tick().phase);
    }

    @Test
    public void pendingDisplay_showsGpsDeadlineAndFullHp() {
        FieldSessionEngine e = start();
        clock.advanceMs(10_000);
        FieldSessionEngine.Display d = e.tick();
        assertEquals(75, d.hp);
        assertEquals(75, d.maxHp);
        assertEquals(Long.valueOf(170_000L), d.remainingMs);
        assertFalse(d.validGps);
        assertNull(d.miningState);
    }

    @Test
    public void pendingObservation_isQueuedAsPreActiveAndBlocksGhost() {
        FieldSessionEngine e = start();
        assertNull("다른 센서 광고", e.onAdvertisement(ad("other")));
        FieldSessionEngine.AdResult r = e.onAdvertisement(ad("demo-sensor"));
        assertNotNull(r);
        assertEquals(Phase.GPS_PENDING, r.phase);
        assertNull("GPS_PENDING 관측은 타격 판정을 하지 않는다", r.hitDecision);
        assertEquals(1, queue.pendingPhaseEventIds("s1").size());
        assertTrue(e.tick().targetObserved);

        clock.advanceMs(5_000);
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        // 엄격 표본만 75초 이상: 세션 전체 미관측이 아니므로 GHOST가 성립하면 안 된다(FR-96)
        for (int t = 0; t <= 90; t += 10) {
            e.onLocation(sample(0, 10, 1000));
            FieldSessionEngine.Display d = e.tick();
            assertFalse("t=" + t, d.miningState == MiningEvaluation.State.CONDITION_MET);
            clock.advanceMs(10_000);
        }
        assertNull(e.getFreezeResult());
    }

    // ---------------------------------------------------------------- 단계 기준점 = 서버 startedAt·activeAt

    /**
     * 서버는 관측의 phaseAnchorAt이 자기가 기록한 startedAt과 ms까지 같은지 본다(backend qualify_observation).
     * 시작 응답은 startedAt보다 늦게 만들어지므로(serverNow > startedAt) 응답 적용 순간을 기준점으로 쓰면 거절된다.
     */
    @Test
    public void pendingAnchor_isServerStartedAtNotResponseTime() {
        SessionViewDto v = startView(CoreRules.DEFAULT_VERSION);
        v.startedAt = "2026-11-22T05:59:50.000000+00:00"; // 서버 응답 형식(마이크로초 6자리, +00:00)
        v.serverNow = "2026-11-22T05:59:50.250000+00:00"; // 기록 250ms 뒤에 응답을 만들었다
        FieldSessionEngine e = FieldSessionEngine.start(v, clock, CoreRules.defaults(), LAT_DIFF_METERS,
                DeviceState.allOk(), queue, evidence, ids);
        assertNotNull(e.onAdvertisement(ad("demo-sensor")));
        String json = queue.entries("s1").get(0).getEventJson();
        assertTrue(json, json.contains("\"phaseAnchorAt\":\"2026-11-22T05:59:50Z\""));
        assertTrue("응답을 받은 순간은 startedAt에서 250ms 지난 때다", json.contains("\"offsetMs\":250"));
        assertTrue(json, json.contains("\"observedAt\":\"2026-11-22T05:59:50.250Z\""));
    }

    @Test
    public void activeAnchor_isServerActiveAtNotResponseTime() {
        FieldSessionEngine e = start();
        SessionViewDto active = activeView("2026-11-22T06:00:00.400000+00:00");
        active.activeAt = "2026-11-22T06:00:00.000000+00:00"; // GPS 인증 기록 400ms 뒤에 응답했다
        assertTrue(e.onActiveResponse(active));
        assertEquals("300초 한도도 서버 activeAt부터 잰다", Long.valueOf(299_600L), e.tick().remainingMs);

        e.onLocation(sample(35, 10, 1000));
        assertNotNull(e.onAdvertisement(ad("demo-sensor")));
        String json = queue.entries("s1").get(0).getEventJson();
        assertTrue(json, json.contains("\"phaseAnchorAt\":\"2026-11-22T06:00:00Z\""));
        assertTrue(json, json.contains("\"offsetMs\":400"));
        assertTrue(json, json.contains("\"observedAt\":\"2026-11-22T06:00:00.400Z\""));
    }

    @Test
    public void activeAnchor_shiftsConditionAndCompletionAnchor() {
        FieldSessionEngine e = start();
        e.onLocation(sample(35, 10, 1000));
        SessionViewDto active = activeView("2026-11-22T06:00:00.400000+00:00");
        active.activeAt = "2026-11-22T06:00:00.000000+00:00";
        e.onActiveResponse(active);
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(35, 10, 1000));
            if (t == 30) e.onAdvertisement(ad("demo-sensor"));
            e.tick();
        }
        // 첫 GPS 표본은 응답을 받은 순간(activeAt 뒤 400ms)에 반영된다. 그래서 채굴 시간도 그때부터 쌓인다.
        clock.advanceMs(14_999); // 응답 뒤 74,999ms = activeAt 뒤 75,399ms
        assertEquals(1, e.tick().hp);
        clock.advanceMs(1);      // activeAt 뒤 75,400ms
        assertEquals(MiningEvaluation.State.CONDITION_MET, e.tick().miningState);
        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS);
        e.tick();
        String json = e.getFreezeResult().getSubmissionJson();
        assertTrue(json, json.contains("\"activeAnchorAt\":\"2026-11-22T06:00:00Z\""));
        assertTrue(json, json.contains("\"conditionMetOffsetMs\":75400"));
    }

    @Test
    public void startWithoutStartedAt_createsNoEngine() {
        SessionViewDto v = startView(CoreRules.DEFAULT_VERSION);
        v.startedAt = null;
        try {
            FieldSessionEngine.start(v, clock, CoreRules.defaults(), LAT_DIFF_METERS, DeviceState.allOk(), queue,
                    evidence, ids);
            fail();
        } catch (IllegalArgumentException expected) { }
    }

    @Test
    public void activeResponseWithoutUsableActiveAt_isRejectedAndKeepsPendingState() {
        FieldSessionEngine e = start();
        SessionViewDto missing = activeView("2026-11-22T06:00:00Z");
        missing.activeAt = null;
        try {
            e.onActiveResponse(missing);
            fail();
        } catch (IllegalArgumentException expected) { }
        SessionViewDto later = activeView("2026-11-22T06:00:00Z");
        later.activeAt = "2026-11-22T06:00:00.001Z"; // 응답 시각보다 늦은 단계 시작은 모순이다
        try {
            e.onActiveResponse(later);
            fail();
        } catch (IllegalArgumentException expected) { }
        assertEquals("거절한 응답은 상태를 바꾸지 않는다", Phase.GPS_PENDING, e.getPhase());
        assertTrue("올바른 응답은 그다음에 받을 수 있다", e.onActiveResponse(activeView("2026-11-22T06:00:00Z")));
        assertEquals(Phase.ACTIVE, e.getPhase());
    }

    // ---------------------------------------------------------------- ACTIVE

    @Test
    public void duplicateActiveResponse_doesNotMoveAnchor() {
        FieldSessionEngine e = start();
        assertTrue(e.onActiveResponse(activeView("2026-11-22T06:00:00Z")));
        clock.advanceMs(7_000);
        assertFalse(e.onActiveResponse(activeView("2026-11-22T06:00:07Z")));
        assertEquals(Long.valueOf(293_000L), e.tick().remainingMs);
    }

    @Test
    public void activeResponse_reusesFreshPendingSampleAsFirstFix() {
        FieldSessionEngine e = start();
        e.onLocation(sample(35, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        assertTrue(e.tick().validGps);
    }

    @Test
    public void normalCompletion_freezesAtConditionAndStopsInput() {
        FieldSessionEngine e = start();
        e.onLocation(sample(35, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z")); // f0: offset 0, age 1000

        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(35, 10, 1000));
            if (t == 30) {
                FieldSessionEngine.AdResult hit = e.onAdvertisement(ad("demo-sensor"));
                assertEquals(ObservationOutcome.HitDecision.ACCEPTED, hit.hitDecision);
                assertEquals("ev-1", hit.strikeCue.getEventId()); // 연출만 재생하고 피해는 없다
                assertEquals(45, e.tick().hp);                    // 75 − 30초 × 1.0
            }
            assertEquals(MiningEvaluation.State.MINING, e.tick().miningState);
        }
        assertEquals(75, e.tick().maxHp);
        clock.advanceMs(14_999); // offset 74,999
        assertEquals(1, e.tick().hp);
        assertNull(e.getFreezeResult());

        clock.advanceMs(1); // offset 75,000: HP 0 + 30초 + 적격 관측
        FieldSessionEngine.Display d = e.tick();
        assertEquals(MiningEvaluation.State.CONDITION_MET, d.miningState);
        assertFalse("늦은 BLE 콜백을 기다리는 동안은 아직 끝나지 않았다", d.activityEnded);
        assertEquals(0, d.hp);
        assertNull("대기 중에는 동결하지 않는다", e.getFreezeResult());

        clock.advanceMs(FieldSessionEngine.BLE_CALLBACK_SETTLE_MS - 1); // offset 75,999
        e.tick();
        assertNull("75,999에도 아직 대기 중이다", e.getFreezeResult());
        clock.advanceMs(1); // offset 76,000: 대기 끝
        d = e.tick();
        assertTrue(d.activityEnded);
        FreezeResult f = e.getFreezeResult();
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        assertTrue("조건 성립 시각은 기다린 만큼 밀리지 않는다", f.getSubmissionJson().contains("\"conditionMetOffsetMs\":75000"));
        assertTrue(f.getSubmissionJson().contains("\"evidencePersistedOffsetMs\":76000"));
        assertTrue(f.getSubmissionJson().contains("\"outcomeClaim\":\"OBSERVED_COMPLETE\""));
        assertTrue(f.getSubmissionJson().contains("\"miningActiveMs\":75000"));
        assertTrue(f.getSubmissionJson().contains("\"targetEventCount\":1"));
        assertFalse("bonusHits는 완료 요청에서 없어졌다", f.getSubmissionJson().contains("bonusHits"));

        clock.advanceMs(1_000);
        assertNull("동결 뒤 광고는 받지 않는다", e.onAdvertisement(ad("demo-sensor")));
        assertNull("동결 뒤 위치는 받지 않는다", e.onLocation(sample(35, 10, 0)));
        assertEquals(1, queue.entries("s1").size());
        assertEquals(QueuedObservation.State.PENDING, queue.entries("s1").get(0).getState());
        assertTrue(queue.entries("s1").get(0).isActiveQualifiedCandidate());
    }

    /** 엄격 표본(d10·acc10)을 15초마다 0~60초 넣고, ACTIVE 75초 직전까지 진행한 엔진. Lv.1이라 GHOST 조건은 75초에 성립한다. */
    FieldSessionEngine ghostReadyEngine() {
        FieldSessionEngine e = start();
        e.onLocation(sample(10, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        for (int t = 15; t <= 60; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(10, 10, 1000));
        }
        assertNull(e.getFreezeResult());
        return e;
    }

    @Test
    public void advertisementScannedAfterCondition_freezesGhostFirstAndIsIgnored() {
        FieldSessionEngine e = ghostReadyEngine();
        clock.advanceMs(15_500);
        // offset 75,500: 75초에 GHOST 조건이 이미 성립했다. tick·위치보다 75.5초에 스캔한 대상 광고가 먼저 들어온다
        assertNull("조건 뒤에 스캔한 광고는 받지 않는다", e.onAdvertisement(ad("demo-sensor")));
        assertNull("아직 대기 중이라 동결하지 않는다", e.getFreezeResult());
        clock.advanceMs(500); // offset 76,000: 대기 끝
        e.tick();
        FreezeResult f = e.getFreezeResult();
        assertNotNull(f);
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        assertTrue(f.getSubmissionJson().contains("\"outcomeClaim\":\"NEGATIVE_COMPLETE\""));
        assertTrue(f.getSubmissionJson().contains("\"conditionMetOffsetMs\":75000"));
        assertTrue(f.getSubmissionJson().contains("\"targetEventCount\":0"));
        assertTrue("조건 뒤 광고는 큐에 넣지 않는다", queue.entries("s1").isEmpty());
    }

    @Test
    public void lateCallbackScannedAtConditionMillisecond_isReflectedBeforeFreeze() {
        FieldSessionEngine e = ghostReadyEngine();
        clock.advanceMs(15_000);
        long scannedAt75000 = clock.nanos;
        clock.advanceMs(500);
        // 75초에 스캔했지만 콜백은 75.5초에 도착했다. 같은 밀리초 관측이므로 동결 전에 반영한다(API §6).
        FieldSessionEngine.AdResult r = e.onAdvertisement(ad("demo-sensor", scannedAt75000));
        assertNotNull(r);
        assertEquals(ObservationOutcome.HitDecision.HP_ZERO, r.hitDecision); // HP 0이라 연출은 없다
        clock.advanceMs(500); // offset 76,000: 대기 끝
        e.tick();
        assertObservedCompleteAt75000(e);
    }

    /**
     * PR #9 리뷰 P1-2: 같은 밀리초 관측의 콜백보다 tick()이 먼저 실행돼도 일반 완료로 판정한다.
     * 예전에는 tick()이 GHOST(NEGATIVE_COMPLETE)로 바로 동결해서, 뒤이어 도착한 콜백을 버렸다.
     */
    @Test
    public void tickBeforeLateCallbackAtConditionMillisecond_stillReflectsIt() {
        FieldSessionEngine e = ghostReadyEngine();
        clock.advanceMs(15_000);
        long scannedAt75000 = clock.nanos;
        clock.advanceMs(500);
        FieldSessionEngine.Display d = e.tick(); // offset 75,500: GHOST 조건은 성립했지만 콜백이 아직 안 왔다
        assertEquals(MiningEvaluation.State.CONDITION_MET, d.miningState);
        assertNull("대기 중에는 동결하지 않는다", e.getFreezeResult());
        assertNotNull(e.onAdvertisement(ad("demo-sensor", scannedAt75000)));
        clock.advanceMs(500); // offset 76,000
        e.tick();
        assertObservedCompleteAt75000(e);
    }

    /** 위치·기기 상태 입력이 늦은 콜백보다 먼저 와도 같다(예전에는 이 입력들도 바로 동결했다). */
    @Test
    public void locationAndDeviceStateBeforeLateCallback_stillReflectIt() {
        FieldSessionEngine e = ghostReadyEngine();
        clock.advanceMs(15_000);
        long scannedAt75000 = clock.nanos;
        clock.advanceMs(200);
        assertNotNull("대기 중 위치 표본은 받는다", e.onLocation(sample(10, 10, 0)));
        clock.advanceMs(100);
        e.onDeviceState(new DeviceState(true, true, true, true, true, false)); // 스캔이 멈췄다(조건 성립 뒤의 일)
        assertNull(e.getFreezeResult());
        assertNotNull(e.onAdvertisement(ad("demo-sensor", scannedAt75000)));
        clock.advanceMs(700); // offset 76,000
        e.tick();
        assertObservedCompleteAt75000(e);
    }

    /**
     * 300초 한도 바로 앞에서 GHOST 조건이 성립하는 엔진.
     * 225초까지는 일반 표본(d35)만 넣고, 229.5초부터 엄격 표본(d10·acc10)을 15초마다 넣는다.
     * 엄격 스캔 70초가 299.5초에 채워진다. HP는 이미 0이다. 돌려줄 때 시각은 offset 299,500이다.
     */
    FieldSessionEngine ghostNearLimitEngine() {
        FieldSessionEngine e = start();
        e.onLocation(sample(35, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        for (int t = 15; t <= 225; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(35, 10, 1000));
            e.tick();
        }
        clock.advanceMs(4_500); // offset 229,500: 첫 엄격 표본
        e.onLocation(sample(10, 10, 0));
        e.tick();
        for (int t = 0; t < 4; t++) { // 244,500 · 259,500 · 274,500 · 289,500
            clock.advanceMs(15_000);
            e.onLocation(sample(10, 10, 0));
            e.tick();
        }
        clock.advanceMs(10_000); // offset 299,500 = 229,500 + 70,000
        e.onLocation(sample(10, 10, 0));
        assertNull(e.getFreezeResult());
        return e;
    }

    private void assertObservedCompleteNearLimit(FieldSessionEngine e) {
        FreezeResult f = e.getFreezeResult();
        assertNotNull(f);
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        String json = f.getSubmissionJson();
        assertTrue(json, json.contains("\"outcomeClaim\":\"OBSERVED_COMPLETE\""));
        assertTrue(json, json.contains("\"conditionMetOffsetMs\":299500"));
        assertTrue("한도 − 여유분(299,800)에서 동결한다", json.contains("\"evidencePersistedOffsetMs\":299800"));
        assertTrue(json.contains("\"targetEventCount\":1"));
        assertTrue(e.isActivityEnded());
    }

    /**
     * PR #9 리뷰(12/9): 300초 한도 직전에도 tick()이 같은 시각 콜백보다 먼저 오면 일반 완료여야 한다.
     * 예전에는 299,000ms 뒤에 성립한 조건을 바로 동결해서 299,600ms에 도착한 콜백을 버렸다(NEGATIVE_COMPLETE).
     */
    @Test
    public void nearLimit_tickBeforeLateCallback_stillObservedComplete() {
        FieldSessionEngine e = ghostNearLimitEngine();
        long scannedAt299500 = clock.nanos;
        FieldSessionEngine.Display d = e.tick(); // offset 299,500: GHOST 조건 성립, 콜백은 아직
        assertEquals(MiningEvaluation.State.CONDITION_MET, d.miningState);
        assertNull("299,800 전에는 동결하지 않는다", e.getFreezeResult());
        clock.advanceMs(100); // offset 299,600: 콜백 도착
        assertNotNull(e.onAdvertisement(ad("demo-sensor", scannedAt299500)));
        clock.advanceMs(150); // offset 299,750
        e.tick();
        assertNull(e.getFreezeResult());
        clock.advanceMs(50); // offset 299,800
        e.tick();
        assertObservedCompleteNearLimit(e);
    }

    /** 같은 상황에서 콜백이 tick()보다 먼저 와도 결과가 같다. */
    @Test
    public void nearLimit_callbackBeforeTick_observedComplete() {
        FieldSessionEngine e = ghostNearLimitEngine();
        assertNotNull(e.onAdvertisement(ad("demo-sensor"))); // offset 299,500
        e.tick();
        assertNull(e.getFreezeResult());
        clock.advanceMs(300); // offset 299,800
        e.tick();
        assertObservedCompleteNearLimit(e);
    }

    /** 콜백이 오지 않으면 299,800에 GHOST로 동결하고, 저장 시각은 300초 안이다. */
    @Test
    public void nearLimit_noCallback_ghostFrozenBeforeLimit() {
        FieldSessionEngine e = ghostNearLimitEngine();
        e.tick();
        clock.advanceMs(300);
        e.tick();
        FreezeResult f = e.getFreezeResult();
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        assertTrue(f.getSubmissionJson().contains("\"outcomeClaim\":\"NEGATIVE_COMPLETE\""));
        assertTrue(f.getSubmissionJson().contains("\"evidencePersistedOffsetMs\":299800"));
    }

    /** 조건이 한도 − 여유분(299,800)보다 늦게 성립하면 기다리지 않고 동결한다. 기다리면 근거 저장이 300초를 넘어 LATE가 된다. */
    @Test
    public void conditionAfterLatestSafeFreeze_freezesWithoutWaiting() {
        FieldSessionEngine e = start();
        e.onLocation(sample(35, 10, 1000)); // 일반만 만족(엄격 아님) → GHOST 후보가 생기지 않는다
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        for (int t = 15; t <= 285; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(35, 10, 1000));
            e.tick();
        }
        clock.advanceMs(14_900); // offset 299,900: 첫 적격 관측 → 일반 완료 조건 성립
        assertNotNull(e.onAdvertisement(ad("demo-sensor")));
        e.tick();
        FreezeResult f = e.getFreezeResult();
        assertNotNull("299,800보다 늦게 성립했으니 바로 동결한다", f);
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        assertTrue(f.getSubmissionJson().contains("\"conditionMetOffsetMs\":299900"));
        assertTrue(f.getSubmissionJson().contains("\"evidencePersistedOffsetMs\":299900"));
    }

    @Test
    public void recommendedTickDelay_isShortOnlyInFinalWindowOfActive() {
        FieldSessionEngine e = start();
        assertEquals("GPS_PENDING", 500L, e.recommendedTickDelayMs(500));
        e.onLocation(sample(35, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        assertEquals(500L, e.recommendedTickDelayMs(500));
        for (int t = 15; t <= 285; t += 15) {
            clock.advanceMs(15_000);
            e.onLocation(sample(35, 10, 1000));
            e.tick();
        }
        clock.advanceMs(11_999); // offset 296,999: 남은 3,001ms
        assertEquals(500L, e.recommendedTickDelayMs(500));
        clock.advanceMs(1); // offset 297,000: 남은 3,000ms
        assertEquals(FieldSessionEngine.FINAL_TICK_INTERVAL_MS, e.recommendedTickDelayMs(500));
        assertEquals("원래 간격이 더 짧으면 그대로", 20L, e.recommendedTickDelayMs(20));
        clock.advanceMs(3_001); // offset 300,001: 한도를 넘었다
        e.tick();
        assertTrue(e.isActivityEnded());
        assertEquals("활동이 끝나면 원래 간격", 500L, e.recommendedTickDelayMs(500));
    }

    @Test
    public void finalWindowCoversEveryWaitThatHitsTheLimit() {
        assertTrue(FieldSessionEngine.FINAL_TICK_WINDOW_MS
                > FieldSessionEngine.BLE_CALLBACK_SETTLE_MS + FieldSessionEngine.FREEZE_SAFETY_MARGIN_MS);
        assertTrue("동결이 늦게 시작해도 저장할 시간이 남아야 한다",
                FieldSessionEngine.FINAL_TICK_INTERVAL_MS < FieldSessionEngine.FREEZE_SAFETY_MARGIN_MS);
    }

    private void assertObservedCompleteAt75000(FieldSessionEngine e) {
        FreezeResult f = e.getFreezeResult();
        assertNotNull(f);
        assertEquals(FreezeResult.Status.FROZEN, f.getStatus());
        assertTrue("GHOST가 아니라 일반 완료", f.getSubmissionJson().contains("\"outcomeClaim\":\"OBSERVED_COMPLETE\""));
        assertTrue(f.getSubmissionJson().contains("\"conditionMetOffsetMs\":75000"));
        assertTrue(f.getSubmissionJson().contains("\"targetObserved\":true"));
        assertTrue(f.getSubmissionJson().contains("\"targetEventCount\":1"));
        assertEquals(1, queue.entries("s1").size());
        assertTrue(e.isActivityEnded());
    }

    @Test
    public void deviceStop_endsActivityWithoutFreeze() {
        FieldSessionEngine e = start();
        e.onLocation(sample(10, 10, 1000));
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        clock.advanceMs(10_000);
        e.onDeviceState(new DeviceState(true, true, false, true, true, true)); // Bluetooth OFF
        FieldSessionEngine.Display d = e.tick();
        assertEquals(MiningEvaluation.State.STOPPED, d.miningState);
        assertTrue(d.activityEnded);
        assertNull(e.getFreezeResult());
        assertNotNull(e.getStopReason());
        assertNull(e.onAdvertisement(ad("demo-sensor")));
    }

    @Test
    public void rebootDuringActive_endsActivityWithoutNewEvidence() {
        FieldSessionEngine e = start();
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        clock.boot = "boot-2";
        FieldSessionEngine.Display d = e.tick();
        assertTrue(d.activityEnded);
        assertNull(d.remainingMs);
    }

    @Test
    public void timeLimitWithoutCondition_endsActivity() {
        FieldSessionEngine e = start();
        e.onActiveResponse(activeView("2026-11-22T06:00:00Z"));
        clock.advanceMs(300_001);
        FieldSessionEngine.Display d = e.tick();
        assertEquals(MiningEvaluation.State.TIME_LIMIT_REACHED, d.miningState);
        assertEquals(Long.valueOf(0L), d.remainingMs);
        assertTrue(d.activityEnded);
        List<QueuedObservation> none = queue.entries("s1");
        assertTrue(none.isEmpty());
    }

    @Test
    public void locationRejectedResultIsReported() {
        FieldSessionEngine e = start();
        assertEquals(PhaseTimeline.FixResult.REJECTED_INVALID, e.onLocation(sample(Double.NaN, 10, 1000)));
    }
}
