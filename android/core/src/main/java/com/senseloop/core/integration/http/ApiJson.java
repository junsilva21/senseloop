package com.senseloop.core.integration.http;

import com.senseloop.core.integration.api.CancelRequest;
import com.senseloop.core.integration.api.GameEconomyDto;
import com.senseloop.core.integration.api.GameStateDto;
import com.senseloop.core.integration.api.GpsAuthRequest;
import com.senseloop.core.integration.api.MissionDto;
import com.senseloop.core.integration.api.RewardDto;
import com.senseloop.core.integration.api.SensorBindingDto;
import com.senseloop.core.integration.api.SessionViewDto;
import com.senseloop.core.integration.api.SettingsDto;
import com.senseloop.core.integration.api.StartAttemptRequest;
import com.senseloop.core.integration.http.JsonReader.JsonFormatException;
import com.senseloop.core.session.api.ResearchUploadDto;
import com.senseloop.core.session.queue.EventResult;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * 서버와 주고받는 JSON을 만들고 읽는다 (Backend API v1.3).
 *
 * 무엇인지: 요청 DTO → JSON 문자열, 응답 JSON 문자열 → DTO 변환이다.
 * 왜 필요한지: Core 모듈은 외부 JSON 라이브러리를 쓰지 않는다. 그래서 변환을 직접 한다.
 *   요청 JSON을 문자열로 직접 만들면 키 순서와 `null` 표기가 항상 같다. 같은 requestId로 다시 보낼 때 본문이 달라지지 않는다.
 * 어떻게 동작하는지
 *   - 요청: 필드 이름과 순서는 API 명세서 예시와 같다. 문자열은 JSON 규칙대로 이스케이프한다.
 *   - 응답: 모르는 키는 무시한다. 서버가 필드를 추가해도 앱이 깨지지 않게 하려는 것이다.
 *     필수 키(sessionId·status 등)가 없거나 형식이 다르면 JsonFormatException을 던진다.
 */
final class ApiJson {

    private ApiJson() {}

    /** 오류 본문 error.code와 error.details.sessionId. 읽을 수 없으면 둘 다 null이다. */
    static final class ErrorInfo {
        final String code;
        final String sessionId;

        ErrorInfo(String code, String sessionId) {
            this.code = code;
            this.sessionId = sessionId;
        }
    }

    /** POST /api/v1/users 응답에서 Core가 쓰는 값 */
    static final class AccountInfo {
        final String userId;
        final String accessToken;

        AccountInfo(String userId, String accessToken) {
            this.userId = userId;
            this.accessToken = accessToken;
        }
    }

    // ------------------------------------------------------------------ 요청 만들기

    static String startAttemptBody(StartAttemptRequest r) {
        return "{\"sensorId\":" + quote(r.sensorId)
                + ",\"requestId\":" + quote(r.requestId)
                + ",\"coreRuleVersion\":" + quote(r.coreRuleVersion)
                + (r.listId == null ? "" : ",\"listId\":" + quote(r.listId)) + "}";
    }

    static String gpsBody(GpsAuthRequest r) {
        return "{\"requestId\":" + quote(r.requestId)
                + ",\"latitude\":" + number(r.latitude)
                + ",\"longitude\":" + number(r.longitude)
                + ",\"accuracyMeters\":" + number(r.accuracyMeters)
                + ",\"measuredAt\":" + quote(r.measuredAt)
                + ",\"fixAgeMs\":" + r.fixAgeMs + "}";
    }

    static String cancelBody(CancelRequest r) {
        return "{\"requestId\":" + quote(r.requestId) + ",\"reasonCode\":" + quote(r.reasonCode) + "}";
    }

    static String registrationBody(String registrationRequestId) {
        return "{\"registrationRequestId\":" + quote(registrationRequestId) + "}";
    }

    private static String number(double v) {
        if (Double.isNaN(v) || Double.isInfinite(v)) throw new IllegalArgumentException("JSON에 쓸 수 없는 수: " + v);
        return Double.toString(v);
    }

