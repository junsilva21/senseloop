package com.senseloop.core.ble;

/**
 * 0x181A Service Data의 구조 종류.
 * 이름은 Backend API v1.2의 sensorBinding.packetType(GENERAL/OPENSRC)과 맞춘다.
 */
public enum PacketType {
    /** 일반 센서. 정확히 8바이트, CO₂ → 온도×100 → timestamp (API v4 §3, F3 FR-36~37). */
    GENERAL,
    /** opensrc1~5. 13바이트 이상, 앞 13바이트만 해석 (API v4 §3, F3 FR-38~39). */
    OPENSRC
}
