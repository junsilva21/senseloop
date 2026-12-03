package com.senseloop.core.session.queue;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 메모리 안의 ObservationQueueStore. JVM 테스트와 규약 확인용이다.
 * 프로세스가 끝나면 내용이 사라지므로 앱에서는 쓰지 않는다. 앱에서는 같은 규약을 지키는 영속 구현을 만든다.
 * 테스트에서는 같은 객체를 새 ObservationQueue에 넘겨 "앱 재실행"을 흉내 낸다.
 */
public final class InMemoryObservationQueueStore implements ObservationQueueStore {
    private final Map<String, QueuedObservation> records = new LinkedHashMap<String, QueuedObservation>();

    private static String key(QueuedObservation e) {
        return e.getSessionId() + "\u0000" + e.getEventId();
    }

    @Override
    public synchronized List<QueuedObservation> loadAll() {
        return new ArrayList<QueuedObservation>(records.values());
    }

    @Override
    public synchronized void insert(QueuedObservation entry) {
        String k = key(entry);
        if (records.containsKey(k)) throw new IllegalStateException("이미 있는 키: " + entry.getEventId());
        records.put(k, entry);
    }

    @Override
    public synchronized void update(QueuedObservation entry) {
        String k = key(entry);
        QueuedObservation old = records.get(k);
        if (old == null) throw new IllegalStateException("없는 키: " + entry.getEventId());
        if (!old.getEventJson().equals(entry.getEventJson()) || old.getSeq() != entry.getSeq()
                || old.getObservedAtEpochMs() != entry.getObservedAtEpochMs() || old.getPhase() != entry.getPhase()) {
            throw new IllegalStateException("사건 본문과 원시각은 바꾸지 않는다: " + entry.getEventId());
        }
        records.put(k, entry);
    }
}
