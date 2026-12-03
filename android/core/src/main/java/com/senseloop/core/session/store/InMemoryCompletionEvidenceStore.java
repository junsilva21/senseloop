package com.senseloop.core.session.store;

import java.util.HashMap;
import java.util.Map;

/**
 * 메모리 안의 CompletionEvidenceStore. JVM 테스트와 규약 확인용이다.
 * 프로세스가 끝나면 내용이 사라지므로 앱에서는 쓰지 않는다. 앱에서는 같은 규약을 지키는 영속 구현을 만든다.
 */
public final class InMemoryCompletionEvidenceStore implements CompletionEvidenceStore {
    private final Map<String, StoredCompletion> records = new HashMap<String, StoredCompletion>();

    @Override
    public synchronized void saveSealed(String sessionId, String sealedJson) {
        if (records.containsKey(sessionId)) throw new IllegalStateException("이미 기록이 있다: " + sessionId);
        records.put(sessionId, new StoredCompletion(sessionId, StoredCompletion.State.SEALED, sealedJson, null, null));
    }

    @Override
    public synchronized void saveFrozen(String sessionId, String submissionJson, long evidencePersistedOffsetMs) {
        StoredCompletion r = requireSealed(sessionId);
        records.put(sessionId, new StoredCompletion(sessionId, StoredCompletion.State.FROZEN, r.getSealedJson(),
                submissionJson, evidencePersistedOffsetMs));
    }

    @Override
    public synchronized void markLate(String sessionId, long evidencePersistedOffsetMs) {
        StoredCompletion r = requireSealed(sessionId);
        records.put(sessionId, new StoredCompletion(sessionId, StoredCompletion.State.LATE, r.getSealedJson(),
                null, evidencePersistedOffsetMs));
    }

    @Override
    public synchronized StoredCompletion load(String sessionId) {
        return records.get(sessionId);
    }

    private StoredCompletion requireSealed(String sessionId) {
        StoredCompletion r = records.get(sessionId);
        if (r == null || r.getState() != StoredCompletion.State.SEALED) {
            throw new IllegalStateException("SEALED 기록이 없다: " + sessionId);
        }
        return r;
    }
}
