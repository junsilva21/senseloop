package com.senseloop.core.integration.api;

/** 시작 응답·원세션 조회의 sensorBinding (Backend API v1.3 §4). 필드 이름은 JSON 키와 같다. */
public final class SensorBindingDto {
    public String labId;
    public String bleName;
    /** GENERAL 또는 OPENSRC */
    public String packetType;
    public Double latitude;
    public Double longitude;
}
