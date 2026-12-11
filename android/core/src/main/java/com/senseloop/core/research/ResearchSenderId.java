package com.senseloop.core.research;

import com.senseloop.core.integration.KeyValueStore;

import java.util.UUID;

/**
 * API2 sender 값. 앱 설치마다 처음 한 번 UUID를 만들어 저장하고 이후 같은 값을 쓴다 (통합 FR-F17, NFR-02).
 * 실서버 시험 전에 이 값을 조장을 통해 조교에게 알린다. 앱을 지우면 새 값이 생기므로 다시 알려야 한다.
 */
public final class ResearchSenderId {
    static final String KEY = "research.senderUuid";

    private ResearchSenderId() {}

    public static String get(KeyValueStore store) {
        String id = store.get(KEY);
        if (id == null || id.isEmpty()) {
            id = UUID.randomUUID().toString();
            store.put(KEY, id);
        }
        return id;
    }
}
