package com.senseloop.core.integration;

/**
 * Core 연동 상태(대기 중인 시작 요청, 미확인 원세션 목록)를 단말에 남기는 작은 저장 규약.
 *
 * 구현 규칙: put·remove는 돌아오기 전에 영속 저장을 끝내야 한다.
 *   예를 들어 Android SharedPreferences라면 apply()가 아니라 commit()을 쓰고, false가 오면 예외를 던진다.
 *   이유: 시작 요청을 보내기 전에 requestId가 남아 있어야 응답 유실 뒤 같은 키로 복구할 수 있다(Backend API v1.3 §4).
 */
public interface KeyValueStore {
    /** 없으면 null */
    String get(String key);

    void put(String key, String value);

    void remove(String key);
}
