"""Authenticated, read-only sensor dashboard for the existing FastAPI app."""

import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from string import Template
from typing import Callable, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from admin_auth import AdminError, authenticated_session
from admin_measurement_history import render_measurement_history
from admin_field_missions import render_field_mission_details
from admin_quality_view import reason_label, render_quality_detail
from analysis_policy import SETTINGS, AnalysisPolicyMismatch
from analysis_snapshot import CHECKPOINT_ERRORS, configured_max_sync_lag, evaluate_sensor, read_analysis_inputs
from measurement_quality_store import read_recent_quality_transitions
from direct_history_pipeline import KST
from sensor_measurement_history import read_direct_measurement_history, read_measurement_history
from sensor_analysis.history import canonical_sensor
from sensor_read_model import (
    ANALYSIS_RULE_VERSION, DirectSnapshot, has_table,
)

from admin_reason_history import parse_history_query, render_admin_reason_history

basic = HTTPBasic(auto_error=False, realm="SenseLoop Admin")
template = Template(Path(__file__).with_name("admin_sensors.html").read_text(encoding="utf-8"))
LEVEL_NAMES = {"LOW": "낮음", "MEDIUM": "중간", "HIGH": "높음", None: "미산출"}
STATE_NAMES = {"NORMAL": "정상", "CAUTION": "주의", "INSPECTION_CANDIDATE": "점검 후보", "PENDING": "판정 보류"}
def threshold_label(seconds):
    if seconds % 3600 == 0:
        return f"{seconds // 3600}시간"
    if seconds % 60 == 0:
        return f"{seconds // 60}분"
    return f"{seconds}초"


REASON_NAMES = {
    "DIRECT_DELAYED": f"Direct 지연 · {threshold_label(SETTINGS.direct_delayed_seconds)} 이상",
    "DIRECT_STALE": f"Direct 장시간 미갱신 · {threshold_label(SETTINGS.direct_stale_seconds)} 이상",
    "BLE_NO_OBSERVATION_SINGLE": "적격 BLE 미수신",
    "BLE_NO_OBSERVATION_REPEATED": "독립 반복 BLE 미수신",
    "BLE_DATA_STALE": f"BLE 측정 노후 · 관측 당시 {threshold_label(SETTINGS.ble_stale_seconds)} 이상",
    "HISTORY_NOT_CHECKED": "아직 수집 확인 이력 없음",
    "HISTORY_CONNECTION_FAILED": "연구실 연결 실패",
    "HISTORY_DEFERRED": "공통 수집 대기로 최신 조회 보류",
    "HISTORY_SYNC_DELAYED": "자료 확인 지연",
    "INVALID_HISTORY_RESPONSE": "연구실 응답 형식 오류",
}


def require_admin(credentials: HTTPBasicCredentials | None = Depends(basic)) -> None:
    username = os.environ.get("ADMIN_ID")
    password = os.environ.get("ADMIN_PASSWORD")
    if not username or not password:
        raise HTTPException(503, "관리자 인증 설정이 필요합니다.")
    if credentials is not None:
        user_ok = secrets.compare_digest(credentials.username.encode(), username.encode())
        password_ok = secrets.compare_digest(credentials.password.encode(), password.encode())
        if user_ok and password_ok:
            return
    raise HTTPException(401, "관리자 인증이 필요합니다.", {"WWW-Authenticate": 'Basic realm="SenseLoop Admin"'})


def display_time(stamp: datetime | None, empty: str = "미확인") -> str:
    return stamp.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S") if stamp else empty


def display_reason(reason: str) -> str:
    return escape(REASON_NAMES.get(reason, reason))


