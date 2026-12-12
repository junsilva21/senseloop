package com.senseloop.core.research;

import com.senseloop.core.ble.Measurement;
import com.senseloop.core.ble.MeasurementValidator;
import com.senseloop.core.ble.PacketParser;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.session.ResearchUploadState;

import org.junit.Before;
import org.junit.Test;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.fail;

/** Research 큐: 대상 판정·중복·직렬·간격·결과 처리·재실행·7일 (F3 FR-75~83, 조교 회신 2026-11-23). */
public class ResearchUploadQueueTest {

    static final long TS = 1_795_498_417L;
    static final SensorTarget S07 = new SensorTarget("sensor 07", "opensrc1", PacketType.OPENSRC);
    static final SensorTarget S01 = new SensorTarget("sensor 01", "sensor 01", PacketType.GENERAL);
    /** opensrc3: 온도 0이 알려진 오류인 센서 */
    static final SensorTarget S31 = new SensorTarget("sensor 31", "opensrc3", PacketType.OPENSRC);
    static final String MAC = "AA:BB:CC:DD:EE:01";

    static final class FakeClock implements ResearchUploadQueue.Clock {
        long elapsed;
        Long epoch = TS * 1000L + 5_000L;

        @Override public long nowElapsedMs() { return elapsed; }
        @Override public Long nowTrustedEpochMs() { return epoch; }

        void advance(long ms) {
            elapsed += ms;
            if (epoch != null) epoch += ms;
        }
    }

    FakeClock clock;
    InMemoryResearchUploadStore store;
    ResearchUploadQueue q;

    @Before
    public void setUp() {
        clock = new FakeClock();
        store = new InMemoryResearchUploadStore();
        q = new ResearchUploadQueue(store, clock);
    }

