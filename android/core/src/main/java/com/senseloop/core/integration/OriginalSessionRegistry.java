package com.senseloop.core.integration;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * 최종 결과를 아직 로컬에 반영하지 않은 원 sessionId 목록.
 *
 * 무엇인지: 시작 승인을 받은 세션 ID를 결과 확인 전까지 단말에 남겨 두는 목록이다.
 * 왜 필요한지: GET /me/game의 activeSessionId=null은 "점유 없음"일 뿐 "결과 없음"이 아니다.
 *   예를 들어 완료 응답이 유실된 세션은 서버에서 이미 COMPLETED라 점유가 풀려 있다. 로컬 ID가 없으면 그 결과를 찾을 수 없다
 *   (Backend API v1.3 §4 "원세션 복구", BT-02).
 * 어떻게 동작하는지: 시작 응답을 받자마자 add()한다. COMPLETED·FAILED·CANCELLED·EXPIRED를 화면에 반영한 뒤에만 remove()한다.
 *   재실행 때는 sessionsToQuery()로 로컬 ID와 activeSessionId를 중복 없이 모아 각각 원세션 조회한다.
 */
public final class OriginalSessionRegistry {
    static final String KEY = "core.sessions.unconfirmed";

    private final KeyValueStore store;

    public OriginalSessionRegistry(KeyValueStore store) {
        if (store == null) throw new IllegalArgumentException("store");
        this.store = store;
    }

    public synchronized void add(String sessionId) {
        requireId(sessionId);
        Set<String> ids = load();
        if (ids.add(sessionId)) save(ids);
    }

    public synchronized void remove(String sessionId) {
        requireId(sessionId);
        Set<String> ids = load();
        if (ids.remove(sessionId)) save(ids);
    }

    /** 저장된 순서(오래된 것부터). */
    public synchronized List<String> list() {
        return Collections.unmodifiableList(new ArrayList<String>(load()));
    }

    /**
     * 재실행 때 원세션 조회할 ID. 로컬 ID를 먼저, 그다음 서버 activeSessionId를 넣고 중복은 한 번만 넣는다.
     * activeSessionId가 null이어도 로컬 ID 조회를 생략하지 않는다(§4).
     */
    public synchronized List<String> sessionsToQuery(String activeSessionId) {
        Set<String> ids = load();
        if (activeSessionId != null && !activeSessionId.isEmpty()) ids.add(activeSessionId);
        return Collections.unmodifiableList(new ArrayList<String>(ids));
    }

    private Set<String> load() {
        Set<String> ids = new LinkedHashSet<String>();
        String raw = store.get(KEY);
        if (raw == null || raw.isEmpty()) return ids;
        for (String id : raw.split("\n")) {
            if (!id.isEmpty()) ids.add(id);
        }
        return ids;
    }

    private void save(Set<String> ids) {
        if (ids.isEmpty()) {
            store.remove(KEY);
            return;
        }
        StringBuilder sb = new StringBuilder();
        for (String id : ids) {
            if (sb.length() > 0) sb.append('\n');
            sb.append(id);
        }
        store.put(KEY, sb.toString());
    }

    private static void requireId(String sessionId) {
        if (sessionId == null || sessionId.isEmpty() || sessionId.indexOf('\n') >= 0) {
            throw new IllegalArgumentException("sessionId");
        }
    }
}
