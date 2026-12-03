package com.senseloop.core.integration.api;

/**
 * 서버 호출 한 번의 결과.
 *
 * 무엇인지: 성공·HTTP 오류·전송 실패를 하나의 값으로 담는다.
 * 왜 필요한지: Core는 세 경우를 다르게 처리해야 한다. 예를 들어 시작 요청이 전송 실패로 끝나면 서버가 처리했는지 알 수 없다.
 *   그래서 다음 시도에도 같은 requestId·같은 본문을 보내야 한다(Backend API v1.3 §4 "원세션 복구").
 *   하지만 409·422처럼 서버가 확정해 답한 오류는 그 요청을 끝낸다.
 * 어떻게 쓰는지: CoreServerApi 구현(Retrofit 등)이 HTTP 응답을 이 세 가지 중 하나로 바꿔 돌려준다.
 */
public final class ApiResult<T> {

    public enum Kind {
        /** HTTP 2xx. body가 있다. */
        SUCCESS,
        /** 서버가 2xx가 아닌 상태 코드로 답했다. errorCode는 오류 본문의 error.code(없으면 null). */
        HTTP_ERROR,
        /** 연결 실패·시간 초과·응답 유실. 서버가 처리했는지 알 수 없다. */
        TRANSPORT_FAILURE
    }

    private final Kind kind;
    private final int httpStatus;
    private final T body;
    private final String errorCode;
    private final String errorSessionId;

    private ApiResult(Kind kind, int httpStatus, T body, String errorCode, String errorSessionId) {
        this.kind = kind;
        this.httpStatus = httpStatus;
        this.body = body;
        this.errorCode = errorCode;
        this.errorSessionId = errorSessionId;
    }

    public static <T> ApiResult<T> success(int httpStatus, T body) {
        if (httpStatus < 200 || httpStatus > 299) throw new IllegalArgumentException("2xx만 성공이다");
        return new ApiResult<T>(Kind.SUCCESS, httpStatus, body, null, null);
    }

    /**
     * @param errorSessionId 오류 본문 error.details.sessionId(예: SESSION_ALREADY_OCCUPIED). 없으면 null
     */
    public static <T> ApiResult<T> httpError(int httpStatus, String errorCode, String errorSessionId) {
        if (httpStatus >= 200 && httpStatus <= 299) throw new IllegalArgumentException("2xx는 오류가 아니다");
        return new ApiResult<T>(Kind.HTTP_ERROR, httpStatus, null, errorCode, errorSessionId);
    }

    public static <T> ApiResult<T> transportFailure() {
        return new ApiResult<T>(Kind.TRANSPORT_FAILURE, 0, null, null, null);
    }

    public Kind getKind() { return kind; }
    public int getHttpStatus() { return httpStatus; }
    public T getBody() { return body; }
    public String getErrorCode() { return errorCode; }
    public String getErrorSessionId() { return errorSessionId; }
    public boolean isSuccess() { return kind == Kind.SUCCESS; }

    /**
     * 서버가 요청을 처리했는지 알 수 없는 결과인가. 전송 실패, 5xx, 408, 429가 여기에 든다.
     * 이때 변경 요청은 같은 키·같은 본문으로 다시 보낸다(§1 멱등 규칙).
     */
    public boolean isOutcomeUnknown() {
        if (kind == Kind.TRANSPORT_FAILURE) return true;
        return kind == Kind.HTTP_ERROR && (httpStatus >= 500 || httpStatus == 408 || httpStatus == 429);
    }
}