    /** JSON 문자열 리터럴로 만든다. 따옴표·역슬래시·제어 문자를 이스케이프한다. */
    static String quote(String text) {
        StringBuilder sb = new StringBuilder(text.length() + 2);
        sb.append('"');
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                default:
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        sb.append('"');
        return sb.toString();
    }

    // ------------------------------------------------------------------ 응답 읽기

    static SessionViewDto sessionView(String json) {
        Map<String, Object> m = rootObject(json);
        SessionViewDto d = new SessionViewDto();
        d.sessionId = requireString(m, "sessionId");
        d.sensorId = string(m, "sensorId");
        d.status = requireString(m, "status");
        d.reasonCode = string(m, "reasonCode");
        d.startedAt = string(m, "startedAt");
        d.gpsDeadlineAt = string(m, "gpsDeadlineAt");
        d.gpsReceivedAt = string(m, "gpsReceivedAt");
        d.activeAt = string(m, "activeAt");
        d.activeDeadlineAt = string(m, "activeDeadlineAt");
        d.submissionDeadlineAt = string(m, "submissionDeadlineAt");
        d.receivedAt = string(m, "receivedAt");
        d.storedAt = string(m, "storedAt");
        d.verifiedAt = string(m, "verifiedAt");
        d.completedAt = string(m, "completedAt");
        d.processingPhase = string(m, "processingPhase");
        d.serverNow = string(m, "serverNow");
        d.coreRuleVersion = string(m, "coreRuleVersion");
        d.reward = reward(object(m, "reward"));
        d.sensorBinding = sensorBinding(object(m, "sensorBinding"));
        d.settings = settings(object(m, "settings"));
        d.researchUploads = researchUploads(list(m, "researchUploads"));
        return d;
    }

    static GameStateDto gameState(String json) {
        Map<String, Object> m = rootObject(json);
        GameStateDto d = new GameStateDto();
        d.userId = requireString(m, "userId");
        d.balanceUnits = longValue(m, "balanceUnits");
        d.pickaxeLevel = intValue(m, "pickaxeLevel");
        d.ownedCount = intValue(m, "ownedCount");
        d.reservedCount = intValue(m, "reservedCount");
        d.activeSessionId = string(m, "activeSessionId");
        d.lastSettledAt = string(m, "lastSettledAt");
        d.serverNow = string(m, "serverNow");
        return d;
    }

    static List<MissionDto> missions(String json) {
        Map<String, Object> response = rootObject(json);
        List<Object> items = list(response, "items");
        String listId = string(response, "listId");
        if (items == null) throw new JsonFormatException("items가 없다");
        List<MissionDto> result = new ArrayList<>(items.size());
        for (Object item : items) {
            Map<String, Object> mission = asObject(item, "items[]");
            Boolean eligible = bool(mission, "eligible");
            Long cooldown = longValue(mission, "cooldownRemainingMs");
            if (eligible == null || cooldown == null || cooldown < 0) {
                throw new JsonFormatException("미션 참여 가능 여부 또는 대기 시간이 올바르지 않다");
            }
            result.add(new MissionDto(requireString(mission, "sensorId"),
                    requireString(mission, "locationName"), requireString(mission, "participationMode"),
                    string(mission, "unavailableReason"), intValue(mission, "recommendationScore"),
                    eligible, cooldown, listId));
        }
        return result;
    }

    static String economyRequest(String requestId, Integer expectedLevel) {
        String body = "{\"requestId\":" + quote(requestId);
        if (expectedLevel != null) body += ",\"expectedLevel\":" + expectedLevel;
        return body + "}";
    }

