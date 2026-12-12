"""Read-only mission audit details for the already protected Admin sensor view.

Render only explicitly selected fields. Never export raw snapshots, coordinates,
tokens, packet bodies or the hidden start-time grade.
"""
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape

from direct_history_pipeline import KST
from sensor_read_model import has_table

RECENT_MISSIONS = 10
RECENT_OBSERVATIONS = 20
MISSING = "미기록"
UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
QUALIFICATIONS = {
    "ACTIVE_QUALIFIED": "ACTIVE 적격",
    "SESSION_ONLY": "세션 전용 (분석 회복 근거 제외)",
    "PRE_ACTIVE_GHOST_EXCLUSION": "GPS_PENDING GHOST 제외 전용",
    "UNQUALIFIED": "미적격",
}
OUTCOMES = {"OBSERVED_COMPLETE": "관측 완료", "NEGATIVE_COMPLETE": "엄격 미수신 완료"}
UPLOAD_STATES = {"NOT_ATTEMPTED", "PENDING", "SUCCEEDED", "FAILED", "UNKNOWN"}
GRANT_NAMES = {"COLLECTION_SUCCESS": "수집 성공", "FIELD_GAP": "현장 공백 해소"}


def object_value(value):
    return value if isinstance(value, dict) else {}


def object_json(value):
    try:
        return object_value(json.loads(value)) if isinstance(value, str) else {}
    except (ValueError, RecursionError):
        return {}


def text(value, empty=MISSING):
    # Limit untrusted scalar text, never render a dict/list or raw payload.
    return escape(value[:160]) if isinstance(value, str) and value else escape(empty)


