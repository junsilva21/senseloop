package com.senseloop.core.session;

import com.senseloop.core.session.api.CompletionSubmissionDto;
import com.senseloop.core.session.api.CompletionSubmissionMapper;
import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.CompletionFreezer;
import com.senseloop.core.session.store.FreezeResult;
import com.senseloop.core.session.store.InMemoryCompletionEvidenceStore;
import com.senseloop.core.session.store.StoredCompletion;

import org.junit.Test;

import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.List;
import java.util.Map;

import static com.senseloop.core.session.Timelines.ANCHOR_AT_MS;
import static com.senseloop.core.session.Timelines.BOOT;
import static com.senseloop.core.session.Timelines.fix;
import static com.senseloop.core.session.Timelines.ns;
import static com.senseloop.core.session.Timelines.poorFix;
import static com.senseloop.core.session.Timelines.state;
import static com.senseloop.core.session.Timelines.strictFix;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * 6단계 첫 부분: 완료 근거 동결과 제출 본문 (F3 FR-63·66, TC-31·68·97, Backend Backend API §6 예시 s1·s2(2026-12-01 개정)).
 * 시간은 모두 ACTIVE 기준점부터의 ms다.
 */
public class CompletionFreezerTest {

    private static final List<String> NO_PENDING = Collections.<String>emptyList();
    private static final List<ResearchUploadState> NO_UPLOADS = Collections.<ResearchUploadState>emptyList();
    private static final DeviceState LOCATION_OFF = state(true, true, true, true, false, true);

    /** Backend API §6 일반 관측 완료 요청 예시(s2, 2026-12-01 개정). 문서의 JSON을 그대로 옮겼다. */
    static final String API_S2 = "{"
            + "\"settingsVersion\":\"cfg-2\",\"ruleVersion\":\"rule-2\",\"outcomeClaim\":\"OBSERVED_COMPLETE\","
            + "\"conditionMetOffsetMs\":75000,\"evidencePersistedOffsetMs\":76000,\"totalValidScanMs\":75000,"
            + "\"qualifiedNegativeScanMs\":0,\"miningActiveMs\":75000,\"finalHp\":0,\"targetObserved\":true,"
            + "\"observedEventIds\":[\"ev-1\"],"
            + "\"gpsIntervals\":["
            + "{\"startOffsetMs\":0,\"endOffsetMs\":15000,\"fixId\":\"f0\"},"
            + "{\"startOffsetMs\":15000,\"endOffsetMs\":30000,\"fixId\":\"f1\"},"
            + "{\"startOffsetMs\":30000,\"endOffsetMs\":45000,\"fixId\":\"f2\"},"
            + "{\"startOffsetMs\":45000,\"endOffsetMs\":60000,\"fixId\":\"f3\"},"
            + "{\"startOffsetMs\":60000,\"endOffsetMs\":75000,\"fixId\":\"f4\"}"
            + "],"
            + "\"observationManifest\":{\"complete\":true,\"targetEventCount\":1,\"eventIds\":[\"ev-1\"],"
            + "\"sealedAtOffsetMs\":75000},"
            + "\"gpsFixes\":["
            + "{\"fixId\":\"f0\",\"sampledOffsetMs\":0,\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f1\",\"sampledOffsetMs\":15000,\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f2\",\"sampledOffsetMs\":30000,\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f3\",\"sampledOffsetMs\":45000,\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f4\",\"sampledOffsetMs\":60000,\"distanceMeters\":35,\"accuracyMeters\":10,\"fixAgeMs\":1000}"
            + "],"
            + "\"deviceEvents\":[{\"offsetMs\":0,\"observedAt\":\"2026-11-22T06:00:00Z\",\"foreground\":true,"
            + "\"missionScreenActive\":true,\"bluetoothEnabled\":true,\"permissionsGranted\":true,\"scanRunning\":true,"
            + "\"locationServiceEnabled\":true}],"
            + "\"researchUploads\":[{\"clientUploadId\":\"upl-s2-ev1\",\"status\":\"PENDING\","
            + "\"reportedAt\":\"2026-11-22T06:01:16Z\",\"recordId\":null,\"measurementId\":\"sample-1\","
            + "\"measuredAt\":\"2026-11-22T06:00:29Z\",\"statusRevision\":0}],"
            + "\"coreRuleVersion\":\"ghost-core-v2\",\"activeAnchorAt\":\"2026-11-22T06:00:00Z\","
            + "\"preActiveTargetObserved\":false,\"activeQualifiedTargetObserved\":true}";

