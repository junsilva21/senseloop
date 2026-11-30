package com.senseloop.core.session;

/**
 * ACTIVE 중 활동을 멈추게 하는 원인 (F3 FR-14·22·23).
 * 이름은 Backend API v1.3 종료 보고의 reasonCode와 같다.
 *
 * 이 값은 "여기서부터 누적을 멈췄다"는 사실이다. 이것이 미완료 종료가 되는지는 세션 계층이 정한다.
 * 정시 완료 근거를 이미 영속 저장했다면 종료가 아니라 기존 근거의 제출·복구로 간다(FR-14 2항).
 *
 * 위치 서비스 OFF(LOCATION_SERVICE_OFF)는 여기 없다. Core는 이를 종료가 아니라 품질 정지로 다룬다(인수인계 10.5).
 */
public enum StopReason {
    /** 신선하고 정확한 표본에서 d > 50m. */
    OUT_OF_RANGE,
    PERMISSION_REVOKED,
    BLUETOOTH_OFF,
    /** 필수 BLE 스캔이 멈춤. */
    SCAN_INTERRUPTED,
    /** 앱이 전경을 벗어났거나 미션 화면이 아님. */
    FOREGROUND_EXIT
}
