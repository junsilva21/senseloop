package com.senseloop.core.research;

/** 메모리 구현으로 규약 시험을 돌린다. */
public class InMemoryResearchUploadStoreTest extends ResearchUploadStoreContract {
    private InMemoryResearchUploadStore store;

    @Override
    protected ResearchUploadStore newStore() {
        store = new InMemoryResearchUploadStore();
        return store;
    }

    @Override
    protected ResearchUploadStore reopen() {
        return store;
    }
}