    static List<GameEconomyDto.CollectionSlot> collection(String json) {
        List<Object> entries = list(rootObject(json), "slots");
        if (entries == null) throw new JsonFormatException("slots가 없다");
        List<GameEconomyDto.CollectionSlot> slots = new ArrayList<>(entries.size());
        for (Object entry : entries) {
            Map<String, Object> slot = asObject(entry, "slots[]");
            Boolean discovered = bool(slot, "discovered");
            String visibility = requireString(slot, "visibility");
            if (discovered == null || discovered != "REVEALED".equals(visibility)) {
                throw new JsonFormatException("visibility와 discovered가 일치하지 않는다");
            }
            slots.add(new GameEconomyDto.CollectionSlot(requireString(slot, "slotId"),
                    discovered ? requireString(slot, "speciesId") : null, visibility, discovered,
                    requireValue(intValue(slot, "ownedCount"), "ownedCount"),
                    discovered ? requireString(slot, "displayName") : null,
                    discovered ? requireValue(longValue(slot, "productionRateUnitsPerMs"),
                            "productionRateUnitsPerMs") : null,
                    discovered ? requireString(slot, "grade") : null,
                    discovered ? requireString(slot, "element") : null));
        }
        return slots;
    }

    static GameEconomyDto.Inventory inventory(String json) {
        Map<String, Object> result = rootObject(json);
        List<Object> entries = list(result, "items");
        if (entries == null) throw new JsonFormatException("items가 없다");
        List<GameEconomyDto.Monster> items = new ArrayList<>(entries.size());
        for (Object entry : entries) {
            Map<String, Object> item = asObject(entry, "items[]");
            items.add(new GameEconomyDto.Monster(requireString(item, "instanceId"),
                    requireString(item, "speciesId"), requireString(item, "grade"),
                    requireString(item, "element"), requireString(item, "displayName"),
                    requireValue(longValue(item, "productionRateUnitsPerMs"), "productionRateUnitsPerMs")));
        }
        return new GameEconomyDto.Inventory(items, requireValue(intValue(result, "reservedCount"),
                "reservedCount"), requireValue(intValue(result, "capacity"), "capacity"));
    }

    static GameEconomyDto.Wallet wallet(String json) {
        Map<String, Object> result = rootObject(json);
        return new GameEconomyDto.Wallet(requireValue(longValue(result, "balanceUnits"), "balanceUnits"),
                requireValue(longValue(result, "estimatedPendingUnits"), "estimatedPendingUnits"),
                requireString(result, "lastSettledAt"));
    }

    static GameEconomyDto.Pickaxe pickaxe(String json) {
        Map<String, Object> result = rootObject(json);
        if (!result.containsKey("nextUpgradeCostUnits")) {
            throw new JsonFormatException("nextUpgradeCostUnits가 없다");
        }
        return new GameEconomyDto.Pickaxe(requireValue(intValue(result, "level"), "level"),
                requireValue(intValue(result, "miningDamageUnitsPerMs"), "miningDamageUnitsPerMs"),
                longValue(result, "nextUpgradeCostUnits"));
    }

    static boolean releaseResult(String json, String instanceId) {
        Map<String, Object> result = rootObject(json);
        if (!instanceId.equals(requireString(result, "instanceId"))) {
            throw new JsonFormatException("다른 몬스터의 방출 결과");
        }
        requireString(result, "releasedAt");
        requireValue(intValue(result, "ownedCount"), "ownedCount");
        requireValue(longValue(result, "balanceUnits"), "balanceUnits");
        requireString(result, "lastSettledAt");
        return true;
    }

    static boolean settlementResult(String json) {
        Map<String, Object> result = rootObject(json);
        requireValue(longValue(result, "creditedUnits"), "creditedUnits");
        requireValue(longValue(result, "balanceUnits"), "balanceUnits");
        requireString(result, "settledAt");
        return true;
    }

    static boolean upgradeResult(String json, int expectedLevel) {
        Map<String, Object> result = rootObject(json);
        if (requireValue(intValue(result, "level"), "level") != expectedLevel) {
            throw new JsonFormatException("강화 후 단계가 요청과 다르다");
        }
        requireValue(intValue(result, "miningDamageUnitsPerMs"), "miningDamageUnitsPerMs");
        requireValue(longValue(result, "chargedUnits"), "chargedUnits");
        requireValue(longValue(result, "balanceUnits"), "balanceUnits");
        requireString(result, "lastSettledAt");
        return true;
    }

