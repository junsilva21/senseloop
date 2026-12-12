package com.senseloop.core.research;

/**
 * 연구실 API2로 측정 한 건을 보내는 통로. 실제 구현은 HttpResearchApi이고, 시험에서는 가짜를 쓴다.
 * 예외를 던지지 않고 결과를 ResearchResult로 돌려준다.
 */
public interface ResearchApi {

    /** @param sender 설치마다 하나인 단말 UUID(ResearchSenderId) */
    ResearchResult send(ResearchUpload entry, String sender);
}
