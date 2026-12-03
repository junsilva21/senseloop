package com.senseloop.core.session;

/**
 * 한 세션에서 바뀌지 않는 서버 발급 값 (Backend API v1.3 §4 시작 응답, §6 완료 근거의 버전 필드).
 *
 * 무엇인지: 시작 응답(또는 원세션 조회)에서 받은 sessionId·sensorId와 세 버전 문자열이다.
 * 왜 필요한지: 완료 근거는 settingsVersion·ruleVersion·coreRuleVersion을 시작 스냅샷과 대조받는다(§6).
 *   그래서 시작 때 받은 값을 그대로 보관했다가 그대로 보내야 한다. 현재 서버 설정으로 바꾸면 안 된다.
 * 어떻게 쓰는지: 시작 승인을 받으면 바로 만들어 영속 저장한다(§4 원세션 복구). 이 객체는 값을 바꿀 수 없다.
 *
 * 세 버전의 뜻
 * - settingsVersion: 시작 응답 settings.version (예: "cfg-1")
 * - ruleVersion: 시작 응답 settings.ruleVersion (예: "rule-1"). 관측 A의 ruleVersion과 같은 값이다
 * - coreRuleVersion: SessionView.coreRuleVersion (예: "ghost-core-v1"). Core 내부 엄격 규칙의 버전이다
 */
public final class SessionContext {
    private final String sessionId;
    private final String sensorId;
    private final String settingsVersion;
    private final String ruleVersion;
    private final String coreRuleVersion;

    public SessionContext(String sessionId, String sensorId, String settingsVersion, String ruleVersion,
                          String coreRuleVersion) {
        this.sessionId = require(sessionId, "sessionId");
        this.sensorId = require(sensorId, "sensorId");
        this.settingsVersion = require(settingsVersion, "settingsVersion");
        this.ruleVersion = require(ruleVersion, "ruleVersion");
        this.coreRuleVersion = require(coreRuleVersion, "coreRuleVersion");
    }

    private static String require(String v, String name) {
        if (v == null || v.isEmpty()) throw new IllegalArgumentException(name);
        return v;
    }

    public String getSessionId() { return sessionId; }
    public String getSensorId() { return sensorId; }
    public String getSettingsVersion() { return settingsVersion; }
    public String getRuleVersion() { return ruleVersion; }
    public String getCoreRuleVersion() { return coreRuleVersion; }
}
