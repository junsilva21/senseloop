package com.senseloop.core.integration;

import com.senseloop.core.integration.api.ApiResult;
import com.senseloop.core.integration.api.StartAttemptRequest;

/**
 * 결과를 아직 모르는 시작 요청 하나를 단말에 보관한다.
 *
 * 무엇인지: "보냈지만 서버 결과를 확인하지 못한 POST /attempts"의 sensorId·requestId·coreRuleVersion이다.
 * 왜 필요한지: 시작 응답이 유실되면 서버에는 세션이 이미 생겼을 수 있다. 이때 새 requestId로 다시 시작하면
 *   SESSION_ALREADY_OCCUPIED가 나거나, 사용자가 원세션을 잃는다. 그래서 같은 requestId·같은 본문으로 원결과를 복구한다
 *   (Backend API v1.3 §4 "원세션 복구", F3 TC-07).
 *   UI는 버튼을 누를 때마다 새 UUID를 만든다(MainActivity.bindDetail). 그래서 재사용 판단은 Core가 한다
 *   (docs/ANDROID_UI_INTEGRATION.md 1절 "START_MISSION의 requestId 반복과 중복 요청 복구는 Core·Backend 책임").
 * 어떻게 동작하는지:
 *   1) prepare(): 보관된 요청이 있으면 그것을 그대로 돌려준다. 다른 센서를 눌렀어도 먼저 옛 요청의 결과를 확인해야 하므로
 *      옛 요청을 돌려준다. 없으면 UI가 준 requestId로 새 요청을 만들어 **보내기 전에** 저장한다.
 *   2) onResult(): 서버가 확정해 답했으면(2xx 또는 결과가 분명한 4xx) 지운다. 결과를 모르면(전송 실패, 5xx, 408, 429) 남긴다.
 *      401·403은 인증 문제라 서버가 시작을 처리하지 않았을 수도, 처리했을 수도 있으므로 남긴다(Core 결정).
 */
public final class PendingStartRegistry {
    static final String KEY = "core.start.pending";

    private final KeyValueStore store;

    public PendingStartRegistry(KeyValueStore store) {
        if (store == null) throw new IllegalArgumentException("store");
        this.store = store;
    }

    /**
     * 이번에 보낼 시작 요청.
     *
     * @param sensorId           UI가 고른 센서
     * @param proposedRequestId  UI가 이번 클릭에 만든 UUID. 보관된 요청이 없을 때만 쓴다
     * @param coreRuleVersion    이 앱의 CoreRules 버전
     */
    public StartAttemptRequest prepare(String sensorId, String proposedRequestId, String coreRuleVersion) {
        return prepare(sensorId, proposedRequestId, coreRuleVersion, null);
    }

    public StartAttemptRequest prepare(String sensorId, String proposedRequestId, String coreRuleVersion, String listId) {
        StartAttemptRequest pending = pending();
        if (pending != null) return pending;
        StartAttemptRequest fresh = new StartAttemptRequest(sensorId, proposedRequestId, coreRuleVersion, listId);
        String original = fresh.sensorId + "\n" + fresh.requestId + "\n" + fresh.coreRuleVersion;
        store.put(KEY, listId == null ? original : original + "\n" + listId);
        return fresh;
    }

    /** 보관된 요청. 없으면 null. */
    public StartAttemptRequest pending() {
        String raw = store.get(KEY);
        if (raw == null) return null;
        String[] parts = raw.split("\n", -1);
        if (parts.length != 3 && parts.length != 4) {
            store.remove(KEY); // 형식이 깨진 값은 복구에 쓸 수 없다
            return null;
        }
        return new StartAttemptRequest(parts[0], parts[1], parts[2], parts.length == 4 ? parts[3] : null);
    }

    /** 보낸 요청의 결과를 알린다. */
    public void onResult(StartAttemptRequest sent, ApiResult<?> result) {
        if (sent == null || result == null) throw new IllegalArgumentException("sent·result");
        if (!sent.equals(pending())) return; // 이미 정리된 요청
        if (isSettled(result)) store.remove(KEY);
    }

    static boolean isSettled(ApiResult<?> result) {
        if (result.isSuccess()) return true;
        if (result.isOutcomeUnknown()) return false;
        int s = result.getHttpStatus();
        return s != 401 && s != 403;
    }
}
