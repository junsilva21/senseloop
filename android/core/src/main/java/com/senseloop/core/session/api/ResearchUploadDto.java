package com.senseloop.core.session.api;

/**
 * Backend API v1.3 §6·§8 ResearchUpload.
 * clientUploadId·measurementId·measuredAt·statusRevision·status·reportedAt·recordId(string|null).
 */
public final class ResearchUploadDto {
    public final String clientUploadId;
    public final String measurementId;
    public final String measuredAt;
    public final long statusRevision;
    public final String status;
    public final String reportedAt;
    public final String recordId;

    public ResearchUploadDto(String clientUploadId, String measurementId, String measuredAt, long statusRevision,
                      String status, String reportedAt, String recordId) {
        this.clientUploadId = clientUploadId;
        this.measurementId = measurementId;
        this.measuredAt = measuredAt;
        this.statusRevision = statusRevision;
        this.status = status;
        this.reportedAt = reportedAt;
        this.recordId = recordId;
    }
}
