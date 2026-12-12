package com.senseloop.core.research;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 메모리 안의 ResearchUploadStore. JVM 테스트와 규약 확인용이다. 앱에서는 SQLite 구현을 쓴다. */
public final class InMemoryResearchUploadStore implements ResearchUploadStore {
    private final Map<String, ResearchUpload> records = new LinkedHashMap<String, ResearchUpload>();

    @Override
    public synchronized List<ResearchUpload> loadAll() {
        return new ArrayList<ResearchUpload>(records.values());
    }

    @Override
    public synchronized void insert(ResearchUpload e) {
        if (records.containsKey(e.getMeasurementId())) {
            throw new IllegalStateException("이미 있는 키: " + e.getMeasurementId());
        }
        records.put(e.getMeasurementId(), e);
    }

    @Override
    public synchronized void update(ResearchUpload e) {
        ResearchUpload old = records.get(e.getMeasurementId());
        if (old == null) throw new IllegalStateException("없는 키: " + e.getMeasurementId());
        if (!sameIdentity(old, e)) {
            throw new IllegalStateException("요청 값과 식별 값은 바꾸지 않는다: " + e.getMeasurementId());
        }
        records.put(e.getMeasurementId(), e);
    }

    static boolean sameIdentity(ResearchUpload a, ResearchUpload b) {
        return a.getClientUploadId().equals(b.getClientUploadId()) && a.getSeq() == b.getSeq()
                && eq(a.getSessionId(), b.getSessionId()) && a.getSensor().equals(b.getSensor())
                && a.getMac().equals(b.getMac()) && a.getTemp().equals(b.getTemp()) && a.getCo2() == b.getCo2()
                && a.getTimeUnix() == b.getTimeUnix() && eq(a.getRssi(), b.getRssi())
                && a.getMeasuredAtEpochMs() == b.getMeasuredAtEpochMs();
    }

    private static boolean eq(Object a, Object b) {
        return a == null ? b == null : a.equals(b);
    }
}