# Display-only choices: do not change sensor analysis or game scores.
NEED_OPTIONS = {"ALL": "전체", "HIGH": "높음", "MEDIUM": "중간", "LOW": "낮음", "UNKNOWN": "미산출"}
STATE_OPTIONS = {"ALL": "전체", **STATE_NAMES}
REASON_OPTIONS = {
    "ALL": "전체",
    **{code: REASON_NAMES[code] for code in (
        "DIRECT_DELAYED", "DIRECT_STALE", "BLE_NO_OBSERVATION_SINGLE",
        "BLE_NO_OBSERVATION_REPEATED", "BLE_DATA_STALE",
    )},
    "MEASUREMENT_ERROR": "일시 측정 오류 (모든 경로)",
    "PERSISTENT_MEASUREMENT_ERROR": "지속 측정 오류 (모든 경로)",
    "TIMESTAMP_ERROR": "측정 시각 오류 (모든 경로)",
}
DIRECT_SYNC_OPTIONS = {
    "ALL": "전체", "VALID": "유효 측정 확인", "EMPTY": "조회 완료 · 해당 구간 유효 이력 없음",
    "UNAVAILABLE": "연결 실패·자료 확인 지연 등", "NOT_CHECKED": "수집 확인 이력 없음",
}
GAP_OPTIONS = {
    "ALL": "전체", "UNDER_48H": "48시간 미만", "AT_LEAST_48H": "48시간 이상",
    "NO_HISTORY": "완료 이력 없음",
}
SORT_OPTIONS = {
    "sensor": "센서 번호 오름차순", "need": "재확인 필요도 높은 순",
    "direct_oldest": "마지막 Direct 오래된 순",
    "direct_newest": "마지막 Direct 최신 순", "gap_longest": "현장 공백 긴 순",
}
NEED_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, None: 3}
FIELD_GAP_THRESHOLD_MS = 48 * 60 * 60 * 1000


@dataclass(frozen=True)
class SensorListRow:
    sensor: str
    state: str
    level: str | None
    active_reasons: frozenset[str]
    direct: DirectSnapshot
    field_gap_ms: int | None
    html: str

    @property
    def direct_sync(self) -> str:
        if self.direct.latest_available:
            return "VALID" if self.direct.window_has_measurement else "EMPTY"
        return "NOT_CHECKED" if self.direct.unavailable_reason == "HISTORY_NOT_CHECKED" else "UNAVAILABLE"

    @property
    def gap(self) -> str:
        if self.field_gap_ms is None:
            return "NO_HISTORY"
        return "AT_LEAST_48H" if self.field_gap_ms >= FIELD_GAP_THRESHOLD_MS else "UNDER_48H"


def matches_filters(row: SensorListRow, *, need: str, state: str,
                    reason: str, direct_sync: str, gap: str) -> bool:
    return (
        need in ("ALL", row.level or "UNKNOWN")
        and state in ("ALL", row.state)
        and (reason == "ALL" or reason in row.active_reasons)
        and direct_sync in ("ALL", row.direct_sync)
        and gap in ("ALL", row.gap)
    )


def sort_rows(rows: list[SensorListRow], sort: str) -> list[SensorListRow]:
    def key(row: SensorListRow):
        number = int(row.sensor.split()[-1])
        if sort == "need":
            return NEED_ORDER[row.level], number
        if sort in ("direct_oldest", "direct_newest"):
            stamp = row.direct.last_direct_at
            direction = 1 if sort == "direct_oldest" else -1
            return stamp is None, direction * stamp.timestamp() if stamp is not None else 0, number
        if sort == "gap_longest":
            gap = row.field_gap_ms
            return gap is None, -gap if gap is not None else 0, number
        return (number,)
    return sorted(rows, key=key)


