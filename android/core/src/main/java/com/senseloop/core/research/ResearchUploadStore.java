package com.senseloop.core.research;

import java.util.List;

/**
 * Research 큐의 단말 영속 저장소 (F3 FR-76·80·82).
 *
 * 구현이 지켜야 할 것(ObservationQueueStore와 같은 방식)
 * 1. 각 메서드는 돌아오기 전에 내용을 영속 저장소에 확정한다. 특히 SENDING 표시는 요청을 보내기 전에 확정돼야 한다.
 *    그래야 결과를 받기 전에 앱이 끝났을 때 "보냈을 수도 있다"를 다음 실행에서 알 수 있다.
 * 2. 키는 measurementId다. insert는 이미 있는 키면 예외를 던지고, update는 없는 키면 예외를 던진다.
 * 3. update는 상태·시도 횟수·statusRevision·상태 시각·recordId·사유만 바꾼다. 요청 값과 clientUploadId, seq,
 *    원측정 시각, 세션 ID가 저장된 값과 다르면 바꾸지 않고 예외를 던진다.
 * 4. 저장에 실패하면 예외를 던진다.
 */
public interface ResearchUploadStore {

    /** 저장된 항목 전부. 순서는 상관없다. */
    List<ResearchUpload> loadAll();

    /** @throws IllegalStateException 이미 같은 measurementId가 있음 */
    void insert(ResearchUpload entry);

    /** @throws IllegalStateException 같은 measurementId가 없거나 바꾸면 안 되는 값이 다름 */
    void update(ResearchUpload entry);
}
