package com.senseloop.core.integration.api;

import com.senseloop.core.session.api.ResearchUploadDto;

import java.util.List;

/**
 * SessionView (Backend API v1.3 §2). 시작·GPS 인증·완료 제출·원세션 조회·취소 응답이 이 형식이다.
 * sensorBinding·settings는 시작 응답과 원세션 조회에만 있다. 필드 이름은 JSON 키와 같아서 Gson으로 바로 읽을 수 있다.
 */
public final class SessionViewDto {
    public String sessionId;
    public String sensorId;
    /** GPS_PENDING, ACTIVE, HP_ZERO_VERIFYING, SUBMISSION_GRACE, COMPLETION_PENDING, REWARD_PENDING, COMPLETED, FAILED, CANCELLED, EXPIRED */
    public String status;
    public String reasonCode;
    public String startedAt;
    public String gpsDeadlineAt;
    public String gpsReceivedAt;
    public String activeAt;
    public String activeDeadlineAt;
    public String submissionDeadlineAt;
    public String receivedAt;
    public String storedAt;
    public String verifiedAt;
    public String completedAt;
    public RewardDto reward;
    /** RECEIVING 또는 null. 독립 status가 아니다(§2). */
    public String processingPhase;
    public String serverNow;
    public String coreRuleVersion;
    public List<ResearchUploadDto> researchUploads;
    public SensorBindingDto sensorBinding;
    public SettingsDto settings;
}
