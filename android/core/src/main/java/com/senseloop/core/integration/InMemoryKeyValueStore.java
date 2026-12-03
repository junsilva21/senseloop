package com.senseloop.core.integration;

import java.util.HashMap;
import java.util.Map;

/** 테스트용 메모리 저장소. 앱이 꺼지면 내용이 사라지므로 앱에서는 쓰지 않는다. */
public final class InMemoryKeyValueStore implements KeyValueStore {
    private final Map<String, String> values = new HashMap<String, String>();

    @Override public synchronized String get(String key) { return values.get(key); }

    @Override public synchronized void put(String key, String value) {
        if (value == null) throw new IllegalArgumentException("value");
        values.put(key, value);
    }

    @Override public synchronized void remove(String key) { values.remove(key); }
}