    private static <T> T requireValue(T value, String name) {
        if (value == null) throw new JsonFormatException(name + "가 없다");
        return value;
    }

    /** 관측 A 응답 {"results":[{eventId,status,reasonCode,qualification}, ...]} */
    static List<EventResult> eventResults(String json) {
        Map<String, Object> m = rootObject(json);
        List<Object> raw = list(m, "results");
        if (raw == null) throw new JsonFormatException("results가 없다");
        List<EventResult> out = new ArrayList<EventResult>(raw.size());
        for (Object o : raw) {
            Map<String, Object> e = asObject(o, "results[]");
            out.add(new EventResult(requireString(e, "eventId"), requireString(e, "status"),
                    string(e, "reasonCode"), string(e, "qualification")));
        }
        return out;
    }

    static AccountInfo account(String json) {
        Map<String, Object> m = rootObject(json);
        return new AccountInfo(requireString(m, "userId"), requireString(m, "accessToken"));
    }

    /** 오류 본문을 읽는다. 어떤 이유로든 읽을 수 없으면 코드와 sessionId는 null이다. */
    @SuppressWarnings("unchecked")
    static ErrorInfo errorInfo(String json) {
        try {
            Object root = JsonReader.parse(json);
            if (!(root instanceof Map)) return new ErrorInfo(null, null);
            Object err = ((Map<String, Object>) root).get("error");
            if (!(err instanceof Map)) return new ErrorInfo(null, null);
            Map<String, Object> e = (Map<String, Object>) err;
            String code = e.get("code") instanceof String ? (String) e.get("code") : null;
            String sessionId = null;
            if (e.get("details") instanceof Map) {
                Object id = ((Map<String, Object>) e.get("details")).get("sessionId");
                if (id instanceof String) sessionId = (String) id;
            }
            return new ErrorInfo(code, sessionId);
        } catch (RuntimeException unreadable) {
            return new ErrorInfo(null, null);
        }
    }

    private static RewardDto reward(Map<String, Object> m) {
        if (m == null) return null;
        RewardDto d = new RewardDto();
        Map<String, Object> mon = object(m, "monster");
        if (mon != null) {
            RewardDto.Monster monster = new RewardDto.Monster();
            monster.instanceId = string(mon, "instanceId");
            monster.speciesId = string(mon, "speciesId");
            monster.grade = string(mon, "grade");
            monster.element = string(mon, "element");
            monster.isNew = bool(mon, "isNew");
            d.monster = monster;
        }
        List<Object> grants = list(m, "grants");
        if (grants != null) {
            d.grants = new ArrayList<RewardDto.Grant>(grants.size());
            for (Object o : grants) {
                Map<String, Object> g = asObject(o, "grants[]");
                RewardDto.Grant grant = new RewardDto.Grant();
                grant.type = string(g, "type");
                grant.amountUnits = longValue(g, "amountUnits");
                d.grants.add(grant);
            }
        }
        d.cooldownUntil = string(m, "cooldownUntil");
        return d;
    }

    private static SensorBindingDto sensorBinding(Map<String, Object> m) {
        if (m == null) return null;
        SensorBindingDto d = new SensorBindingDto();
        d.labId = string(m, "labId");
        d.bleName = string(m, "bleName");
        d.packetType = string(m, "packetType");
        d.latitude = doubleValue(m, "latitude");
        d.longitude = doubleValue(m, "longitude");
        return d;
    }

    private static SettingsDto settings(Map<String, Object> m) {
        if (m == null) return null;
        SettingsDto d = new SettingsDto();
        d.version = string(m, "version");
        d.ruleVersion = string(m, "ruleVersion");
        d.gpsDeadlineMs = longValue(m, "gpsDeadlineMs");
        d.activeLimitMs = longValue(m, "activeLimitMs");
        d.submissionGraceMs = longValue(m, "submissionGraceMs");
        d.startRadiusMeters = intValue(m, "startRadiusMeters");
        d.startAccuracyMeters = intValue(m, "startAccuracyMeters");
        d.maxFixAgeMs = longValue(m, "maxFixAgeMs");
        d.minScanMs = longValue(m, "minScanMs");
        d.initialHp = intValue(m, "initialHp");
        d.pickaxeLevel = intValue(m, "pickaxeLevel");
        d.miningDamageUnitsPerMs = intValue(m, "miningDamageUnitsPerMs");
        // 키가 없으면 null로 남는다. FieldSessionEngine.start()가 null이면 "settings 누락"으로 거절한다.
        d.minBleAnimationIntervalMs = longValue(m, "minBleAnimationIntervalMs");
        return d;
    }

