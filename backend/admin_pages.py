"""Server-rendered views for protected sensor, session and audit data."""

import json
from html import escape
from urllib.parse import quote, urlencode

from fastapi.responses import HTMLResponse

from admin_auth import PRIVATE_HEADERS

OPEN_STATES = {"GPS_PENDING", "ACTIVE", "SUBMISSION_GRACE"}
OPERATIONS = {
    "GENERAL": "운영 재개 · 분석 재평가",
    "INSPECTION_PENDING": "점검 대기",
    "UNAVAILABLE": "참여 불가",
}


def show(value):
    return escape(str(value)) if value is not None and value != "" else "미확인"


def pages_link(path, label):
    return f'<a href="{escape(path, quote=True)}">{escape(label)}</a>'


def hidden(name, value):
    return f'<input type="hidden" name="{name}" value="{escape(str(value), quote=True)}">'


def frame(title, contents, *, status=200):
    return HTMLResponse(f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>{escape(title)} · SenseLoop</title><style>
        body {{font:1rem system-ui,sans-serif;max-width:72rem;margin:2rem auto;padding:0 1rem;color:#173630;background:#f1f6f3}}
        nav,section,form {{margin-block:1rem}} th,td {{text-align:left;padding:.65rem;border-bottom:1px solid #cfdfd5}}
        table {{border-collapse:collapse;width:100%;background:white}} a {{color:#075f4b}}
        label {{display:block;margin:.6rem 0}} textarea,select,button {{font:inherit}} pre {{overflow:auto}}
        .table-wrap {{overflow:auto}} .detail {{background:white;padding:1rem;margin-block:1rem}}
        .measurement-chart svg,.coverage-strip {{width:100%;max-height:20rem}}
        .coverage-confirmed,.chart-point {{fill:#18756b}} .coverage-unknown {{fill:#dce5e0}}
        .chart-grid,.chart-axis {{stroke:#a4b9ad;fill:none}}
        </style></head><body><nav>{pages_link("/admin/sensors", "센서 목록")}</nav>
        <h1>{escape(title)}</h1>{contents}</body></html>""",
        status_code=status,
        headers={**PRIVATE_HEADERS, "Vary": "Accept",
                 "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"})


def table(headers, rows):
    heading = "".join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    cells = "".join("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows)
    if not cells:
        cells = f'<tr><td colspan="{len(headers)}">기록 없음</td></tr>'
    return f'<div class="table-wrap"><table><thead><tr>{heading}</tr></thead><tbody>{cells}</tbody></table></div>'


def next_page(path, cursor, params):
    if cursor is None:
        return ""
    query = urlencode({**{key: value for key, value in params.items() if value is not None}, "cursor": cursor})
    return f'<p>{pages_link(path + "?" + query, "다음 기록")}</p>'


def form(path, fields, body, submit):
    inputs = "".join(hidden(name, value) for name, value in fields.items())
    return (f'<form method="post" action="{escape(path, quote=True)}">{inputs}{body}'
            f'<button type="submit">{escape(submit)}</button></form>')


REASON = '<label>변경 사유 <textarea name="reason" maxlength="1000" required></textarea></label>'


def sensor_detail(item, csrf, request_id, history):
    sensor = item["sensorId"]
    base = "/admin/sensors/" + quote(sensor, safe="")
    nav = " · ".join((pages_link(base + "/verifications", "현장 검증 이력"),
                      pages_link(base + "/state-history", "상태 변경 이력"),
                      pages_link(item["startHistoryUrl"], "미션 시작 이력"),
                      pages_link("/admin/audit/temperature", "온도 기준 판정 이력"),
                      pages_link(base + "#operations", "운영 변경")))
    status = table(("분석 상태", "필요도", "운영 상태", "최근 map 확인", "map 조회 상태", "최근 Direct 확인"),
                   [[show(item["sensorState"]), show(item["needLevel"]), show(item["operationState"]),
                     show(item["lastMapSyncAt"]),
                     show(item["mapSync"]["error"] or item["mapSync"]["status"]), show(item["lastHistorySyncAt"])]])
    rows = [[show(r["code"]), show(r["mode"]), show(r["metric"]), show(r["actualValue"]),
             show(r["thresholdValue"]), show(r["lastConfirmedAt"])] for r in item["activeReasons"]]
    reasons = table(("활성 사유", "경로", "항목", "확인값", "기준값", "마지막 확인"), rows)
    location = {"AVAILABLE": "확인", "MISSING": "응답 누락", "INVALID": "유효 좌표 없음",
                "CONFLICT": "Direct와 Mobile 좌표 불일치"}[item["mapSync"]["coordinateStatus"]]
    coordinates = table(("버전", "사용 범위", "출처", "상태", "위도", "경도", "확인 시각"),
                        [[show(row[key]) for key in ("coordinateVersion", "purpose", "source", "coordinateStatus",
                                                    "latitude", "longitude", "effectiveAt")]
                         for row in item["coordinateHistory"]])
    map_values = table(("경로", "설치 위도", "설치 경도", "측정 시각", "온도", "가스", "캐시 출처"), (
        [show(mode.upper()), show(row["raw"]["latitude"]), show(row["raw"]["longitude"]),
         show(row["measuredAt"]), show(row["raw"]["temperature"]), show(row["raw"]["co2"]),
         "최신 성공 응답" if row["presentInLatestSuccess"] and item["mapSync"]["latestAvailable"] else "보존된 캐시"]
        for mode, row in item["researchMapByMode"].items() if row is not None
    ))
    options = '<option value="" selected disabled>적용할 상태 선택</option>'
    options += "".join(f'<option value="{code}">{escape(label)}</option>' for code, label in OPERATIONS.items())
    body = (f'<label>운영 상태 <select name="operationState" required>{options}</select></label>'
            '<label><input type="checkbox" name="safetyRestrictionActive" value="true"> '
            '안전 제한 적용 · 미저장 점유 세션 취소</label>' + REASON)
    controls = form(base + "/operations/form",
                    {"requestId": request_id, "csrfToken": csrf, "expectedVersion": item["operationVersion"]},
                    body, "운영 변경 확정")
    return frame(sensor + " 센서 상세",
                 f'<nav>{nav}</nav>{status}<h2>분석 근거</h2>{reasons}'
                 f'<h2>연구실 map 값</h2><p>최근 성공 응답의 설치 좌표 · {location}</p>{map_values}'
                 f'<h2>설치 좌표 변경 이력</h2>{coordinates}{history}'
                 f'<section id="operations"><h2>운영 변경</h2>{controls}</section>')


def verification_list(sensor, page, params):
    base = "/admin/sensors/" + quote(sensor, safe="")
    rows = ([pages_link(item["detailUrl"], item["sessionId"]), show(item["userPseudonym"]),
             show(item["status"]), show(item["startedAt"]), show(item["completedAt"])]
            for item in page["items"])
    return frame(sensor + " 현장 검증 이력",
                 f'<p>{pages_link(base, "센서 상세")}</p>'
                 + table(("원세션", "사용자 가명", "결과", "시작", "최종 완료"), rows)
                 + next_page(base + "/verifications", page["nextCursor"], params))


def history_list(sensor, page, params):
    base = "/admin/sensors/" + quote(sensor, safe="")
    rows = ([show(item["changedAt"]), show(item["previousSensorState"]), show(item["currentSensorState"]),
             show(item["previousOperationState"]), show(item["currentOperationState"]),
             show(item["changeReason"]), show(", ".join(item["evidenceRefs"])),
             "보존" if item["rawAvailable"] else "미확인"]
            for item in page["items"])
    return frame(sensor + " 상태 변경 이력",
                 f'<p>{pages_link(base, "센서 상세")}</p>'
                 + table(("변경 시각", "이전 상태", "현재 상태", "이전 운영", "현재 운영", "사유", "근거", "원본"), rows)
                 + next_page(base + "/state-history", page["nextCursor"], params))


def attempt_detail(item, csrf, request_id):
    path = "/admin/attempts/" + quote(item["sessionId"], safe="")
    controls = ""
    if item["status"] in OPEN_STATES:
        controls = form(path + "/safety-cancel/form", {"requestId": request_id, "csrfToken": csrf},
                        REASON, "안전 취소 확정")
    warning = ""
    if item.get("ghostConflictCount"):
        outcome = "이미 지급한 보상은 유지됩니다." if item["status"] == "COMPLETED" else "보상 지급을 차단했습니다."
        warning = (f'<p role="alert"><strong>GHOST 판정과 상충하는 관측 {item["ghostConflictCount"]}건</strong> '
                   f'{outcome} 아래 관측 기록에서 실제 관측 시각과 서버 수신 시각을 확인하세요.</p>')
    evidence = escape(json.dumps(item, ensure_ascii=False, indent=2))
    sensor = "/admin/sensors/" + quote(item["sensorId"], safe="")
    return frame("현장 검증 상세", f'<p>{pages_link(sensor, item["sensorId"])}</p>'
                 f'<p>상태 {show(item["status"])} · 최종 완료 {show(item["completedAt"])}</p>'
                 f'{warning}{controls}<details open><summary>검증·보상 근거</summary><pre>{evidence}</pre></details>')
