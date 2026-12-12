package com.senseloop.core.session.api;

import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.session.ResearchUploadState;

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

    public static ResearchUploadDto fromState(ResearchUploadState state) {
        return new ResearchUploadDto(state.getClientUploadId(), state.getMeasurementId(),
                ApiFormats.rfc3339UtcMillis(state.getMeasuredAtEpochMs()), state.getStatusRevision(),
                state.getStatus().name(), ApiFormats.rfc3339UtcMillis(state.getReportedAtEpochMs()),
                state.getRecordId());
    }
}
