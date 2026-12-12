package com.senseloop.core.session.store;

/** 메모리 구현으로 규약 시험을 돌린다. 재실행은 같은 객체를 다시 쓰는 것으로 흉내 낸다. */
public class InMemoryCompletionEvidenceStoreTest extends CompletionEvidenceStoreContract {
    private InMemoryCompletionEvidenceStore store;

    @Override
    protected CompletionEvidenceStore newStore() {
        store = new InMemoryCompletionEvidenceStore();
        return store;
    }

    @Override
    protected CompletionEvidenceStore reopen() {
        return store;
    }
}
