package com.senseloop.core.session.queue;

/** 메모리 구현으로 규약 시험을 돌린다. 재실행은 같은 객체를 다시 쓰는 것으로 흉내 낸다. */
public class InMemoryObservationQueueStoreTest extends ObservationQueueStoreContract {
    private InMemoryObservationQueueStore store;

    @Override
    protected ObservationQueueStore newStore() {
        store = new InMemoryObservationQueueStore();
        return store;
    }

    @Override
    protected ObservationQueueStore reopen() {
        return store;
    }
}