def display_gap(gap_ms: int | None) -> str:
    if gap_ms is None:
        return "완료 이력 없음"
    hours, remaining = divmod(gap_ms // 1000, 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{hours}시간 {minutes}분 {seconds}초 경과"


def admin_link(query: dict[str, str], sensor: str | None = None) -> str:
    params = {**query, "sensor": sensor} if sensor is not None else query
    return "/admin/?" + escape(urlencode(params), quote=True)


def options_html(options: dict[str, str], selected: str) -> str:
    return "".join(
        f'<option value="{escape(key)}"{" selected" if key == selected else ""}>{escape(label)}</option>'
        for key, label in options.items()
    )


def recent_missions(db: sqlite3.Connection, sensor: str) -> str:
    if not has_table(db, "attempts"):
        return ""
    rows = []
    for session_id, state, reason, completed, grade, element in db.execute(
        """SELECT session_id, status, reason,
                  json_extract(snapshot, '$.completion.completedAt'),
                  json_extract(snapshot, '$.completion.reward.monster.grade'),
                  json_extract(snapshot, '$.completion.reward.monster.element')
           FROM attempts WHERE sensor_id=? ORDER BY started_at DESC, session_id LIMIT 10""",
        (sensor,),
    ):
        stamp = display_time(datetime.fromisoformat(completed)) if state == "COMPLETED" and completed else "—"
        monster = escape(f"{grade} · {element}") if state == "COMPLETED" and grade and element else "—"
        rows.append(
            f"<tr><td>{escape(session_id)}</td><td>{escape(state)}</td>"
            f"<td>{escape(reason or '—')}</td><td>{stamp}</td><td>{monster}</td></tr>"
        )
    if not rows:
        return ""
    return (
        '<section class="detail"><h2>최근 미션 이력</h2><div class="table-wrap"><table>'
        '<thead><tr><th scope="col">세션</th><th scope="col">세션 상태</th><th scope="col">사유</th>'
        '<th scope="col">최종 완료 (KST)</th><th scope="col">확정 몬스터</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></section>'
    )


def create_admin_router(database_path: Callable[[], Path]) -> APIRouter:
    router = APIRouter()

    def authenticate_dashboard(request: Request, credentials: HTTPBasicCredentials | None = Depends(basic)):
        if not os.environ.get("SENSELOOP_ADMIN_PASSWORD_HASH"):
            return require_admin(credentials)
        try:
            return authenticated_session(database_path, request)[0]
        except AdminError as exc:
            if exc.response.status_code not in (401, 403):
                raise
            raise HTTPException(303, headers={"Location": "/admin/login", "Cache-Control": "no-store"}) from None

    @router.get("/admin/", response_class=HTMLResponse, include_in_schema=False)
    def sensors(
        sensor: str | None = None,
        need: Literal["ALL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"] = "ALL",
        _: str | None = Depends(authenticate_dashboard),
        state: Literal["ALL", "NORMAL", "CAUTION", "INSPECTION_CANDIDATE", "PENDING"] = "ALL",
        reason: Literal[
            "ALL", "DIRECT_DELAYED", "DIRECT_STALE", "BLE_NO_OBSERVATION_SINGLE",
            "BLE_NO_OBSERVATION_REPEATED", "BLE_DATA_STALE", "MEASUREMENT_ERROR",
            "PERSISTENT_MEASUREMENT_ERROR", "TIMESTAMP_ERROR",
        ] = "ALL",
        direct_sync: Literal["ALL", "VALID", "EMPTY", "UNAVAILABLE", "NOT_CHECKED"] = "ALL",
        gap: Literal["ALL", "UNDER_48H", "AT_LEAST_48H", "NO_HISTORY"] = "ALL",
        sort: Literal["sensor", "need", "direct_oldest", "direct_newest", "gap_longest"] = "sensor",
        rh_days: Literal["7", "30", "90", "ALL"] = "7",
        rh_before_at: str | None = None,
        rh_before_id: int | None = None,
    ) -> HTMLResponse:
        selected = canonical_sensor(sensor)
        if sensor is not None and selected is None:
            raise HTTPException(404, "관리 대상 센서가 아닙니다.")

        try:
            reason_cursor = parse_history_query(rh_days, rh_before_at, rh_before_id)
        except ValueError:
            raise HTTPException(422, "이상 사유 이력 조회 조건을 확인해 주세요.") from None

        query = dict(need=need, state=state, reason=reason, direct_sync=direct_sync, gap=gap, sort=sort)
        filters = {key: value for key, value in query.items() if key != "sort"}
        try:
            max_sync_lag = configured_max_sync_lag()
        except (ValueError, OverflowError):
            raise HTTPException(503, "Direct 자료 확인 지연 설정을 확인해 주세요.") from None
        file = database_path()
        target = file.resolve().as_uri() + "?mode=ro" if file.is_file() else ":memory:"
        with closing(sqlite3.connect(target, uri=True)) as db:
            db.execute("BEGIN")
            # Establish the SQLite read snapshot before picking the view time,
            # so a concurrent checkpoint publish cannot be newer than it.
            db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            now = datetime.now(timezone.utc)
            try:
                direct, fields, quality = read_analysis_inputs(db, as_of=now, max_sync_lag=max_sync_lag)
            except AnalysisPolicyMismatch:
                raise HTTPException(503, "분석 설정 버전과 DB가 일치하지 않습니다. 운영 설정을 확인해 주세요.") from None
            quality_events = read_recent_quality_transitions(db, selected, as_of=now) if selected else ()
            selected_ble = fields[selected].ble_quality if selected else None
            if selected and fields[selected].ble_checkpoint_error:
                quality_events = tuple(entry for entry in quality_events if entry[0].scope.mode != "ble")
            if selected_ble is not None:
                report = selected_ble.report
                ble_events = tuple((event, report.rule_version) for event in reversed(report.transitions))
                quality_events = tuple(sorted(
                    (*quality_events, *ble_events), key=lambda entry: entry[0].at, reverse=True
                )[:20])
            missions = (recent_missions(db, selected) + render_field_mission_details(db, selected)
                        if selected else "")
            history = read_direct_measurement_history(db, selected, as_of=now) if selected else None
            mobile_history = (
                read_measurement_history(db, selected, mode="mobile", as_of=now) if selected else None
            )
            reason_history = render_admin_reason_history(
                db, selected, as_of=now, days=rh_days, cursor=reason_cursor, query=query,
            ) if selected else ""

        field_summary = next(iter(fields.values()))
        checkpoint_at = field_summary.ble_checkpoint_at
        checkpoint_error = field_summary.ble_checkpoint_error
        checkpoint_error_label = CHECKPOINT_ERRORS.get(checkpoint_error, "체크포인트 확인 필요")
        if checkpoint_error is not None:
            checkpoint_note = (
                f"현장 BLE 판정 보류 · {checkpoint_error_label} · 기존 기록 보존 · "
                "Direct/Mobile 및 미션 완료 자료는 별도 표시"
            )
        else:
            checkpoint_note = (
                f"현장 BLE 체크포인트 {display_time(checkpoint_at)} KST · 이후 관측은 다음 갱신 때 반영"
                if checkpoint_at is not None else "현장 BLE 체크포인트 생성 전 · 보존 원본 재생"
            )
        listed: list[SensorListRow] = []
        selected_detail = ""
        for sensor_id, status in direct.items():
            field = fields[sensor_id]
            assessment = evaluate_sensor(sensor_id, status, field, quality)
            quality_reasons = assessment.quality_reasons
            missing = [item.label for item in assessment.missing]
            state, level = assessment.state, assessment.need
            labels = [display_reason(reason) for reason in (status.reason, field.ble_reason, field.ble_data_reason) if reason]
            labels += [escape(reason_label(scope, reason.code)) for scope, reason in quality_reasons]
            reasons = " / ".join(labels) or (
                "현재 확인된 Research 활성 사유 없음" if field.ble_checkpoint_error else "확인된 활성 사유 없음"
            )
            if field.ble_checkpoint_error:
                reasons += " / 현장 BLE 판정 보류"
            ble_observed = ("판정 보류" if field.ble_checkpoint_error
                            else display_time(field.last_ble_observed_at))
            direct_sync = (
                display_reason(status.unavailable_reason or "HISTORY_NOT_CHECKED")
                if not status.latest_available
                else "유효 측정 확인" if status.window_has_measurement else "조회 완료 · 해당 구간 유효 이력 없음"
            )
            last_completed = display_time(field.last_completed_at, "미확인")
            gap_label = display_gap(field.field_gap_ms)
            if selected == sensor_id:
                ble = field.ble_measurement
                if field.ble_checkpoint_error:
                    ble_detail = "<dt>최근 BLE 측정 시각(시각 검증)</dt><dd>판정 보류 · 기존 근거 보존</dd>"
                elif ble is None:
                    ble_detail = "<dt>최근 BLE 측정 시각(시각 검증)</dt><dd>미확인</dd>"
                else:
                    age = f"{ble.age.total_seconds():.6f}".rstrip("0").rstrip(".")
                    ble_detail = (
                        f"<dt>최근 BLE 측정 시각(시각 검증) (KST)</dt><dd>{display_time(ble.measured_at)}</dd>"
                        f"<dt>해당 측정 관측 시각 (KST)</dt><dd>{display_time(ble.observed_at)}</dd>"
                        f"<dt>관측 당시 측정 경과</dt><dd>{age}초 · "
                        f"{'노후 · 새 측정 확보 필요' if ble.reason else '노후 기준 미충족'}</dd>"
                        f"<dt>현장 측정 근거</dt><dd>{escape(ble.session_id)} / {escape(ble.event_id)}"
                        f" · {escape(ble.packet_type)}</dd>"
                    )
                selected_detail = (
                    f'<section class="detail" aria-labelledby="detail-title">'
                    f'<h2 id="detail-title">{sensor_id} 판정 근거</h2><dl>'
                    f"<dt>현재 센서 상태</dt><dd>{STATE_NAMES[state]}</dd>"
                    f"<dt>현재 재확인 필요도</dt><dd>{LEVEL_NAMES[level]}</dd>"
                    f"<dt>운영 Gate</dt><dd>Backend 운영 정보 미연결 · 참여 가능 판단 아님</dd>"
                    f"<dt>활성 사유</dt><dd>{reasons}</dd>"
                    f"<dt>정보 부족</dt><dd>{escape(', '.join(missing))}</dd>"
                    f"<dt>마지막 Direct 수집 완료</dt><dd>{display_time(status.checked_at)}</dd>"
                    f"<dt>최신 Direct 수집 실패</dt><dd>{display_time(status.failed_at, '기록 없음')}</dd>"
                    f"<dt>현장 BLE 분석 방식</dt><dd>{escape(checkpoint_note)}</dd>"
                    f"<dt>최근 적격 BLE 관측 (사건 A)</dt><dd>{ble_observed}</dd>"
                    f"{ble_detail}"
                    f"<dt>마지막 미션 최종 완료 (사건 B)</dt><dd>{last_completed} · {gap_label}</dd>"
                    f"<dt>분석 규칙</dt><dd>{ANALYSIS_RULE_VERSION}</dd>"
                    f"</dl></section>"
                    + render_quality_detail(
                        sensor_id, quality, quality_events,
                        ble_references=field.ble_quality.references if field.ble_quality else None,
                        ble_checkpoint_error=checkpoint_error_label if field.ble_checkpoint_error else None,
                    )
                )
            active_reasons = frozenset(
                code for code in (status.reason, field.ble_reason, field.ble_data_reason,
                                  *(item.code for _, item in quality_reasons)) if code
            )
            row = SensorListRow(
                sensor_id, state, level, active_reasons, status, field.field_gap_ms,
                f'<tr><th scope="row"><a href="{admin_link(query, sensor_id)}">{sensor_id}</a></th>'
                f'<td><span class="state {state.lower()}">{STATE_NAMES[state]}</span></td>'
                f"<td>{LEVEL_NAMES[level]}</td><td>{reasons}</td>"
                f"<td>{display_time(status.last_direct_at)}<small>{direct_sync}</small></td>"
                f"<td>{ble_observed}</td>"
                f"<td>{last_completed}<small>현장 공백: {gap_label}</small></td></tr>"
            )

            if matches_filters(row, **filters):
                listed.append(row)

        selection_controls = (
            f'<input type="hidden" name="sensor" value="{escape(selected, quote=True)}">'
            f'<a href="{admin_link(query)}">상세 닫기</a>'
            if selected else ""
        )
        rows = "\n".join(row.html for row in sort_rows(listed, sort)) or '<tr><td class="empty" colspan="7">조건에 맞는 센서가 없습니다.</td></tr>'
        return HTMLResponse(
            template.substitute(
                logout=(
                    '<form method="post" action="/admin/logout"><button>로그아웃</button>'
                    f'<input type="hidden" name="csrfToken" value="{escape(_, quote=True)}"></form>'
                    if isinstance(_, str) else ""
                ),
                evaluated_at=display_time(now), ble_checkpoint_note=escape(checkpoint_note), rows=rows,
                need_options=options_html(NEED_OPTIONS, query["need"]),
                state_options=options_html(STATE_OPTIONS, query["state"]),
                reason_options=options_html(REASON_OPTIONS, query["reason"]),
                direct_sync_options=options_html(DIRECT_SYNC_OPTIONS, query["direct_sync"]),
                gap_options=options_html(GAP_OPTIONS, query["gap"]),
                sort_options=options_html(SORT_OPTIONS, sort), selection_controls=selection_controls,
                result_count=str(len(listed)), total_count=str(len(direct)), detail=selected_detail + reason_history, missions=missions,
                history=render_measurement_history(history, mobile_history) if history else "",
            ),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
