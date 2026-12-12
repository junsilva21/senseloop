package com.senseloop.core.integration.api;

import com.senseloop.core.session.api.ResearchUploadDto;
import com.senseloop.core.session.queue.EventResult;

import java.util.List;

/**
 * Core가 쓰는 SenseLoop 서버 호출 경계 (Backend API v1.3 경로 기준).
 *
 * 무엇인지: Core 판정 코드와 HTTP 클라이언트 사이의 인터페이스다.
 * 왜 필요한지: 서버(02 Backend)가 아직 배포되지 않았다. 그리고 Core 흐름을 JVM 테스트로 확인하려면 가짜 서버를 끼울 수 있어야 한다.
 *   그래서 Retrofit 구현은 이 인터페이스 뒤에 따로 만든다(인수인계 12.2 #3).
 * 구현 규칙
 *   - 모든 메서드는 동기 호출이다. 호출한 쪽이 작업 스레드에서 부른다. UI 스레드에서 부르면 안 된다.
 *   - 인증 헤더(Authorization: Bearer)는 구현이 붙인다. Core는 토큰을 다루지 않는다.
 *   - 관측 A와 완료 근거는 Core가 만든 JSON 문자열을 바이트 그대로 보낸다. DTO로 다시 직렬화하면 재제출 본문이 달라질 수 있다(§6).
 *   - 관측 A 응답 200의 results[]는 EventResult 목록으로 바꿔 준다.
 */
public interface CoreServerApi {

    /** GET /api/v1/me/game */
    ApiResult<GameStateDto> getGame();

    /** POST /api/v1/attempts/{sessionId}/research-upload-status */
    ApiResult<ResearchUploadDto> reportResearchUpload(String sessionId, String reportId, ResearchUploadDto upload);

    /** POST /api/v1/attempts (201이면 SessionView + sensorBinding + settings) */
    ApiResult<SessionViewDto> startAttempt(StartAttemptRequest request);

    /** POST /api/v1/attempts/{sessionId}/gps */
    ApiResult<SessionViewDto> authenticateGps(String sessionId, GpsAuthRequest request);

    /** POST /api/v1/attempts/{sessionId}/observations — 본문은 ObservationBatch.getRequestJson() */
    ApiResult<List<EventResult>> postObservations(String sessionId, String requestJson);

    /** POST /api/v1/attempts/{sessionId}/submissions — 본문은 FreezeResult.getSubmissionJson() (202 또는 200) */
    ApiResult<SessionViewDto> submitCompletion(String sessionId, String submissionJson);

    /** GET /api/v1/attempts/{sessionId} */
    ApiResult<SessionViewDto> getAttempt(String sessionId);

    /** POST /api/v1/attempts/{sessionId}/cancel */
    ApiResult<SessionViewDto> cancel(String sessionId, CancelRequest request);

    /**
     * POST /api/v1/attempts/{sessionId}/terminations — 본문은 FieldSessionEngine.terminationJson()이 만든 문자열.
     * 성공하면 200 SessionView(status=FAILED, reasonCode=종료 사유). 같은 requestId·같은 본문이면 서버가 원결과를 돌려준다.
     */
    ApiResult<SessionViewDto> terminate(String sessionId, String terminationJson);
}
