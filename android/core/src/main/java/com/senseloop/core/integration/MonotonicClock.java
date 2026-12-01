package com.senseloop.core.integration;

/** 같은 부팅의 단조 시계. Android: SystemClock.elapsedRealtimeNanos()와 부팅 식별 문자열. */
public interface MonotonicClock {
    long elapsedRealtimeNanos();

    String bootId();
}
