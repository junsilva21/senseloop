package com.senseloop.core.research;

import org.junit.Before;
import org.junit.Test;

import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/**
 * ResearchUploadStore 구현이 지켜야 할 규약 시험. 메모리 구현과 Android SQLite 구현이 같은 시험을 통과해야 한다.
 * 하위 클래스는 저장소를 만들고(newStore), "앱 재실행"처럼 같은 저장 위치를 새로 연다(reopen).
 */
public abstract class ResearchUploadStoreContract {

    protected abstract ResearchUploadStore newStore();

    protected abstract ResearchUploadStore reopen();

    private ResearchUploadStore store;

    @Before
    public void createStore() {
        store = newStore();
    }

    protected static ResearchUpload entry(String measurementId, long seq) {
        return new ResearchUpload("upl-" + measurementId, measurementId, seq, "s1", "sensor 07", "AA:BB:CC:DD:EE:01",
                "23.45", 612, 1_795_498_417L, -71, 1_795_498_417_000L, ResearchUpload.State.PENDING, 0, 0,
                1_795_498_418_000L, null, null);
    }

    @Test
    public void insertedEntries_surviveReopenWithAllFields() {
        ResearchUpload a = entry("sensor 07@1", 0);
        ResearchUpload b = new ResearchUpload("upl-b", "sensor 15@2", 1, null, "sensor 15", "AA:BB:CC:DD:EE:02",
                "-0.05", 400, 2, null, 2_000L, ResearchUpload.State.PENDING, 0, 0, null, null, null);
        store.insert(a);
        store.insert(b);
        List<ResearchUpload> all = reopen().loadAll();
        assertEquals(2, all.size());
        assertSame(a, find(all, "sensor 07@1"));
        assertSame(b, find(all, "sensor 15@2"));
    }

    @Test
    public void update_changesOnlyStatusFieldsAndSurvivesReopen() {
        ResearchUpload a = entry("sensor 07@1", 0);
        store.insert(a);
        ResearchUpload sending = a.withState(ResearchUpload.State.SENDING, 0, 10L, null, null);
        store.update(sending);
        ResearchUpload notSent = sending.withState(ResearchUpload.State.PENDING, 1, 11L, null, "CONNECT x");
        store.update(notSent);
        ResearchUpload done = notSent.withState(ResearchUpload.State.SUCCEEDED, 1, 12L, "123", null);
        store.update(done);

        ResearchUpload r = find(reopen().loadAll(), "sensor 07@1");
        assertSame(done, r);
        assertEquals(3, r.getStatusRevision());
    }

    @Test
    public void insert_rejectsSameMeasurementId() {
        store.insert(entry("sensor 07@1", 0));
        try {
            store.insert(entry("sensor 07@1", 5));
            fail("같은 measurementId는 두 번 넣을 수 없다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertEquals(0, find(reopen().loadAll(), "sensor 07@1").getSeq());
    }

    @Test
    public void update_rejectsMissingKey() {
        try {
            store.update(entry("sensor 07@9", 0));
            fail("없는 키는 update할 수 없다");
        } catch (IllegalStateException expected) {
            // 규약 2
        }
        assertTrue(reopen().loadAll().isEmpty());
    }

    @Test
    public void update_rejectsChangedRequestValues() {
        ResearchUpload a = entry("sensor 07@1", 0);
        store.insert(a);
        ResearchUpload changedTemp = new ResearchUpload(a.getClientUploadId(), a.getMeasurementId(), 0, "s1",
                "sensor 07", a.getMac(), "99.99", 612, a.getTimeUnix(), -71, a.getMeasuredAtEpochMs(),
                ResearchUpload.State.FAILED, 0, 1, 1L, null, "x");
        ResearchUpload changedClientId = new ResearchUpload("other", a.getMeasurementId(), 0, "s1", "sensor 07",
                a.getMac(), "23.45", 612, a.getTimeUnix(), -71, a.getMeasuredAtEpochMs(), ResearchUpload.State.FAILED,
                0, 1, 1L, null, "x");
        ResearchUpload changedRssi = new ResearchUpload(a.getClientUploadId(), a.getMeasurementId(), 0, "s1",
                "sensor 07", a.getMac(), "23.45", 612, a.getTimeUnix(), null, a.getMeasuredAtEpochMs(),
                ResearchUpload.State.FAILED, 0, 1, 1L, null, "x");
        for (ResearchUpload x : new ResearchUpload[] {changedTemp, changedClientId, changedRssi}) {
            try {
                store.update(x);
                fail("요청 값과 식별 값은 바꾸지 않는다");
            } catch (IllegalStateException expected) {
                // 규약 3
            }
        }
        assertSame(a, find(reopen().loadAll(), "sensor 07@1"));
    }

    static ResearchUpload find(List<ResearchUpload> all, String id) {
        for (ResearchUpload e : all) if (e.getMeasurementId().equals(id)) return e;
        throw new AssertionError("없음: " + id);
    }

    static void assertSame(ResearchUpload x, ResearchUpload y) {
        assertEquals(x.getClientUploadId(), y.getClientUploadId());
        assertEquals(x.getMeasurementId(), y.getMeasurementId());
        assertEquals(x.getSeq(), y.getSeq());
        assertEquals(x.getSessionId(), y.getSessionId());
        assertEquals(x.getSensor(), y.getSensor());
        assertEquals(x.getMac(), y.getMac());
        assertEquals(x.getTemp(), y.getTemp());
        assertEquals(x.getCo2(), y.getCo2());
        assertEquals(x.getTimeUnix(), y.getTimeUnix());
        assertEquals(x.getRssi(), y.getRssi());
        assertEquals(x.getMeasuredAtEpochMs(), y.getMeasuredAtEpochMs());
        assertEquals(x.getState(), y.getState());
        assertEquals(x.getFailedAttempts(), y.getFailedAttempts());
        assertEquals(x.getStatusRevision(), y.getStatusRevision());
        assertEquals(x.getStatusAtEpochMs(), y.getStatusAtEpochMs());
        assertEquals(x.getRecordId(), y.getRecordId());
        assertEquals(x.getErrorDetail(), y.getErrorDetail());
    }
}
