package com.senseloop.core.session;

/**
 * 완료 근거를 동결하는 순간의 Research 업로드 항목 하나 (Backend API v1.3 §6·§8 ResearchUpload).
 *
 * 무엇인지: 연구실 API2로 보낼(또는 보낸) 측정 한 건의 상태 스냅샷이다.
 * 왜 여기 있는지: 완료 근거 본문에 researchUploads[]가 들어가야 하기 때문이다. 큐 자체(센서별 10초·앱 전체 1초,
 *   중복키, UNKNOWN 처리)는 7단계에서 만든다. 지금은 7단계 큐가 이 객체 목록을 넘겨 준다고 가정한다.
 * 규칙(§8): recordId는 SUCCEEDED일 때만 있고 그 밖에는 null이다. statusRevision은 0 이상이다.
 *   measuredAtEpochMs는 원측정 시각이다. 정렬에 쓰므로 문자열이 아니라 ms로 받는다.
 */
public final class ResearchUploadState {

    /** API ResearchUpload.status. */
    public enum Status { NOT_ATTEMPTED, PENDING, SUCCEEDED, FAILED, UNKNOWN }

    private final String clientUploadId;
    private final String measurementId;
    private final long measuredAtEpochMs;
    private final long statusRevision;
    private final Status status;
    private final long reportedAtEpochMs;
    private final String recordId;

    public ResearchUploadState(String clientUploadId, String measurementId, long measuredAtEpochMs,
                               long statusRevision, Status status, long reportedAtEpochMs, String recordId) {
        if (clientUploadId == null || clientUploadId.isEmpty()) throw new IllegalArgumentException("clientUploadId");
        if (measurementId == null || measurementId.isEmpty()) throw new IllegalArgumentException("measurementId");
        if (statusRevision < 0) throw new IllegalArgumentException("statusRevision은 0 이상");
        if (status == null) throw new IllegalArgumentException("status");
        if (status == Status.SUCCEEDED && (recordId == null || recordId.isEmpty())) {
            throw new IllegalArgumentException("SUCCEEDED에는 recordId가 필요하다(API v1.3 §8)");
        }
        if (status != Status.SUCCEEDED && recordId != null) {
            throw new IllegalArgumentException("SUCCEEDED가 아니면 recordId는 null이다(API v1.3 §8)");
        }
        this.clientUploadId = clientUploadId;
        this.measurementId = measurementId;
        this.measuredAtEpochMs = measuredAtEpochMs;
        this.statusRevision = statusRevision;
        this.status = status;
        this.reportedAtEpochMs = reportedAtEpochMs;
        this.recordId = recordId;
    }

    public String getClientUploadId() { return clientUploadId; }
    public String getMeasurementId() { return measurementId; }
    public long getMeasuredAtEpochMs() { return measuredAtEpochMs; }
    public long getStatusRevision() { return statusRevision; }
    public Status getStatus() { return status; }
    public long getReportedAtEpochMs() { return reportedAtEpochMs; }
    public String getRecordId() { return recordId; }
}