    /** Backend API §6 인정 미수신(GHOST) 완료 요청 예시(s1, Lv.3, 2026-12-01 개정). */
    static final String API_S1 = "{"
            + "\"settingsVersion\":\"cfg-2\",\"ruleVersion\":\"rule-2\",\"outcomeClaim\":\"NEGATIVE_COMPLETE\","
            + "\"conditionMetOffsetMs\":70000,\"evidencePersistedOffsetMs\":71000,\"totalValidScanMs\":70000,"
            + "\"qualifiedNegativeScanMs\":70000,\"miningActiveMs\":53572,\"finalHp\":0,\"targetObserved\":false,"
            + "\"observedEventIds\":[],"
            + "\"gpsIntervals\":["
            + "{\"startOffsetMs\":0,\"endOffsetMs\":15000,\"fixId\":\"f0\"},"
            + "{\"startOffsetMs\":15000,\"endOffsetMs\":30000,\"fixId\":\"f1\"},"
            + "{\"startOffsetMs\":30000,\"endOffsetMs\":45000,\"fixId\":\"f2\"},"
            + "{\"startOffsetMs\":45000,\"endOffsetMs\":60000,\"fixId\":\"f3\"},"
            + "{\"startOffsetMs\":60000,\"endOffsetMs\":70000,\"fixId\":\"f4\"}"
            + "],"
            + "\"observationManifest\":{\"complete\":true,\"targetEventCount\":0,\"eventIds\":[],"
            + "\"sealedAtOffsetMs\":70000},"
            + "\"gpsFixes\":["
            + "{\"fixId\":\"f0\",\"sampledOffsetMs\":0,\"distanceMeters\":20,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f1\",\"sampledOffsetMs\":15000,\"distanceMeters\":20,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f2\",\"sampledOffsetMs\":30000,\"distanceMeters\":20,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f3\",\"sampledOffsetMs\":45000,\"distanceMeters\":20,\"accuracyMeters\":10,\"fixAgeMs\":1000},"
            + "{\"fixId\":\"f4\",\"sampledOffsetMs\":60000,\"distanceMeters\":20,\"accuracyMeters\":10,\"fixAgeMs\":1000}"
            + "],"
            + "\"deviceEvents\":[{\"offsetMs\":0,\"observedAt\":\"2026-11-22T06:00:00Z\",\"foreground\":true,"
            + "\"missionScreenActive\":true,\"bluetoothEnabled\":true,\"permissionsGranted\":true,\"scanRunning\":true,"
            + "\"locationServiceEnabled\":true}],"
            + "\"researchUploads\":[],"
            + "\"coreRuleVersion\":\"ghost-core-v2\",\"activeAnchorAt\":\"2026-11-22T06:00:00Z\","
            + "\"preActiveTargetObserved\":false,\"activeQualifiedTargetObserved\":false}";

    // ---------------------------------------------------------------- 도우미

    /** 미리 정한 오프셋을 차례로 돌려주는 시계. 값이 다 떨어졌는데 부르면 실패한다(불필요한 재계산을 잡기 위해). */
    private static final class ScriptedClock implements CompletionFreezer.ActiveOffsetClock {
        private final Deque<Long> values = new ArrayDeque<Long>();
        int calls;

        ScriptedClock(Long... values) {
            this.values.addAll(Arrays.asList(values));
        }

        @Override
        public Long nowOffsetMs() {
            calls++;
            if (values.isEmpty()) throw new AssertionError("시계를 예상보다 많이 불렀다");
            return values.removeFirst();
        }
    }

    /** 시계 값으로 null을 돌려주는 시계(재부팅 등). */
    private static final CompletionFreezer.ActiveOffsetClock NULL_CLOCK = new CompletionFreezer.ActiveOffsetClock() {
        @Override
        public Long nowOffsetMs() { return null; }
    };

    private static SessionContext ctx(String sessionId) {
        return new SessionContext(sessionId, "sensor 01", "cfg-2", "rule-2", CoreRules.DEFAULT_VERSION);
    }