    private static List<ResearchUploadDto> researchUploads(List<Object> raw) {
        if (raw == null) return null;
        List<ResearchUploadDto> out = new ArrayList<ResearchUploadDto>(raw.size());
        for (Object o : raw) {
            Map<String, Object> m = asObject(o, "researchUploads[]");
            Long revision = longValue(m, "statusRevision");
            out.add(new ResearchUploadDto(string(m, "clientUploadId"), string(m, "measurementId"),
                    string(m, "measuredAt"), revision == null ? 0L : revision.longValue(),
                    string(m, "status"), string(m, "reportedAt"), string(m, "recordId")));
        }
        return out;
    }

    static ResearchUploadDto currentResearchUpload(String json) {
        Map<String, Object> upload = asObject(rootObject(json).get("currentResearchUpload"), "currentResearchUpload");
        Long revision = longValue(upload, "statusRevision");
        if (revision == null || revision < 0) throw new JsonFormatException("Invalid Research status revision");
        return new ResearchUploadDto(requireString(upload, "clientUploadId"), requireString(upload, "measurementId"),
                requireString(upload, "measuredAt"), revision, requireString(upload, "status"),
                requireString(upload, "reportedAt"), string(upload, "recordId"));
    }

    // ------------------------------------------------------------------ 값 꺼내기

    @SuppressWarnings("unchecked")
    private static Map<String, Object> rootObject(String json) {
        Object root = JsonReader.parse(json);
        if (!(root instanceof Map)) throw new JsonFormatException("최상위가 객체가 아니다");
        return (Map<String, Object>) root;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asObject(Object o, String name) {
        if (!(o instanceof Map)) throw new JsonFormatException(name + "가 객체가 아니다");
        return (Map<String, Object>) o;
    }

    private static Map<String, Object> object(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        return asObject(v, key);
    }

    @SuppressWarnings("unchecked")
    private static List<Object> list(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        if (!(v instanceof List)) throw new JsonFormatException(key + "가 배열이 아니다");
        return (List<Object>) v;
    }

    private static String string(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        if (!(v instanceof String)) throw new JsonFormatException(key + "가 문자열이 아니다");
        return (String) v;
    }

    private static String requireString(Map<String, Object> m, String key) {
        String v = string(m, key);
        if (v == null) throw new JsonFormatException(key + "가 없다");
        return v;
    }

    private static Boolean bool(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        if (!(v instanceof Boolean)) throw new JsonFormatException(key + "가 true/false가 아니다");
        return (Boolean) v;
    }

    private static Long longValue(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        if (v instanceof Long) return (Long) v;
        if (v instanceof Double) {
            double d = (Double) v;
            if (d == Math.rint(d) && Math.abs(d) < 9.0e15) return Long.valueOf((long) d);
        }
        throw new JsonFormatException(key + "가 정수가 아니다");
    }

    private static Integer intValue(Map<String, Object> m, String key) {
        Long v = longValue(m, key);
        if (v == null) return null;
        if (v.longValue() < Integer.MIN_VALUE || v.longValue() > Integer.MAX_VALUE) {
            throw new JsonFormatException(key + "가 int 범위를 넘는다");
        }
        return Integer.valueOf(v.intValue());
    }

    private static Double doubleValue(Map<String, Object> m, String key) {
        Object v = m.get(key);
        if (v == null) return null;
        if (v instanceof Double) return (Double) v;
        if (v instanceof Long) return Double.valueOf(((Long) v).doubleValue());
        throw new JsonFormatException(key + "가 수가 아니다");
    }
}