    static Measurement general(SensorTarget t, int co2, int tempX100, long ts, Long refMs) {
        byte[] b = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) co2).putShort((short) tempX100).putInt((int) ts).array();
        return MeasurementValidator.validate(PacketParser.parse(PacketType.GENERAL, b), t, refMs);
    }

    static Measurement opensrc(SensorTarget t, int tempX100, int eco2, long ts, Long refMs) {
        byte[] b = ByteBuffer.allocate(13).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) tempX100).putShort((short) 4500).put((byte) 1)
                .putShort((short) 30).putShort((short) eco2).putInt((int) ts).array();
        return MeasurementValidator.validate(PacketParser.parse(PacketType.OPENSRC, b), t, refMs);
    }

    static Measurement ok(long ts) {
        return opensrc(S07, 2345, 612, ts, ts * 1000L);
    }

    // ---------------------------------------------------------------- 넣기

    @Test
    public void validMeasurement_isQueuedWithRequestValues() {
        assertEquals(ResearchUploadQueue.Offer.QUEUED, q.offer(ok(TS), MAC, -71, "s1"));
        ResearchUpload e = q.get("sensor 07@" + TS);
        assertEquals("sensor 07", e.getSensor());
        assertEquals("23.45", e.getTemp());
        assertEquals(612, e.getCo2());
        assertEquals(TS, e.getTimeUnix());
        assertEquals(Integer.valueOf(-71), e.getRssi());
        assertEquals(TS * 1000L, e.getMeasuredAtEpochMs());
        assertEquals("s1", e.getSessionId());
        assertEquals(ResearchUpload.State.PENDING, e.getState());
        assertEquals(1, store.loadAll().size());
    }

    @Test
    public void negativeTemperature_isFormattedWithTwoDecimals() {
        q.offer(general(S01, 450, -5, TS, TS * 1000L), MAC, null, null);
        assertEquals("-0.05", q.get("sensor 01@" + TS).getTemp());
        assertNull(q.get("sensor 01@" + TS).getRssi());
    }

    @Test
    public void knownZeroTemperature_isNotQueued() {
        assertEquals(ResearchUploadQueue.Offer.NOT_ELIGIBLE, q.offer(opensrc(S31, 0, 612, TS, TS * 1000L), MAC, -70, "s1"));
        assertEquals(0, store.loadAll().size());
    }

    @Test
    public void unverifiedTime_orMissingMac_isNotQueued() {
        assertEquals("서버 시각 기준점이 없으면 보류", ResearchUploadQueue.Offer.NOT_ELIGIBLE,
                q.offer(opensrc(S07, 2345, 612, TS, null), MAC, -70, "s1"));
        assertEquals(ResearchUploadQueue.Offer.NOT_ELIGIBLE, q.offer(ok(TS), null, -70, "s1"));
        assertEquals(ResearchUploadQueue.Offer.NOT_ELIGIBLE, q.offer(ok(TS), "", -70, "s1"));
        assertEquals(0, store.loadAll().size());
    }

    @Test
    public void repeatedAdvertisement_isDuplicate_andChangedValues_areConflict() {
        q.offer(ok(TS), MAC, -71, "s1");
        assertEquals(ResearchUploadQueue.Offer.DUPLICATE, q.offer(ok(TS), MAC, -60, "s2"));
        assertEquals(ResearchUploadQueue.Offer.CONFLICT, q.offer(opensrc(S07, 2400, 612, TS, TS * 1000L), MAC, -71, "s1"));
        assertEquals(1, store.loadAll().size());
        assertEquals("23.45", q.get("sensor 07@" + TS).getTemp());
    }

    @Test
    public void duplicateKey_survivesRestart() {
        q.offer(ok(TS), MAC, -71, "s1");
        ResearchUploadQueue restarted = new ResearchUploadQueue(store, clock);
        assertEquals(ResearchUploadQueue.Offer.DUPLICATE, restarted.offer(ok(TS), MAC, -71, "s1"));
    }

    // ---------------------------------------------------------------- 직렬·간격·순서

    @Test
    public void sends_oneAtATime_untilResultArrives() {
        q.offer(ok(TS), MAC, -71, "s1");
        q.offer(opensrc(new SensorTarget("sensor 15", "opensrc2", PacketType.OPENSRC), 2100, 500, TS, TS * 1000L),
                MAC, -71, "s1");
        ResearchUpload first = q.next();
        assertNotNull(first);
        assertEquals(ResearchUpload.State.SENDING, first.getState());
        assertEquals("보내기 전에 SENDING을 저장한다", ResearchUpload.State.SENDING,
                ResearchUploadStoreContract.find(store.loadAll(), first.getMeasurementId()).getState());
        clock.advance(60_000);
        assertNull("결과 전에는 다음을 꺼내지 않는다", q.next());
        q.onResult(first, ResearchResult.stored("1"));
        assertNotNull(q.next());
    }

    @Test
    public void appWideOneSecond_andSameSensorTenSeconds() {
        SensorTarget s15 = new SensorTarget("sensor 15", "opensrc2", PacketType.OPENSRC);
        q.offer(ok(TS), MAC, -71, null);
        q.offer(ok(TS + 1), MAC, -71, null);
        q.offer(opensrc(s15, 2100, 500, TS + 2, (TS + 2) * 1000L), MAC, -71, null);

        ResearchUpload a = q.next();
        assertEquals("sensor 07@" + TS, a.getMeasurementId());
        q.onResult(a, ResearchResult.stored("1"));

        clock.advance(999);
        assertNull("앱 전체 1초 전", q.next());
        assertEquals(Long.valueOf(1_000L), q.nextWakeElapsedMs());
        clock.advance(1);
        ResearchUpload b = q.next();
        assertEquals("같은 센서는 10초를 기다리고, 다른 센서를 먼저 보낸다", "sensor 15@" + (TS + 2), b.getMeasurementId());
        q.onResult(b, ResearchResult.stored("2"));

        clock.advance(8_999); // sensor 07 마지막 전송 뒤 9,999ms
        assertNull(q.next());
        assertEquals(Long.valueOf(10_000L), q.nextWakeElapsedMs());
        clock.advance(1);
        assertEquals("sensor 07@" + (TS + 1), q.next().getMeasurementId());
    }

    @Test
    public void oldestMeasurement_isSentFirst() {
        q.offer(ok(TS + 100), MAC, -71, null);
        q.offer(ok(TS), MAC, -71, null);
        assertEquals("sensor 07@" + TS, q.next().getMeasurementId());
    }

    // ---------------------------------------------------------------- 결과

    @Test
    public void stored_succeeds_withRecordId() {
        q.offer(ok(TS), MAC, -71, "s1");
        ResearchUpload a = q.next();
        q.onResult(a, ResearchResult.stored("123"));
        ResearchUpload r = q.get(a.getMeasurementId());
        assertEquals(ResearchUpload.State.SUCCEEDED, r.getState());
        assertEquals("123", r.getRecordId());
        assertEquals(2, r.getStatusRevision());
        clock.advance(600_000);
        assertNull(q.next());
    }

    @Test
    public void rejected_andUnknown_areNeverResent() {
        q.offer(ok(TS), MAC, -71, null);
        q.offer(ok(TS + 1), MAC, -71, null);
        ResearchUpload a = q.next();
        q.onResult(a, ResearchResult.rejected("HTTP 400 error=Invalid data types"));
        clock.advance(10_000);
        ResearchUpload b = q.next();
        q.onResult(b, ResearchResult.unknown("RESPONSE SocketTimeoutException"));
        assertEquals(ResearchUpload.State.FAILED, q.get(a.getMeasurementId()).getState());
        assertEquals("HTTP 400 error=Invalid data types", q.get(a.getMeasurementId()).getErrorDetail());
        assertEquals(ResearchUpload.State.UNKNOWN, q.get(b.getMeasurementId()).getState());
        clock.advance(24L * 60 * 60 * 1000);
        assertNull(q.next());
        assertNull(q.nextWakeElapsedMs());
    }

    @Test
    public void notSent_retriesAfter5s30s2m5mThen5m() {
        q.offer(ok(TS), MAC, -71, null);
        long[] waits = {5_000L, 30_000L, 120_000L, 300_000L, 300_000L};
        ResearchUpload a = q.next();
        for (long wait : waits) {
            q.onResult(a, ResearchResult.notSent("CONNECT ConnectException"));
            assertEquals(ResearchUpload.State.PENDING, q.get(a.getMeasurementId()).getState());
            clock.advance(wait - 1);
            assertNull(wait + "ms 전에는 다시 보내지 않는다", q.next());
            clock.advance(1);
            a = q.next();
            assertNotNull(wait + "ms에 다시 보낸다", a);
        }
        assertEquals(5, a.getFailedAttempts());
    }

    @Test(expected = IllegalStateException.class)
    public void resultForEntryNotInFlight_isRejected() {
        q.offer(ok(TS), MAC, -71, null);
        q.onResult(q.get("sensor 07@" + TS), ResearchResult.stored("1"));
    }

    // ---------------------------------------------------------------- 재실행

    @Test
    public void restartWhileSending_becomesUnknown_andIsNotResent() {
        q.offer(ok(TS), MAC, -71, "s1");
        ResearchUpload a = q.next();
        // 결과를 받기 전에 앱이 끝났다
        ResearchUploadQueue restarted = new ResearchUploadQueue(store, clock);
        ResearchUpload r = restarted.get(a.getMeasurementId());
        assertEquals(ResearchUpload.State.UNKNOWN, r.getState());
        assertEquals(ResearchUploadQueue.DETAIL_RESTARTED, r.getErrorDetail());
        assertEquals(ResearchUpload.State.UNKNOWN,
                ResearchUploadStoreContract.find(store.loadAll(), a.getMeasurementId()).getState());
        clock.advance(600_000);
        assertNull(restarted.next());
    }

    @Test
    public void restart_resendsPending_afterSensorInterval_withSameClientUploadId() {
        q.offer(ok(TS), MAC, -71, "s1");
        String clientId = q.get("sensor 07@" + TS).getClientUploadId();
        ResearchUploadQueue restarted = new ResearchUploadQueue(store, clock);
        clock.advance(9_999);
        assertNull("재실행 직후에는 같은 센서 10초를 기다린다", restarted.next());
        clock.advance(1);
        ResearchUpload a = restarted.next();
        assertEquals(clientId, a.getClientUploadId());
        restarted.onResult(a, ResearchResult.stored("9"));
        assertEquals(ResearchUpload.State.SUCCEEDED, restarted.get(a.getMeasurementId()).getState());
    }

    // ---------------------------------------------------------------- 7일

    @Test
    public void sevenDays_boundaryStillSends_afterThatExpires() {
        q.offer(ok(TS), MAC, -71, null);
        q.offer(ok(TS - 1), MAC, -71, null);
        clock.epoch = TS * 1000L + ResearchUploadQueue.RETENTION_MS; // TS 측정은 정확히 7일, TS-1은 7일+1초
        ResearchUpload a = q.next();
        assertEquals("sensor 07@" + TS, a.getMeasurementId());
        assertEquals(ResearchUpload.State.EXPIRED, q.get("sensor 07@" + (TS - 1)).getState());
        assertEquals(ResearchUploadQueue.DETAIL_EXPIRED, q.get("sensor 07@" + (TS - 1)).getErrorDetail());
    }

    @Test
    public void withoutTrustedTime_holdsSending_thenExpiresOldAfterRecovery() {
        long day = 24L * 60 * 60 * 1000;
        q.offer(ok(TS), MAC, -71, null);                        // 복구 시점에 7일을 넘는다
        q.offer(ok(TS + 29L * 24 * 60 * 60), MAC, -71, null);   // 복구 시점에 하루 전 측정
        String old = "sensor 07@" + TS;
        String fresh = "sensor 07@" + (TS + 29L * 24 * 60 * 60);

        // 재실행 직후: 서버 시각이 없으므로 30일이 지나도 보내지도 만료하지도 않는다
        clock.epoch = null;
        clock.advance(30L * day);
        ResearchUploadQueue restarted = new ResearchUploadQueue(store, clock);
        clock.advance(60_000);
        assertNull("신뢰 시각 전에는 보내지 않는다", restarted.next());
        assertEquals(ResearchUpload.State.PENDING, restarted.get(old).getState());
        assertEquals(ResearchUpload.State.PENDING, restarted.get(fresh).getState());
        assertEquals(0, restarted.get(old).getFailedAttempts());

        // 서버 시각 복구: 7일 넘은 항목은 보내지 않고 EXPIRED, 나머지만 보낸다
        clock.epoch = TS * 1000L + 30L * day;
        ResearchUpload sent = restarted.next();
        assertEquals(ResearchUpload.State.EXPIRED, restarted.get(old).getState());
        for (ResearchUpload e : store.loadAll()) {
            if (e.getMeasurementId().equals(old)) assertEquals("저장소에도 반영", ResearchUpload.State.EXPIRED, e.getState());
        }
        assertNotNull(sent);
        assertEquals(fresh, sent.getMeasurementId());
    }

    // ---------------------------------------------------------------- 완료 근거 스냅샷

    @Test
    public void statesForSession_mapQueueStatesToApiStates() {
        SensorTarget s15 = new SensorTarget("sensor 15", "opensrc2", PacketType.OPENSRC);
        q.offer(ok(TS), MAC, -71, "s1");                                       // 보내지 않음
        q.offer(opensrc(s15, 2100, 500, TS, TS * 1000L), MAC, -71, "s1");     // 성공
        q.offer(ok(TS + 5), MAC, -71, "s2");                                   // 다른 세션
        ResearchUpload sent = null;
        for (int i = 0; i < 3 && sent == null; i++) {
            ResearchUpload n = q.next();
            if (n != null && n.getSensor().equals("sensor 15")) sent = n;
            else if (n != null) q.onResult(n, ResearchResult.notSent("CONNECT x"));
            clock.advance(1_000);
        }
        assertNotNull(sent);
        q.onResult(sent, ResearchResult.stored("77"));

        List<ResearchUploadState> states = q.statesForSession("s1");
        assertEquals(2, states.size());
        List<String> summary = new ArrayList<String>();
        for (ResearchUploadState s : states) summary.add(s.getMeasurementId() + "=" + s.getStatus());
        assertEquals(true, summary.contains("sensor 15@" + TS + "=SUCCEEDED"));
        assertEquals("실패 한 번 뒤라 PENDING", true, summary.contains("sensor 07@" + TS + "=PENDING"));
        assertEquals(0, q.statesForSession(null).size());
    }

    @Test
    public void toState_mapsEveryQueueState() {
        ResearchUpload p = ResearchUploadStoreContract.entry("sensor 07@1", 0);
        assertEquals(ResearchUploadState.Status.NOT_ATTEMPTED, ResearchUploadQueue.toState(p).getStatus());
        assertEquals(ResearchUploadState.Status.PENDING, ResearchUploadQueue.toState(
                p.withState(ResearchUpload.State.SENDING, 0, null, null, null)).getStatus());
        ResearchUploadState expired = ResearchUploadQueue.toState(
                p.withState(ResearchUpload.State.EXPIRED, 0, null, null, "x"));
        assertEquals(ResearchUploadState.Status.FAILED, expired.getStatus());
        assertEquals(2L, expired.getStatusRevision());
        assertEquals(ResearchUploadState.Status.UNKNOWN, ResearchUploadQueue.toState(
                p.withState(ResearchUpload.State.UNKNOWN, 0, null, null, "x")).getStatus());
        ResearchUploadState noTime = ResearchUploadQueue.toState(
                p.withState(ResearchUpload.State.FAILED, 0, null, null, "x"));
        assertEquals("상태 시각이 없으면 원측정 시각", p.getMeasuredAtEpochMs(), noTime.getReportedAtEpochMs());
        try {
            p.withState(ResearchUpload.State.SUCCEEDED, 0, null, null, null);
            fail("SUCCEEDED에는 recordId가 필요하다");
        } catch (IllegalArgumentException expected) {
            // ResearchUpload 규칙
        }
    }
}
