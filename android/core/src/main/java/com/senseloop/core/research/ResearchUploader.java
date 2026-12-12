package com.senseloop.core.research;

import com.senseloop.core.ble.Measurement;
import com.senseloop.core.session.ResearchUploadState;

import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;

/**
 * Research 큐와 연구실 HTTP 전송을 잇는다 (F3 FR-76~83).
 *
 * 무엇인지: CoreSessionController가 BLE 측정을 넘기고(offer) 매 tick마다 부르는(pump) 진입점이다.
 * 어떻게 동작하는지
 * - offer와 pump는 Core 스레드에서만 부른다. 큐 상태는 이 스레드에서만 바뀐다.
 * - 실제 HTTP 요청은 executor(별도 스레드)에서 보낸다. 연구실 응답이 느려도(최대 연결 3초·응답 10초) BLE 처리와
 *   완료 근거 동결이 밀리지 않게 하려는 것이다. 결과는 다음 pump에서 Core 스레드가 큐에 반영한다.
 * - 전송 중 예외가 나면 요청이 나갔는지 모르므로 UNKNOWN으로 본다(자동 재전송 금지).
 * - 이 객체는 앱 프로세스 동안 하나만 쓴다(CoreIntegration). 어댑터가 바뀌어도 결과를 잃지 않는다.
 */
public final class ResearchUploader {

    private static final class Done {
        final ResearchUpload sent;
        final ResearchResult result;

        Done(ResearchUpload sent, ResearchResult result) {
            this.sent = sent;
            this.result = result;
        }
    }

    private final ResearchUploadQueue queue;
    private final ResearchApi api;
    private final String sender;
    private final Executor executor;
    private final ResearchStatusReporter statusReporter;
    private final ConcurrentLinkedQueue<Done> done = new ConcurrentLinkedQueue<Done>();

    public ResearchUploader(ResearchUploadQueue queue, ResearchApi api, String sender, Executor executor) {
        this(queue, api, sender, executor, null);
    }

    public ResearchUploader(ResearchUploadQueue queue, ResearchApi api, String sender, Executor executor,
                            ResearchStatusReporter statusReporter) {
        if (queue == null || api == null || executor == null) throw new IllegalArgumentException("필수 인자 누락");
        if (sender == null || sender.isEmpty()) throw new IllegalArgumentException("sender");
        this.queue = queue;
        this.api = api;
        this.sender = sender;
        this.executor = executor;
        this.statusReporter = statusReporter;
    }

    /** BLE 측정 한 건을 큐 대상인지 판정해 넣는다. */
    public ResearchUploadQueue.Offer offer(Measurement m, String mac, Integer rssi, String sessionId) {
        if (m == null) return ResearchUploadQueue.Offer.NOT_ELIGIBLE;
        return queue.offer(m, mac, rssi, sessionId);
    }

    /** 끝난 요청의 결과를 반영하고, 보낼 수 있으면 다음 한 건을 보낸다. */
    public void pump() {
        applyDone();
        if (statusReporter != null) statusReporter.pump();
        final ResearchUpload next = queue.next();
        if (next == null) return;
        try {
            executor.execute(new Runnable() {
                @Override public void run() {
                    ResearchResult r;
                    try {
                        r = api.send(next, sender);
                    } catch (RuntimeException e) {
                        r = ResearchResult.unknown("EXCEPTION " + e.getClass().getSimpleName());
                    }
                    done.add(new Done(next, r));
                }
            });
        } catch (RejectedExecutionException e) {
            done.add(new Done(next, ResearchResult.notSent("EXECUTOR_REJECTED")));
        }
        applyDone(); // 바로 실행하는 executor(시험)면 이번 pump에서 결과를 반영한다
    }

    private void applyDone() {
        Done d;
        while ((d = done.poll()) != null) queue.onResult(d.sent, d.result);
    }

    /** 완료 근거 researchUploads[]에 넣을 이 세션의 항목 상태. */
    public List<ResearchUploadState> statesForSession(String sessionId) {
        return queue.statesForSession(sessionId);
    }

    public ResearchUploadQueue getQueue() { return queue; }

    public String getSender() { return sender; }
}
