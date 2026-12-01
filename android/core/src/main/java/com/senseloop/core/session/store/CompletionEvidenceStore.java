package com.senseloop.core.session.store;

/**
 * 완료 근거의 단말 영속 저장소 (F3 FR-63, Q-11 "단말 저장 방식은 구현에서 정한다").
 *
 * 무엇인지: CompletionFreezer가 쓰는 저장 규약이다. 실제 저장 방식(SQLite·Room·파일)은 Android 쪽 구현이 정한다.
 * 왜 인터페이스로 두는지: Core 판정 코드를 Android 없이 JVM에서 시험하기 위해서다. 테스트는 InMemoryCompletionEvidenceStore를 쓴다.
 *
 * 구현이 지켜야 할 것
 * 1. 각 메서드는 돌아오기 전에 내용을 영속 저장소에 확정해야 한다. 예를 들어 SQLite라면 트랜잭션 커밋 뒤에 돌아온다.
 *    "돌아왔다 = 프로세스가 죽어도 load()로 같은 값을 읽을 수 있다"가 성립해야 한다.
 *    CompletionFreezer는 saveSealed()가 돌아온 직후의 시각을 evidencePersistedOffsetMs로 쓰기 때문이다.
 * 2. 한 sessionId에 기록은 하나다. 덮어쓰지 않는다. 상태는 SEALED → FROZEN 또는 SEALED → LATE로만 바뀐다.
 * 3. 저장에 실패하면 예외를 던진다. 조용히 넘어가면 안 된다.
 */
public interface CompletionEvidenceStore {

    /**
     * 1단계: 봉인본을 저장한다.
     *
     * @throws IllegalStateException 이 sessionId에 이미 기록이 있음
     */
    void saveSealed(String sessionId, String sealedJson);

    /**
     * 2단계(정시): 최종 본문과 영속 저장 완료 시각을 기록하고 FROZEN으로 바꾼다.
     *
     * @throws IllegalStateException 기록이 없거나 SEALED가 아님
     */
    void saveFrozen(String sessionId, String submissionJson, long evidencePersistedOffsetMs);

    /**
     * 2단계(늦음): 영속 저장 완료 시각이 ACTIVE 한도를 넘었음을 기록하고 LATE로 바꾼다.
     *
     * @throws IllegalStateException 기록이 없거나 SEALED가 아님
     */
    void markLate(String sessionId, long evidencePersistedOffsetMs);

    /** 저장된 기록. 없으면 null. */
    StoredCompletion load(String sessionId);
}
