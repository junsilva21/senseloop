package com.senseloop.core.research;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.CoreServerApi;
import com.senseloop.core.session.api.ResearchUploadDto;

import java.nio.charset.StandardCharsets;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.LongSupplier;

/** Sends the latest persisted Research state to SenseLoop independently of the Research uploader. */
public final class ResearchStatusReporter {
    public interface Store {
        ResearchUpload nextUnreported();
        void finishReport(ResearchUpload entry, String rejection);
    }

    private static final long MIN_GAP_MS = 1_000L;
    private static final long FIRST_RETRY_MS = 5_000L;
    private static final long MAX_RETRY_MS = 60_000L;

    private final Store store;
    private final CoreServerApi api;
    private final Executor executor;
    private final LongSupplier elapsedMs;
    private final AtomicBoolean inFlight = new AtomicBoolean();
    private volatile long nextAttemptMs;
    private long retryMs = FIRST_RETRY_MS;

    public ResearchStatusReporter(Store store, CoreServerApi api, Executor executor, LongSupplier elapsedMs) {
        this.store = store;
        this.api = api;
        this.executor = executor;
        this.elapsedMs = elapsedMs;
    }

    /** This also runs after mission completion so later Research results reach the original session. */
    public void pump() {
        if (elapsedMs.getAsLong() < nextAttemptMs || !inFlight.compareAndSet(false, true)) return;
        try {
            executor.execute(this::sendLatest);
        } catch (RejectedExecutionException stopped) {
            inFlight.set(false);
        }
    }

    private void sendLatest() {
        try {
            ResearchUpload entry = store.nextUnreported();
            if (entry != null && !send(entry)) {
                defer();
                return;
            }
            retryMs = FIRST_RETRY_MS;
            nextAttemptMs = elapsedMs.getAsLong() + MIN_GAP_MS;
        } catch (RuntimeException unavailable) {
            defer();
        } finally {
            inFlight.set(false);
        }
    }

    private boolean send(ResearchUpload entry) {
        ResearchUploadDto upload = ResearchUploadDto.fromState(ResearchUploadQueue.toState(entry));
        String identity = "research-status:" + upload.clientUploadId + ":" + upload.statusRevision;
        String reportId = UUID.nameUUIDFromBytes(identity.getBytes(StandardCharsets.UTF_8)).toString();
        ApiResult<ResearchUploadDto> result = api.reportResearchUpload(entry.getSessionId(), reportId, upload);
        ResearchUploadDto current = result.getBody();
        if (result.isSuccess() && current != null && upload.clientUploadId.equals(current.clientUploadId)
                && upload.measurementId.equals(current.measurementId)
                && (current.statusRevision > upload.statusRevision
                || (current.statusRevision == upload.statusRevision && upload.status.equals(current.status)
                && Objects.equals(upload.recordId, current.recordId)))) {
            store.finishReport(entry, null);
            return true;
        }
        int status = result.getHttpStatus();
        String code = result.getErrorCode();
        if (status == 400 || status == 409 || status == 422
                || (status == 404 && "SESSION_NOT_FOUND".equals(code))) {
            store.finishReport(entry, code == null ? "HTTP_" + status : code);
            return true;
        }
        return false;
    }

    private void defer() {
        nextAttemptMs = elapsedMs.getAsLong() + retryMs;
        retryMs = Math.min(MAX_RETRY_MS, retryMs * 2);
    }
}
