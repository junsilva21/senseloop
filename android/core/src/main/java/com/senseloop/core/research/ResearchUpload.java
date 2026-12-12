package com.senseloop.core.research;

/**
 * 연구실 API2(Mobile 업로드)로 보낼 측정 한 건과 그 전송 상태 (F3 FR-76~83, 통합 FR-F18·F19).
 *
 * 무엇인지: 단말 Research 큐에 영속 저장하는 항목이다. 요청에 들어갈 값(sensor·mac·temp·co2·time·rssi)은
 *   큐에 넣을 때 한 번 정하고 바꾸지 않는다. 그래서 재시도해도 같은 요청을 보낸다.
 * 중복 키: measurementId(= "sensor NN@원 timestamp")다. 설치 앱 안에서 이 키로 한 번만 큐에 넣는다(FR-76).
 *
 * 상태
 * - PENDING: 아직 보내지 않았거나, 요청이 나가지 않은 것이 확실한 실패 뒤 다시 기다린다. 자동 전송 대상이다.
 * - SENDING: 요청을 보내기 직전에 저장한 표시다. 결과를 받기 전에 앱이 끝나면 연구실이 저장했는지 알 수 없으므로,
 *   다음 실행에서 UNKNOWN으로 바꾼다. 연구실 서버는 중복을 지우지 않기 때문이다(FR-81).
 * - SUCCEEDED: HTTP 200, status=success, id를 모두 받았다(FR-78). recordId가 그 id다.
 * - FAILED: HTTP 400 등 연구실이 거절했다. 같은 요청을 자동으로 다시 보내지 않는다(FR-79).
 * - UNKNOWN: 요청을 보낸 뒤 결과를 모른다(응답 유실·시간 초과·200인데 본문 이상). 자동 재전송하지 않는다(FR-81).
 * - EXPIRED: 원측정 시각부터 7일이 지나 자동 전송을 멈췄다(FR-82).
 *
 * 이 객체는 값을 바꿀 수 없다. 상태가 바뀌면 with…() 메서드로 새 객체를 만들어 저장소에 update한다.
 */
public final class ResearchUpload {

    public enum State {
        PENDING, SENDING, SUCCEEDED, FAILED, UNKNOWN, EXPIRED;

        /** 자동 전송을 끝낸 상태인가. */
        public boolean isFinal() { return this != PENDING && this != SENDING; }
    }

    private final String clientUploadId;
    private final String measurementId;
    private final long seq;
    private final String sessionId;
    private final String sensor;
    private final String mac;
    private final String temp;
    private final long co2;
    private final long timeUnix;
    private final Integer rssi;
    private final long measuredAtEpochMs;
    private final State state;
    private final int failedAttempts;
    private final long statusRevision;
    private final Long statusAtEpochMs;
    private final String recordId;
    private final String errorDetail;

    public ResearchUpload(String clientUploadId, String measurementId, long seq, String sessionId, String sensor,
                          String mac, String temp, long co2, long timeUnix, Integer rssi, long measuredAtEpochMs,
                          State state, int failedAttempts, long statusRevision, Long statusAtEpochMs,
                          String recordId, String errorDetail) {
        if (clientUploadId == null || clientUploadId.isEmpty()) throw new IllegalArgumentException("clientUploadId");
        if (measurementId == null || measurementId.isEmpty()) throw new IllegalArgumentException("measurementId");
        if (sensor == null || sensor.isEmpty()) throw new IllegalArgumentException("sensor");
        if (mac == null || mac.isEmpty()) throw new IllegalArgumentException("mac");
        if (temp == null || temp.isEmpty()) throw new IllegalArgumentException("temp");
        if (state == null) throw new IllegalArgumentException("state");
        if (failedAttempts < 0 || statusRevision < 0) throw new IllegalArgumentException("음수 횟수");
        if ((state == State.SUCCEEDED) != (recordId != null && !recordId.isEmpty())) {
            throw new IllegalArgumentException("recordId는 SUCCEEDED일 때만 있다");
        }
        this.clientUploadId = clientUploadId;
        this.measurementId = measurementId;
        this.seq = seq;
        this.sessionId = sessionId;
        this.sensor = sensor;
        this.mac = mac;
        this.temp = temp;
        this.co2 = co2;
        this.timeUnix = timeUnix;
        this.rssi = rssi;
        this.measuredAtEpochMs = measuredAtEpochMs;
        this.state = state;
        this.failedAttempts = failedAttempts;
        this.statusRevision = statusRevision;
        this.statusAtEpochMs = statusAtEpochMs;
        this.recordId = recordId;
        this.errorDetail = errorDetail;
    }