    private static CompletionFreezer freezer(String sessionId, CompletionEvidenceStore store,
                                             CompletionFreezer.ActiveOffsetClock clock) {
        return new CompletionFreezer(ctx(sessionId), Timelines.RULES, store, clock);
    }

    private static MiningSession apiS2() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.defaults(1));
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 35, 10, 1000);
        fix(t, 15_000, 35, 10, 1000);
        fix(t, 30_000, 35, 10, 1000);
        assertTrue(s.onAdvertisement("ev-1", Ads.parsed(), ns(30_000), BOOT).isHitAccepted());
        fix(t, 45_000, 35, 10, 1000);
        fix(t, 60_000, 35, 10, 1000);
        return s;
    }

    private static MiningSession apiS1() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.defaults(3));
        for (long at = 0; at <= 60_000; at += 15_000) fix(s.getTimeline(), at, 20, 10, 1000);
        return s;
    }

    /** s2 예시의 Research 항목: 06:00:29Z 측정, 06:01:16Z 보고, PENDING, revision 0. */
    private static ResearchUploadState s2Upload() {
        return new ResearchUploadState("upl-s2-ev1", "sample-1", Ads.TS * 1000L, 0,
                ResearchUploadState.Status.PENDING, ANCHOR_AT_MS + 76_000, null);
    }

    private static ResearchUploadState upload(String id, long measuredAtMs) {
        return new ResearchUploadState(id, "m-" + id, measuredAtMs, 0,
                ResearchUploadState.Status.PENDING, ANCHOR_AT_MS, null);
    }

    /** TestJson과 같은 형태(끝 0 제거)의 수. */
    private static java.math.BigDecimal num(long v) {
        return (java.math.BigDecimal) TestJson.parse(Long.toString(v));
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> json(String s) {
        return (Map<String, Object>) TestJson.parse(s);
    }

    @SuppressWarnings("unchecked")
    private static List<Object> list(Map<String, Object> m, String key) {
        return (List<Object>) m.get(key);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> obj(Object o) {
        return (Map<String, Object>) o;
    }

    // ---------------------------------------------------------------- API v1.3 예시 재현

    @Test
    public void api_observedExampleS2_submissionJsonEqualsDocument() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        ScriptedClock clock = new ScriptedClock(75_500L, 76_000L); // 75.5초에 조건 성립을 확인, 76초에 저장 완료
        FreezeResult r = freezer("s2", store, clock).freeze(apiS2(), NO_PENDING, Collections.singletonList(s2Upload()));

        assertEquals(FreezeResult.Status.FROZEN, r.getStatus());
        assertTrue(r.isSubmittable());
        assertEquals(Long.valueOf(76_000), r.getEvidencePersistedOffsetMs());
        assertEquals(json(API_S2), json(r.getSubmissionJson()));
        assertEquals(StoredCompletion.State.FROZEN, store.load("s2").getState());
        assertEquals(r.getSubmissionJson(), store.load("s2").getSubmissionJson());
    }

    @Test
    public void api_ghostExampleS1_submissionJsonEqualsDocument() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        FreezeResult r = freezer("s1", store, new ScriptedClock(70_000L, 71_000L))
                .freeze(apiS1(), NO_PENDING, NO_UPLOADS);

        assertEquals(FreezeResult.Status.FROZEN, r.getStatus());
        assertEquals(json(API_S1), json(r.getSubmissionJson()));
    }

    // ---------------------------------------------------------------- 2단계 저장과 같은 바이트 재사용

    @Test
    public void sealedRecordHasNoPersistedOffset_frozenRecordHasIt() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        freezer("s2", store, new ScriptedClock(75_000L, 75_004L)).freeze(apiS2(), NO_PENDING, NO_UPLOADS);

        StoredCompletion rec = store.load("s2");
        Map<String, Object> sealed = json(rec.getSealedJson());
        Map<String, Object> frozen = json(rec.getSubmissionJson());
        assertFalse(sealed.containsKey("evidencePersistedOffsetMs"));
        assertEquals(num(75_004), frozen.get("evidencePersistedOffsetMs"));
        assertEquals(Long.valueOf(75_004), rec.getEvidencePersistedOffsetMs());
        // 두 문서는 그 키 하나만 다르다
        frozen.remove("evidencePersistedOffsetMs");
        assertEquals(sealed, frozen);
    }

    @Test
    public void secondFreezeReturnsStoredBytes_evenIfSessionChangedAfterwards() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        ScriptedClock clock = new ScriptedClock(70_000L, 71_000L);
        CompletionFreezer f = freezer("s1", store, clock);
        MiningSession s = apiS1();
        String first = f.freeze(s, NO_PENDING, NO_UPLOADS).getSubmissionJson();

        // 동결 뒤에 조건 성립 전 시각(69초)의 광고가 기록되면 MiningSession의 판정은 일반 완료로 바뀐다.
        s.onAdvertisement("late", Ads.parsed(), ns(69_000), BOOT);
        assertEquals(OutcomeClaim.OBSERVED_COMPLETE, s.evaluate(80_000).getClaim());

        FreezeResult again = f.freeze(s, NO_PENDING, NO_UPLOADS);
        assertEquals(FreezeResult.Status.FROZEN, again.getStatus());
        assertSame(first, again.getSubmissionJson()); // 다시 만들지 않고 저장된 문자열을 그대로 쓴다
        assertEquals(2, clock.calls);                 // 두 번째 호출은 시계도 보지 않는다
        assertEquals(first, f.loadExisting().getSubmissionJson());
    }

    @Test
    public void tc31_tc97_persistedAtExactly300000IsFrozen() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        FreezeResult r = freezer("edge", store, new ScriptedClock(300_000L, 300_000L))
                .freeze(conditionAt300000(), NO_PENDING, NO_UPLOADS);
        assertEquals(FreezeResult.Status.FROZEN, r.getStatus());
        Map<String, Object> body = json(r.getSubmissionJson());
        assertEquals(num(300_000), body.get("conditionMetOffsetMs"));
        assertEquals(num(300_000), body.get("evidencePersistedOffsetMs"));
    }

    @Test
    public void tc97_persistedAt300001IsLate_notSubmittable() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        CompletionFreezer f = freezer("late", store, new ScriptedClock(300_000L, 300_001L));
        FreezeResult r = f.freeze(conditionAt300000(), NO_PENDING, NO_UPLOADS);

        assertEquals(FreezeResult.Status.LATE, r.getStatus());
        assertFalse(r.isSubmittable());
        assertNull(r.getSubmissionJson());
        assertEquals(Long.valueOf(300_001), r.getEvidencePersistedOffsetMs());
        StoredCompletion rec = store.load("late");
        assertEquals(StoredCompletion.State.LATE, rec.getState());
        assertNull(rec.getSubmissionJson());
        // 다시 불러도 LATE이며 새로 만들지 않는다
        assertEquals(FreezeResult.Status.LATE, f.freeze(conditionAt300000(), NO_PENDING, NO_UPLOADS).getStatus());
    }

    /** Lv.3, 246.428초부터 엄격 표본, 250초에 적격 관측 → 정확히 300.000초에 HP 0·조건 성립(MiningSessionTest와 같은 시나리오). */
    private static MiningSession conditionAt300000() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.defaults(3));
        strictFix(s.getTimeline(), 246_428);
        strictFix(s.getTimeline(), 270_000);
        assertTrue(s.onAdvertisement("e250000", Ads.parsed(), ns(250_000), BOOT).isHitAccepted());
        return s;
    }

    @Test
    public void notReady_storesNothing() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        FreezeResult r = freezer("s2", store, new ScriptedClock(74_999L)).freeze(apiS2(), NO_PENDING, NO_UPLOADS);
        assertEquals(FreezeResult.Status.NOT_READY, r.getStatus());
        assertNull(store.load("s2"));
        assertNull(freezer("s2", store, NULL_CLOCK).loadExisting());
    }

    @Test
    public void clockUnavailable_storesNothing() {
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        FreezeResult r = freezer("s2", store, NULL_CLOCK).freeze(apiS2(), NO_PENDING, NO_UPLOADS);
        assertEquals(FreezeResult.Status.CLOCK_UNAVAILABLE, r.getStatus());
        assertNull(store.load("s2"));
    }

    @Test
    public void sealedOnlyRecord_isPersistIncomplete_andNeverSubmitted() {
        // 2단계 저장 중 실패(앱 종료와 같은 효과)를 흉내 낸다.
        final InMemoryCompletionEvidenceStore inner = new InMemoryCompletionEvidenceStore();
        CompletionEvidenceStore failingFrozen = new CompletionEvidenceStore() {
            @Override public void saveSealed(String id, String json) { inner.saveSealed(id, json); }
            @Override public void saveFrozen(String id, String json, long at) { throw new IllegalStateException("디스크 오류"); }
            @Override public void markLate(String id, long at) { inner.markLate(id, at); }
            @Override public StoredCompletion load(String id) { return inner.load(id); }
        };
        try {
            freezer("s2", failingFrozen, new ScriptedClock(75_000L, 76_000L)).freeze(apiS2(), NO_PENDING, NO_UPLOADS);
            fail("저장 실패는 예외로 드러나야 한다");
        } catch (IllegalStateException expected) {
            // ok
        }
        assertEquals(StoredCompletion.State.SEALED, inner.load("s2").getState());

        FreezeResult r = freezer("s2", inner, new ScriptedClock()).freeze(apiS2(), NO_PENDING, NO_UPLOADS);
        assertEquals(FreezeResult.Status.PERSIST_INCOMPLETE, r.getStatus());
        assertNull(r.getSubmissionJson());
        assertEquals(FreezeResult.Status.PERSIST_INCOMPLETE, freezer("s2", inner, NULL_CLOCK).loadExisting().getStatus());
    }

    @Test
    public void unsupportedCoreRuleVersion_createsNoEvidence() {
        SessionContext other = new SessionContext("s9", "sensor 01", "cfg-2", "rule-2", "ghost-core-v1");
        try {
            new CompletionFreezer(other, Timelines.RULES, new InMemoryCompletionEvidenceStore(), NULL_CLOCK);
            fail("지원하지 않는 coreRuleVersion이면 새 근거를 만들지 않는다(API v1.3 §4)");
        } catch (IllegalStateException expected) {
            // ok
        }
    }

    // ---------------------------------------------------------------- 관측 eventId와 manifest

    @Test
    public void pendingObservationIds_comeFirst_andManifestEqualsObservedIds() {
        MiningSession s = new MiningSession(Timelines.activeAfterPendingObservation(), MiningRules.defaults(1));
        for (long at = 0; at <= 100_000; at += 20_000) strictFix(s.getTimeline(), at);
        s.onAdvertisement("act-1", Ads.lengthError(), ns(100_000), BOOT);

        FreezeResult r = freezer("p1", new InMemoryCompletionEvidenceStore(), new ScriptedClock(100_000L, 100_010L))
                .freeze(s, Arrays.asList("pend-1", "pend-2"), NO_UPLOADS);
        Map<String, Object> body = json(r.getSubmissionJson());
        assertEquals(Arrays.<Object>asList("pend-1", "pend-2", "act-1"), list(body, "observedEventIds"));
        assertEquals(list(body, "observedEventIds"), list(obj(body.get("observationManifest")), "eventIds"));
        assertEquals(Boolean.TRUE, body.get("preActiveTargetObserved"));
        assertEquals(Boolean.TRUE, body.get("targetObserved"));
        assertEquals(num(0), body.get("qualifiedNegativeScanMs"));
    }

    @Test
    public void pendingObservedWithoutEventIds_isRejected() {
        MiningSession s = new MiningSession(Timelines.activeAfterPendingObservation(), MiningRules.defaults(1));
        for (long at = 0; at <= 100_000; at += 20_000) strictFix(s.getTimeline(), at);
        s.onAdvertisement("act-1", Ads.lengthError(), ns(100_000), BOOT);
        InMemoryCompletionEvidenceStore store = new InMemoryCompletionEvidenceStore();
        try {
            freezer("p2", store, new ScriptedClock(100_000L)).freeze(s, NO_PENDING, NO_UPLOADS);
            fail("GPS_PENDING 관측 eventId가 빠지면 manifest가 불완전하다");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        assertNull(store.load("p2")); // 검사는 봉인 전에 한다
    }

    @Test
    public void pendingIdsWithoutPreActiveObservation_andDuplicateIds_areRejected() {
        try {
            freezer("x", new InMemoryCompletionEvidenceStore(), new ScriptedClock(75_000L))
                    .freeze(apiS2(), Collections.singletonList("pend-1"), NO_UPLOADS);
            fail("타임라인이 모르는 GPS_PENDING 관측");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        MiningSession s = new MiningSession(Timelines.activeAfterPendingObservation(), MiningRules.defaults(1));
        for (long at = 0; at <= 100_000; at += 20_000) strictFix(s.getTimeline(), at);
        s.onAdvertisement("dup", Ads.lengthError(), ns(100_000), BOOT);
        try {
            freezer("y", new InMemoryCompletionEvidenceStore(), new ScriptedClock(100_000L))
                    .freeze(s, Collections.singletonList("dup"), NO_UPLOADS);
            fail("GPS_PENDING과 ACTIVE에서 같은 eventId");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    // ---------------------------------------------------------------- 조건 성립 시각에서 자르기

    @Test
    public void fixesAndDeviceEventsAfterConditionAreExcluded_poorFixBeforeIsKept() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.defaults(1));
        PhaseTimeline t = s.getTimeline();
        fix(t, 0, 35, 10, 1000);
        poorFix(t, 10_000);                       // 품질 정지 표본: 구간에는 없지만 gpsFixes에는 남는다
        fix(t, 12_000, 35, 10, 1000);
        fix(t, 40_000, 35, 10, 1000);
        assertTrue(s.onAdvertisement("ev-1", Ads.parsed(), ns(40_000), BOOT).isHitAccepted());
        fix(t, 60_000, 35, 10, 1000);
        // 조건: HP 0은 total 75초. total = 10 + (t − 12) = 75 → t = 77초
        t.applyDeviceState(LOCATION_OFF, ns(77_000), BOOT);      // 조건 성립과 같은 시각: 포함한다
        assertEquals(Long.valueOf(77_000), s.evaluate(77_000).getConditionMetOffsetMs());
        t.applyDeviceState(DeviceState.allOk(), ns(77_500), BOOT); // 조건 뒤 기기 상태 변화
        fix(t, 78_000, 35, 10, 1000);                             // 조건 뒤 표본

        FreezeResult r = freezer("cut", new InMemoryCompletionEvidenceStore(), new ScriptedClock(78_000L, 78_002L))
                .freeze(s, NO_PENDING, NO_UPLOADS);
        Map<String, Object> body = json(r.getSubmissionJson());
        List<Object> fixes = list(body, "gpsFixes");
        assertEquals(5, fixes.size()); // f0(0), f1(10 품질 불량), f2(12), f3(40), f4(60). f5(78)는 제외
        assertEquals("f1", obj(fixes.get(1)).get("fixId"));
        assertEquals("f4", obj(fixes.get(4)).get("fixId"));
        List<Object> devices = list(body, "deviceEvents");
        assertEquals(2, devices.size()); // 0초 초기 상태, 77초 변화. 77.5초 변화는 제외
        assertEquals(num(77_000), obj(devices.get(1)).get("offsetMs"));
        assertEquals(Boolean.FALSE, obj(devices.get(1)).get("locationServiceEnabled"));
        assertEquals(num(77_000), obj(body.get("observationManifest")).get("sealedAtOffsetMs"));
    }

    @Test
    public void sampledAtIsWrittenWhenKnown_andOmittedOtherwise() {
        MiningSession s = new MiningSession(Timelines.active(), MiningRules.defaults(1));
        PhaseTimeline t = s.getTimeline();
        long sampledAt = ANCHOR_AT_MS - 1_000 + 250; // 2026-11-22T05:59:59.250Z
        t.applyLocation(new LocationSample(35, 0, 10, ns(0) - 1_000_000_000L, sampledAt), ns(0), BOOT);
        fix(t, 15_000, 35, 10, 1000);
        fix(t, 30_000, 35, 10, 1000);
        s.onAdvertisement("ev-1", Ads.parsed(), ns(30_000), BOOT);
        fix(t, 45_000, 35, 10, 1000);
        fix(t, 60_000, 35, 10, 1000);

        Map<String, Object> body = json(freezer("t", new InMemoryCompletionEvidenceStore(),
                new ScriptedClock(75_000L, 75_001L)).freeze(s, NO_PENDING, NO_UPLOADS).getSubmissionJson());
        List<Object> fixes = list(body, "gpsFixes");
        assertEquals("2026-11-22T05:59:59.250Z", obj(fixes.get(0)).get("sampledAt"));
        assertFalse(obj(fixes.get(1)).containsKey("sampledAt")); // `?` 필드는 null 대신 키를 뺀다
    }

    // ---------------------------------------------------------------- researchUploads[]

    @Test
    public void researchUploads_sortedByMeasuredAtNumerically_thenClientUploadId() {
        long t29 = Ads.TS * 1000L;
        List<ResearchUploadState> uploads = Arrays.asList(
                upload("c", t29 + 500),  // …29.500Z
                upload("b", t29),        // …29Z
                upload("a", t29),        // …29Z, 같은 시각이면 id 순
                upload("z", t29 - 1_000));
        Map<String, Object> body = json(freezer("r", new InMemoryCompletionEvidenceStore(),
                new ScriptedClock(75_000L, 75_001L)).freeze(apiS2(), NO_PENDING, uploads).getSubmissionJson());
        List<Object> out = list(body, "researchUploads");
        String[] ids = new String[out.size()];
        for (int i = 0; i < ids.length; i++) ids[i] = (String) obj(out.get(i)).get("clientUploadId");
        assertEquals(Arrays.asList("z", "a", "b", "c"), Arrays.asList(ids));
        assertEquals("2026-11-22T06:00:29.500Z", obj(out.get(3)).get("measuredAt"));
        assertTrue(obj(out.get(0)).containsKey("recordId"));
        assertNull(obj(out.get(0)).get("recordId")); // `| null` 필드는 null을 그대로 쓴다
    }

    @Test
    public void researchUploads_duplicateClientUploadIdIsRejected() {
        try {
            freezer("r", new InMemoryCompletionEvidenceStore(), new ScriptedClock(75_000L))
                    .freeze(apiS2(), NO_PENDING, Arrays.asList(upload("a", 1L), upload("a", 2L)));
            fail("같은 clientUploadId는 한 번만 넣는다(API v1.3 §6)");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    @Test
    public void researchUploadState_recordIdRules() {
        new ResearchUploadState("u", "m", 1L, 2, ResearchUploadState.Status.SUCCEEDED, 1L, "123");
        for (ResearchUploadState.Status st : ResearchUploadState.Status.values()) {
            String recordId = st == ResearchUploadState.Status.SUCCEEDED ? null : "123";
            try {
                new ResearchUploadState("u", "m", 1L, 0, st, 1L, recordId);
                fail(st + " / recordId=" + recordId);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
        try {
            new ResearchUploadState("u", "m", 1L, -1, ResearchUploadState.Status.PENDING, 1L, null);
            fail("statusRevision 음수");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    // ---------------------------------------------------------------- 변환기 입력 검사

    @Test
    public void mapper_rejectsPersistedBeforeCondition_andForeignTimeline() {
        MiningSession s = apiS2();
        CompletionSnapshot snap = s.completionSnapshot(75_000);
        SessionContext c = ctx("s2");
        CompletionSubmissionDto ok = CompletionSubmissionMapper.toDto(c, snap, s.getTimeline(), NO_PENDING, NO_UPLOADS, 75_000L);
        assertEquals(Long.valueOf(75_000), ok.evidencePersistedOffsetMs);
        assertTrue(CompletionSubmissionMapper.toDto(c, snap, s.getTimeline(), NO_PENDING, NO_UPLOADS, null).isSealedOnly());
        try {
            CompletionSubmissionMapper.toDto(c, snap, s.getTimeline(), NO_PENDING, NO_UPLOADS, 74_999L);
            fail("저장 완료가 조건 성립보다 이를 수 없다");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        PhaseTimeline foreign = new PhaseTimeline(new PhaseClock(Phase.ACTIVE, Timelines.ANCHOR_NS, BOOT, ANCHOR_AT_MS + 1),
                Timelines.RULES, 0, 0, Timelines.LAT_AS_DISTANCE, DeviceState.allOk(), false);
        try {
            CompletionSubmissionMapper.toDto(c, snap, foreign, NO_PENDING, NO_UPLOADS, 75_000L);
            fail("다른 기준점의 타임라인");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }
}