def aware_time(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.utcoffset() is not None:
                return parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def local_stamp(value):
    parsed = aware_time(value)
    if parsed is not None:
        try:
            return parsed.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S.%f")
        except OverflowError:
            pass
    return MISSING


def observed_microseconds(value):
    """Exact UTC integer sort key, not SQLite julianday or floating timestamp."""
    parsed = aware_time(value)
    return (parsed - UTC_EPOCH) // timedelta(microseconds=1) if parsed is not None else None


def numeric(value, unit=""):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return MISSING
    if isinstance(value, float) and not math.isfinite(value):
        return MISSING
    return escape(str(value)) + unit


def flag(value):
    return "예" if value is True else "아니오" if value is False else MISSING


def pseudonym(user):
    if not isinstance(user, str) or not user:
        return MISSING
    # Stable scoped pseudonym, not a claim of anonymity.
    return "U-" + sha256(("SenseLoop.admin-user.v1:" + user).encode()).hexdigest()[:12]


def dl(items):
    return "<dl>" + "".join(f"<dt>{escape(label)}</dt><dd>{value}</dd>" for label, value in items) + "</dl>"


def column_names(db, table):
    # Only called with static internal table names.
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def observation_detail(db, session_id):
    required = {"session_id", "event_id", "payload", "qualification", "reason"}
    if not has_table(db, "observations") or not required <= column_names(db, "observations"):
        return "<p>사건 A · 관측 저장 구조 미확인</p>"
    counts = Counter()
    for qualification, reason, count in db.execute(
        """SELECT qualification,reason,COUNT(*) FROM observations
           WHERE session_id=? GROUP BY qualification,reason""", (session_id,),
    ):
        key = "서버 제외" if reason is not None else QUALIFICATIONS.get(qualification, "자격 미확인")
        counts[key] += count
    total = sum(counts.values())
    summary = " · ".join(f"{escape(key)} {count}건" for key, count in sorted(counts.items())) or "저장된 관측 없음"
    audited = has_table(db, "observation_audit")
    note = ("서버 시각이 없는 과거 관측은 미기록으로 표시합니다." if audited
            else "개별 관측의 서버 수신·영속 저장 시각은 현재 미기록입니다.")
    html = [
        "<h4>사건 A · 개별 BLE 관측</h4>",
        f"<p>저장된 관측 {total}건 · {summary}</p>",
        f'<p class="muted">재전송은 한 건으로 집계합니다. {note} 측정 시각과 파싱 여부는 단말 제출값입니다.</p>',
    ]
    if not total:
        return "".join(html)
    rows = []
    compacted = {row[0] for row in db.execute(
        "SELECT event_id FROM observation_raw_retention WHERE session_id=?", (session_id,),
    )} if has_table(db, "observation_raw_retention") else set()
    # Register only on this connection; does not write schema or persisted data.
    # Invalid/unconfirmed times yield SQL NULL, which sorts last in DESC order.
    db.create_function("senseloop_admin_observed_us", 1, observed_microseconds, deterministic=True)
    fields_sql = "a.received_at,a.stored_at,a.verified_at,a.ghost_conflict" if audited else "NULL,NULL,NULL,NULL"
    join_sql = "LEFT JOIN observation_audit a USING(session_id,event_id)" if audited else ""
    if audited:
        for conflict, count in db.execute("""SELECT ghost_conflict,count(*) FROM observation_audit
                WHERE session_id=? AND ghost_conflict IS NOT NULL GROUP BY ghost_conflict""", (session_id,)):
            action = "기존 보상 유지" if conflict == "AFTER_REWARD" else "지급 차단"
            html.append(f"<p><strong>GHOST 판정과 상충하는 관측 {count}건 · {action}</strong></p>")
    for event_id, payload, qualification, reason, received, stored, verified, conflict in db.execute(
        f"""SELECT event_id,payload,qualification,reason,{fields_sql} FROM observations {join_sql} WHERE session_id=?
           ORDER BY senseloop_admin_observed_us(CASE WHEN json_valid(payload) THEN json_extract(payload,'$.observedAt') END)
                    DESC, event_id ASC LIMIT ?""", (session_id, RECENT_OBSERVATIONS),
    ):
        event = object_json(payload)
        label = "서버 제외" if reason is not None else QUALIFICATIONS.get(qualification, "자격 미확인")
        fields = (
            text(event_id), local_stamp(event.get("observedAt")), local_stamp(event.get("measuredAt")),
            text(event.get("phase")), escape(label), text(reason, "—"),
            local_stamp(received), local_stamp(stored), local_stamp(verified),
            {"BEFORE_REWARD": "지급 전", "AFTER_REWARD": "지급 후"}.get(conflict, "—"),
            flag(event.get("targetObserved")), flag(event.get("packetParsed")),
            numeric(event.get("distanceMeters"), " m"), numeric(event.get("accuracyMeters"), " m"),
            "보존 만료" if event_id in compacted else "보존",
        )
        rows.append("<tr>" + "".join(f"<td>{item}</td>" for item in fields) + "</tr>")
    headings = ("이벤트", "관측 시각(KST)", "제출 측정 시각(KST)", "단말 단계", "서버 자격", "서버 제외 사유",
                "서버 수신(KST)", "서버 저장(KST)", "서버 검증(KST)", "GHOST 모순",
                "대상 관측 주장", "파싱 주장", "거리 주장", "정확도 주장", "Raw")
    html.append(f"<p>최근 {len(rows)}건 / 전체 {total}건 (관측 시각 기준, 최대 {RECENT_OBSERVATIONS}건)</p>")
    html.append('<div class="table-wrap"><table><thead><tr>' +
                "".join(f'<th scope="col">{escape(title)}</th>' for title in headings)
                + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")
    return "".join(html)


def reward_detail(state, completion):
    if state != "COMPLETED":
        return "미확정 · 보상 미표시"
    reward = object_value(completion.get("reward"))
    if not reward:
        return "최종 보상 자료 미기록"
    monster = object_value(reward.get("monster"))
    result = [f"확정 몬스터: {text(monster.get('grade'))} · {text(monster.get('element'))}"]
    grants = reward.get("grants")
    if isinstance(grants, list):
        if not grants:
            result.append("추가 지급 없음 (저장된 지급 목록 0건)")
        for item in grants:
            grant = object_value(item)
            kind = grant.get("type")
            if isinstance(kind, str) and kind in GRANT_NAMES:
                amount = grant.get("amountUnits")
                result.append(f"{GRANT_NAMES[kind]}: {numeric(amount, ' 내부 단위')}")
            else:
                result.append("기타 지급 유형 · 세부 미확인")
    else:
        result.append("추가 지급 목록 미기록")
    result.append("쿨타임 종료(KST): " + local_stamp(reward.get("cooldownUntil")))
    return "<small>" + "</small><small>".join(result) + "</small>"


def upload_detail(submission):
    uploads = submission.get("researchUploads")
    if not isinstance(uploads, list):
        return MISSING
    counts = Counter()
    for item in uploads:
        status = object_value(item).get("status")
        counts[status if isinstance(status, str) and status in UPLOAD_STATES else "OTHER/UNKNOWN"] += 1
    return " · ".join(f"{escape(key)} {value}건" for key, value in sorted(counts.items())) or "제출 목록 0건"


def mission_detail(db, row):
    session_id, state, reason, started_at, encoded, user, core, gps_deadline, gps_at, active_deadline, submission_deadline, gps_encoded = row
    snapshot = object_json(encoded)
    completion = object_value(snapshot.get("completion"))
    receipt = object_value(snapshot.get("completionReceipt"))
    submission = object_value(completion.get("submission"))
    gps = object_json(gps_encoded)
    settings = object_value(snapshot.get("settings"))
    claim = submission.get("outcomeClaim")
    claim_label = OUTCOMES.get(claim, MISSING) if isinstance(claim, str) else MISSING
    verified = local_stamp(completion.get("verifiedAt"))
    completed = local_stamp(completion.get("completedAt")) if state == "COMPLETED" else MISSING
    result = "최종 완료 미확정"
    if state == "COMPLETED" and completed != MISSING:
        result = "서버 최종 완료 · " + (claim_label if verified != MISSING and claim_label != MISSING
                                      else "완료 유형 확인 불가")
    items = [
        ("사용자 가명", pseudonym(user)), ("저장된 세션 상태", text(state)),
        ("상태 사유 코드", text(reason, "—")), ("시작 시각", local_stamp(started_at)),
        ("원세션 Core / 게임 규칙", text(core) + " / " + text(settings.get("ruleVersion"))),
        ("GPS 기한", local_stamp(gps_deadline)),
        ("GPS 서버 승인", local_stamp(gps_at) if gps_at else "승인 기록 없음"),
        ("GPS 측정 시각(단말)", local_stamp(gps.get("measuredAt"))),
        ("GPS 정확도 / Fix age(단말)", numeric(gps.get("accuracyMeters"), " m") + " / " + numeric(gps.get("fixAgeMs"), " ms")),
        ("GPS 시작 거리 / 정확도 기준(원세션)", numeric(settings.get("startRadiusMeters"), " m") + " / " + numeric(settings.get("startAccuracyMeters"), " m")),
        ("ACTIVE 기한", local_stamp(active_deadline)),
        ("제출 유예 기한", local_stamp(submission_deadline)),
        ("완료 사건 B · 최초 서버 수신", local_stamp(completion.get("receivedAt", receipt.get("receivedAt")))),
        ("완료 사건 B · 영속 저장 기록", local_stamp(completion.get("storedAt"))),
        ("완료 사건 B · 검증 완료 기록", verified),
        ("완료 사건 B · 최종 보상 확정", completed),
        ("관측 근거 복구 기한", local_stamp(completion.get("reconciliationDeadlineAt"))),
        ("단말 완료 주장", claim_label),
        ("서버 최종 결과", result),
        ("일반 유효 스캔 기준(원세션)", numeric(settings.get("minScanMs"), " ms")),
        ("일반 유효 스캔 누적(제출)", numeric(submission.get("totalValidScanMs"), " ms")),
        ("엄격 미수신 누적(제출)", numeric(submission.get("qualifiedNegativeScanMs"), " ms")),
        ("채굴 활동 누적(제출)", numeric(submission.get("miningActiveMs"), " ms")),
        ("GPS 유효 구간 수(제출)", str(len(submission["gpsIntervals"])) if isinstance(submission.get("gpsIntervals"), list) else MISSING),
        ("단말 조건 충족 / 근거 저장 오프셋", numeric(submission.get("conditionMetOffsetMs"), " ms") + " / " + numeric(submission.get("evidencePersistedOffsetMs"), " ms")),
        ("Research 업로드 상태(완료 제출 당시)", upload_detail(submission)),
        ("보상 확정 기록", reward_detail(state, completion)),
    ]
    return (
        f'<details class="detail"><summary>{text(session_id)} · {text(state)}</summary>'
        + dl(items) + observation_detail(db, session_id) + "</details>"
    )


def render_field_mission_details(db, sensor):
    """Append details without replacing existing mission/audit summary fields."""
    if not has_table(db, "attempts"):
        return ""
    columns = column_names(db, "attempts")
    required = {"session_id", "status", "reason", "started_at", "snapshot", "sensor_id"}
    if not required <= columns:
        return ""
    optional = ("user_id", "core_version", "gps_deadline", "gps_at", "active_deadline",
                "submission_deadline", "gps_request")
    projection = ", ".join(name if name in columns else "NULL" for name in optional)
    missions = db.execute(
        f"""SELECT session_id,status,reason,started_at,snapshot,{projection}
            FROM attempts WHERE sensor_id=? ORDER BY started_at DESC,session_id LIMIT ?""",
        (sensor, RECENT_MISSIONS),
    ).fetchall()
    if not missions:
        return ""
    return (
        '<section class="detail" aria-label="현장 검증 상세"><h2>현장 검증 상세 (최근 10세션)</h2>'
        '<p class="muted">시각은 KST입니다. 저장된 서버 상태를 읽기만 하며 기한 경과나 제출 주장만으로 세션 상태·보상·현장 공백을 변경하지 않습니다. 미저장 요청·재시도 충돌·개별 관측 저장 시각은 추정하지 않습니다.</p>'
        '<p class="muted">Research 업로드는 단말이 완료 제출에 포함한 기록이며 SenseLoop 최종 완료와 독립입니다.</p>'
        + "".join(mission_detail(db, row) for row in missions) + "</section>"
    )