    /** 상태를 바꾼 새 객체. statusRevision을 1 올린다. */
    ResearchUpload withState(State newState, int attempts, Long atEpochMs, String newRecordId, String detail) {
        return new ResearchUpload(clientUploadId, measurementId, seq, sessionId, sensor, mac, temp, co2, timeUnix, rssi,
                measuredAtEpochMs, newState, attempts, statusRevision + 1, atEpochMs, newRecordId, detail);
    }

    /** 같은 요청 값을 가졌는가(재광고 판정). 다르면 같은 측정 ID에 값이 다른 충돌이다. */
    boolean sameRequestValues(String otherTemp, long otherCo2) {
        return temp.equals(otherTemp) && co2 == otherCo2;
    }

    /** 앱 설치마다 처음 한 번 만든 업로드 ID(UUID). SenseLoop 상태 보고의 clientUploadId다. */
    public String getClientUploadId() { return clientUploadId; }
    /** 중복 키. "sensor NN@원 timestamp"(Measurement.getMeasurementId()). */
    public String getMeasurementId() { return measurementId; }
    /** 큐에 들어온 순서. 원측정 시각이 같을 때 순서를 정한다. */
    public long getSeq() { return seq; }
    /** 이 측정을 받은 SenseLoop 세션. 없으면 null. */
    public String getSessionId() { return sessionId; }
    /** API2 sensor 값(연구실 이름, opensrc는 sensor 07 등). */
    public String getSensor() { return sensor; }
    /** API2 mac 값(단말이 관측한 센서 주소). */
    public String getMac() { return mac; }
    /** API2 temp 값(°C, 소수 둘째 자리까지의 문자열). */
    public String getTemp() { return temp; }
    /** API2 co2 값(ppm, opensrc는 eCO₂). */
    public long getCo2() { return co2; }
    /** API2 time 값(패킷의 원 측정 Unix 초). 업로드 시각으로 바꾸지 않는다(FR-82). */
    public long getTimeUnix() { return timeUnix; }
    /** API2 rssi 값. 없으면 보내지 않는다. */
    public Integer getRssi() { return rssi; }
    /** 원측정 시각(epoch ms). 7일 보존과 전송 순서의 기준이다. */
    public long getMeasuredAtEpochMs() { return measuredAtEpochMs; }
    public State getState() { return state; }
    /** 요청이 나가지 않은 것이 확실한 실패 횟수. 재시도 간격을 정한다. */
    public int getFailedAttempts() { return failedAttempts; }
    /** 상태가 바뀐 횟수. SenseLoop 상태 보고의 statusRevision이다(API v1.3 §8). */
    public long getStatusRevision() { return statusRevision; }
    /** 마지막으로 상태가 바뀐 신뢰 시각(epoch ms). 신뢰 시각이 없었으면 null. */
    public Long getStatusAtEpochMs() { return statusAtEpochMs; }
    /** 연구실이 돌려준 id(문자열). SUCCEEDED일 때만 있다. */
    public String getRecordId() { return recordId; }
    /** 실패·보류 사유(HTTP 상태, error, missing 등). 없으면 null. */
    public String getErrorDetail() { return errorDetail; }
}
