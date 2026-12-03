package com.senseloop.core.session.queue;

import java.util.List;

/**
 * 관측 큐의 단말 영속 저장소 (F3 FR-92·95, Q-11 "단말 저장 방식은 구현에서 정한다").
 *
 * 무엇인지: ObservationQueue가 쓰는 저장 규약이다. 실제 저장 방식(Room·SQLite·파일)은 Android 쪽 구현이 정한다.
 * 왜 인터페이스로 두는지: CompletionEvidenceStore와 같은 이유다. Core 판정 코드를 JVM에서 시험하기 위해서다.
 *
 * 구현이 지켜야 할 것
 * 1. 각 메서드는 돌아오기 전에 내용을 영속 저장소에 확정해야 한다. 예를 들어 SQLite라면 트랜잭션 커밋 뒤에 돌아온다.
 *    그래야 앱이 갑자기 끝나도 사건과 원 eventId가 남는다(FR-95 1항 "종료 전에 영속 기록한 사건").
 * 2. 키는 (sessionId, eventId)다. insert는 이미 있는 키면 예외를 던지고, update는 없는 키면 예외를 던진다.
 * 3. eventJson·observedAtEpochMs·phase·seq는 insert 뒤에 바꾸지 않는다. update는 상태와 시도 횟수, 서버 응답 값만 바꾼다.
 * 4. 저장에 실패하면 예외를 던진다. 조용히 넘어가면 안 된다.
 */
public interface ObservationQueueStore {

    /** 저장된 기록 전부. 순서는 상관없다(ObservationQueue가 seq로 정렬한다). */
    List<QueuedObservation> loadAll();

    /** @throws IllegalStateException 이미 같은 (sessionId, eventId)가 있음 */
    void insert(QueuedObservation entry);

    /** @throws IllegalStateException 같은 (sessionId, eventId)가 없음 */
    void update(QueuedObservation entry);
}
