package com.senseloop.core.integration.api;

/** GET /api/v1/me/game 응답 (Backend API v1.3 §3). Core는 activeSessionId·serverNow·balanceUnits만 쓴다. */
public final class GameStateDto {
    public String userId;
    public Long balanceUnits;
    public Integer pickaxeLevel;
    public Integer ownedCount;
    public Integer reservedCount;
    /** null은 "점유 없음"일 뿐 "결과 없음"이 아니다(§3). */
    public String activeSessionId;
    public String lastSettledAt;
    public String serverNow;
}
