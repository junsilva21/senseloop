package com.senseloop.core.ble;

/**
 * 파싱·항목 오류 코드.
 * Backend API v1.2는 parseErrorCode·MeasurementField.errorCode·rawUnavailableReason의 값 목록을 정하지 않았다.
 * 그래서 아래 문자열은 Core가 정한 값이다. timestampErrorCode의 TIMESTAMP_SIGN_AMBIGUOUS만 v1.2 §5에 있는 이름이다.
 */
public final class ErrorCodes {
    private ErrorCodes() {}

    // 구조 파싱 실패 (PACKET_PARSED=false)
    public static final String NO_SERVICE_DATA = "NO_SERVICE_DATA";
    public static final String INVALID_LENGTH = "INVALID_LENGTH";

    // 값 오류 (MEASUREMENT_VALID=false)
    /** 범위 밖 (온도 −40~85℃, CO₂·eCO₂ 400~64,999ppm 밖). */
    public static final String OUT_OF_RANGE = "OUT_OF_RANGE";
    /** 읽기 실패 예시 값 (온도 −50℃, CO₂ 0). F1 FR-08. */
    public static final String READ_FAILURE = "READ_FAILURE";
    /** 포화 (CO₂·eCO₂ 65,000ppm 이상). F1 FR-08. */
    public static final String SATURATED = "SATURATED";
    /** opensrc3·4의 온도·습도 0 (알려진 오류). F3 FR-45. */
    public static final String KNOWN_ZERO_ERROR = "KNOWN_ZERO_ERROR";

    /** 자료에 범위 규칙이 없어 검사하지 않음 (습도·AQI·TVOC). 범위를 발명하지 않는다(F3 FR-39). */
    public static final String NO_VALIDATION_RULE = "NO_VALIDATION_RULE";

    // 시각 오류
    /** 일반 센서 timestamp 4바이트의 최상위 비트가 1이라 signed/unsigned 해석이 다름. F3 FR-37, API v1.2 §5. */
    public static final String TIMESTAMP_SIGN_AMBIGUOUS = "TIMESTAMP_SIGN_AMBIGUOUS";
    /** 측정 시각 > 기준 시각 + 30초. F3 FR-46. Core 내부(Research 사전 검사)에서만 쓴다. */
    public static final String TIMESTAMP_FUTURE = "TIMESTAMP_FUTURE";
    /** 신뢰할 서버 시각 기준점이 없어 미래 시각을 판정하지 못함. 통합 FR-F18. Core 내부에서만 쓴다. */
    public static final String NO_TRUSTED_SERVER_TIME = "NO_TRUSTED_SERVER_TIME";

    // 원본 미확보 (API v1.2 advertisement.rawData=null일 때 rawUnavailableReason)
    /** 광고 전체 AD 바이트를 얻지 못함. */
    public static final String RAW_AD_BYTES_UNAVAILABLE = "RAW_AD_BYTES_UNAVAILABLE";
}
