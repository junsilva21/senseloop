"""Authenticated administrator sensor, verification, and operations endpoints."""

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from html import escape
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

import admin_pages as pages
import mission_audit
from admin_auth import AdminError, PRIVATE_HEADERS, form_fields, register_auth_routes, same_token, wants_html
from admin_sensor_view import REASON_OPTIONS
from game_temperature import read_evaluations
from known_sensor_issues import (
    REGISTER_VERSION, KnownIssueConflict, read_known_issues, register_known_issue, resolve_known_issue,
)
from admin_measurement_history import render_measurement_history
from sensor_measurement_history import read_measurement_history
from admin_read_model import (
    analysis_views, iso, measurement_response, mobile_latest, sensor_summary,
    verification_detail, verification_summary,
)
from map_read_model import sensor_map_status
from research_map import read_map_snapshot
from sensor_coordinates import coordinate_history
from sensor_analysis.history import SENSORS, canonical_sensor
from sensor_operations import (
    admin_write, error_body, prepare_operations, read_operation, reconcile_campaigns, record_sensor_state, safety_cancel,
    stored_observation_refs,
)
from sensor_read_model import ANALYSIS_RULE_VERSION
from sensor_read_model import has_table


OperationState = Literal["GENERAL", "RECHECK", "INSPECTION_PENDING", "UNAVAILABLE"]
SensorState = Literal["NORMAL", "CAUTION", "INSPECTION_CANDIDATE", "PENDING"]
GapClass = Literal["NONE", "LT_T", "T_TO_2T", "T2_TO_3T", "GE_3T", "NO_HISTORY"]


class SafetyCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    reason: str = Field(min_length=1, max_length=1000)


class SensorOperation(SafetyCancel):
    operationState: OperationState
    safetyRestrictionActive: bool = Field(strict=True)
    expectedVersion: str = Field(min_length=1)


class KnownIssueEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    requestId: UUID
    evidence: str = Field(min_length=1, max_length=2000)


class KnownIssueRegistration(KnownIssueEvidence):
    mode: Literal["direct", "mobile", "ble", "unconfirmed"]
    metric: Literal["TEMP", "HUMIDITY", "CO2", "ECO2", "TIMESTAMP"]
    issueCode: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")


def known_sensor(sensor):
    sensor = canonical_sensor(sensor)
    if sensor is None:
        raise AdminError(404, "SENSOR_NOT_FOUND", "관리 대상 센서를 찾을 수 없습니다.")
    return sensor


def bounds(stamp, start, end, duration):
    end = end if end is not None else stamp
    start = start if start is not None else end - duration
    if start >= end or end > stamp:
        raise AdminError(422, "VALIDATION_ERROR", "조회 기간을 확인하세요.")
    return start, end


def cursor_key(cursor):
    if cursor is None:
        return None
    try:
        raw_time, raw_key = cursor.split("|", 1)
        at = datetime.fromisoformat(raw_time)
        if at.utcoffset() is None or not raw_key:
            raise ValueError
    except ValueError:
        raise AdminError(422, "VALIDATION_ERROR", "이력 커서를 확인하세요.") from None
    return iso(at), raw_key


def page_result(items, limit, key):
    return {
        "items": items[:limit],
        "nextCursor": "|".join(key(items[limit - 1])) if len(items) > limit else None,
    }


def list_html(items, csrf):
    rows = []
    for item in items:
        sensor = escape(item["sensorId"])
        path = quote(item["sensorId"], safe="")
        reasons = ", ".join(reason["code"] for reason in item["activeReasons"])
        values = (item["sensorState"], item["needLevel"], item["operationState"], reasons,
                  item["lastDirectMeasuredAt"], item["lastBleObservedAt"])
        cells = "".join(f"<td>{escape(value or '미확인')}</td>" for value in values)
        rows.append(f'<tr><th scope="row"><a href="/admin/sensors/{path}">{sensor}</a></th>{cells}</tr>')
    return HTMLResponse(f"""<!doctype html><html lang="ko"><meta charset="utf-8">
        <title>SenseLoop 센서 현황</title><h1>센서 현황</h1>
        <p><a href="/admin/">센서 필터 및 측정 이력</a></p>
        <form method="post" action="/admin/logout">
        <input type="hidden" name="csrfToken" value="{escape(csrf)}"><button>로그아웃</button>
        </form>
        <table><thead><tr><th>센서</th><th>상태</th><th>재확인 필요도</th><th>운영 상태</th>
        <th>활성 사유</th><th>마지막 Direct 측정</th><th>최근 적격 BLE 관측</th></tr></thead>
        <tbody>{"".join(rows)}</tbody></table></html>""",
        headers={**PRIVATE_HEADERS, "Vary": "Accept"})


def create_admin_api(database_path, open_database, prepare_attempts, advance_attempts,
                     session_view, mission_items, clock):
    router = APIRouter()
    require_admin, require_csrf = register_auth_routes(router, database_path)

    @contextmanager
    def reader():
        path = database_path()
        target = path.resolve().as_uri() + "?mode=ro" if path.is_file() else ":memory:"
        with closing(sqlite3.connect(target, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            yield db, datetime.fromisoformat(clock())

    @router.get("/admin/sensors")
    def sensors(
        request: Request, state: SensorState | None = None, reason: str | None = None,
        operationState: OperationState | None = None,
        need: Literal["LOW", "MEDIUM", "HIGH", "NULL"] | None = None,
        gapClass: GapClass | None = None,
        sort: Literal["need", "gap", "sensor"] = "sensor", order: Literal["asc", "desc"] = "asc",
        admin=Depends(require_admin),
    ):
        if reason is not None and (reason == "ALL" or reason not in REASON_OPTIONS):
            raise AdminError(422, "VALIDATION_ERROR", "활성 사유 필터를 확인하세요.")
        with reader() as (db, stamp):
            map_snapshot = read_map_snapshot(db)
            locations = {item.sensorId: item for item in mission_items(db, map_snapshot)}
            views = analysis_views(db, stamp, SENSORS)
            items = [
                sensor_summary(db, sensor, stamp, view, locations.get(sensor), map_snapshot)
                for sensor, view in views.items()
            ]
        filters = {"state": state, "reason": reason, "operationState": operationState, "need": need,
                   "gapClass": gapClass}
        items = [item for item in items if
                 (state is None or item["sensorState"] == state)
                 and (need is None or (item["needLevel"] or "NULL") == need)
                 and (operationState is None or item["operationState"] == operationState)
                 and (gapClass is None or item["gapClass"] == gapClass)
                 and (reason is None or any(entry["code"] == reason for entry in item["activeReasons"]))]
        factor = -1 if order == "desc" else 1
        ranks = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
        if sort == "need":
            items.sort(key=lambda item: (item["needLevel"] is None,
                                         factor * ranks.get(item["needLevel"], 0), item["sensorId"]))
        elif sort == "gap":
            items.sort(key=lambda item: (factor * (item["fieldGapMs"] if item["fieldGapMs"] is not None else float("inf")),
                                         item["sensorId"]))
        else:
            items.sort(key=lambda item: factor * int(item["sensorId"].split()[-1]))
        if wants_html(request):
            return list_html(items, admin[0])
        return JSONResponse({"items": items, "evaluatedAt": iso(stamp), "filter": filters,
                             "sort": sort, "order": order},
                            headers={**PRIVATE_HEADERS, "Vary": "Accept", "X-CSRF-Token": admin[0]})

    @router.get("/admin/sensors/{sensorId}")
    def sensor_detail(request: Request, sensorId: str, admin=Depends(require_admin)):
        sensor = known_sensor(sensorId)
        with reader() as (db, stamp):
            map_snapshot = read_map_snapshot(db)
            location = next((item for item in mission_items(db, map_snapshot) if item.sensorId == sensor), None)
            view = analysis_views(db, stamp, [sensor])[sensor]
            summary = sensor_summary(db, sensor, stamp, view, location, map_snapshot)
            summary["researchMapByMode"] = sensor_map_status(map_snapshot, sensor)["byMode"]
            base = "/admin/sensors/" + quote(sensor, safe="")
            mobile_checked, _ = mobile_latest(db, sensor, stamp)
            detail = {
                **summary, "activeReasons": view.reasons, "needsInspection": view.state == "INSPECTION_CANDIDATE"
                or summary["operationState"] == "INSPECTION_PENDING",
                "dataQualityWarnings": [*view.missing, *[item["code"] for item in view.reasons if item["metric"]]],
                "latestByMode": {
                    "direct": {"measuredAt": summary["lastDirectMeasuredAt"], "checkedAt": summary["lastHistorySyncAt"]},
                    "mobile": {"measuredAt": summary["lastMobileMeasuredAt"], "checkedAt": mobile_checked},
                },
                "recentVerificationRefs": [base + "/verifications"],
                "recentStateChangeRefs": [base + "/state-history"],
                "measurementsUrl": base + "/measurements",
                "startHistoryUrl": base + "/start-history",
                "coordinateHistory": coordinate_history(db, sensor),
            }
            if wants_html(request):
                direct = read_measurement_history(db, sensor, mode="direct", as_of=stamp)
                mobile_history = read_measurement_history(db, sensor, mode="mobile", as_of=stamp)
                return pages.sensor_detail(detail, admin[0], uuid4(), render_measurement_history(direct, mobile_history))
            return JSONResponse(detail, headers={**PRIVATE_HEADERS, "Vary": "Accept"})

    @router.get("/admin/sensors/{sensorId}/start-history")
    def start_history(sensorId: str, limit: int = Query(50, ge=1, le=100), _=Depends(require_admin)):
        sensor = known_sensor(sensorId)
        with reader() as (db, _):
            return JSONResponse({"items": mission_audit.start_history(db, sensor, limit)}, headers=PRIVATE_HEADERS)

    @router.get("/admin/audit/mission-lists/{listId}")
    def recommendation_history(listId: UUID, _=Depends(require_admin)):
        with reader() as (db, _):
            issued = mission_audit.read_list(db, str(listId))
            if issued is None:
                raise AdminError(404, "LIST_NOT_FOUND", "추천 목록 기록을 찾을 수 없습니다.")
            return JSONResponse(issued, headers=PRIVATE_HEADERS)

    @router.get("/admin/audit/temperature")
    def temperature_history(limit: int = Query(30, ge=1, le=100), _=Depends(require_admin)):
        with reader() as (db, _):
            return JSONResponse({"items": read_evaluations(db, limit)}, headers=PRIVATE_HEADERS)

    @router.get("/admin/sensors/{sensorId}/measurements")
    def measurements(
        sensorId: str, start: AwareDatetime | None = Query(None, alias="from"),
        end: AwareDatetime | None = Query(None, alias="to"), mode: Literal["direct", "mobile", "all"] = "all",
        field: Literal["temp", "co2"] = "temp", _=Depends(require_admin),
    ):
        sensor = known_sensor(sensorId)
        with reader() as (db, stamp):
            start, end = bounds(stamp, start, end, timedelta(days=1))
            return JSONResponse(measurement_response(db, sensor, stamp, start, end, mode, field),
                                headers=PRIVATE_HEADERS)

    @router.get("/admin/sensors/{sensorId}/known-issues")
    def known_issues(sensorId: str, _=Depends(require_admin)):
        sensor = known_sensor(sensorId)
        with reader() as (db, stamp):
            return JSONResponse(read_known_issues(db, as_of=stamp, sensor_id=sensor), headers=PRIVATE_HEADERS)

    def write_known_issue(sensor, body, actor, *, issue_id=None):
        registering = issue_id is None
        operation = "known-issue-register" if registering else "known-issue-resolve"
        with closing(open_database()) as db, db:
            prepare_operations(db)
            db.execute("BEGIN IMMEDIATE")

            def apply():
                stamp = datetime.fromisoformat(clock())
                evidence = {"evidence": body.evidence, "actor": actor, "at": stamp, "rule_version": REGISTER_VERSION}
                try:
                    if registering:
                        return 201, register_known_issue(
                            db, issue_id=str(body.requestId), sensor_id=sensor, mode=body.mode,
                            metric=body.metric, issue_code=body.issueCode, **evidence,
                        )
                    cases = read_known_issues(db, as_of=stamp, sensor_id=sensor)["registered_issues"]
                    if not any(case["issue_id"] == issue_id for case in cases):
                        return 404, error_body("KNOWN_ISSUE_NOT_FOUND", "해당 센서의 문제 설정을 찾을 수 없습니다.")
                    return 200, resolve_known_issue(db, issue_id=issue_id, **evidence)
                except KnownIssueConflict:
                    return 409, error_body("KNOWN_ISSUE_CONFLICT", "기존 문제 설정 및 해제 기록을 확인하세요.")
                except ValueError:
                    return 422, error_body("VALIDATION_ERROR", "문제 범위 또는 시각을 확인하세요.")

            return admin_write(db, operation, body.requestId, {
                "sensorId": sensor, "issueId": issue_id, "actor": actor, **body.model_dump(mode="json"),
            }, apply)

    @router.post("/admin/sensors/{sensorId}/known-issues")
    def create_known_issue(sensorId: str, body: KnownIssueRegistration, admin=Depends(require_csrf)):
        code, result = write_known_issue(known_sensor(sensorId), body, admin[1])
        return JSONResponse(result, status_code=code, headers=PRIVATE_HEADERS)

    @router.post("/admin/sensors/{sensorId}/known-issues/{issueId}/resolve")
    def close_known_issue(sensorId: str, issueId: str, body: KnownIssueEvidence, admin=Depends(require_csrf)):
        code, result = write_known_issue(known_sensor(sensorId), body, admin[1], issue_id=issueId)
        return JSONResponse(result, status_code=code, headers=PRIVATE_HEADERS)

    @router.get("/admin/sensors/{sensorId}/verifications")
    def verifications(
        request: Request, sensorId: str, start: AwareDatetime | None = Query(None, alias="from"),
        end: AwareDatetime | None = Query(None, alias="to"), limit: int = Query(30, ge=1, le=100),
        cursor: str | None = None, admin=Depends(require_admin),
    ):
        sensor = known_sensor(sensorId)
        after = cursor_key(cursor)
        with reader() as (db, stamp):
            end = end or stamp
            if (start is not None and start >= end) or end > stamp:
                raise AdminError(422, "VALIDATION_ERROR", "조회 기간을 확인하세요.")
            rows = []
            if has_table(db, "attempts"):
                rows = db.execute("""SELECT * FROM attempts WHERE sensor_id=? AND started_at<=?
                    AND (? IS NULL OR started_at>=?) AND (? IS NULL OR (started_at,session_id)<(?,?))
                    ORDER BY started_at DESC,session_id DESC LIMIT ?""",
                    (sensor, iso(end), iso(start), iso(start), *(after[:1] + after if after else (None,) * 3),
                     limit + 1)).fetchall()
            actor_key = os.environ.get("SENSELOOP_TOKEN_KEY") or admin[1]
            entries = [verification_summary(db, row, actor_key) for row in rows]
        page = page_result(entries, limit, lambda item: (item["startedAt"], item["sessionId"]))
        if wants_html(request):
            return pages.verification_list(sensor, page, {"from": iso(start), "to": iso(end), "limit": limit})
        return JSONResponse(page, headers={**PRIVATE_HEADERS, "Vary": "Accept"})

    @router.get("/admin/attempts/{sessionId}")
    def attempt_detail(request: Request, sessionId: str, includeEvidence: bool = False,
                       admin=Depends(require_admin)):
        with reader() as (db, _):
            row = db.execute("SELECT * FROM attempts WHERE session_id=?", (sessionId,)).fetchone() if (
                has_table(db, "attempts")
            ) else None
            if row is None:
                raise AdminError(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
            for_browser = wants_html(request)
            detail = verification_detail(db, row, os.environ.get("SENSELOOP_TOKEN_KEY") or admin[1],
                                         includeEvidence or for_browser)
        if for_browser:
            return pages.attempt_detail(detail, admin[0], uuid4())
        return JSONResponse(detail, headers={**PRIVATE_HEADERS, "Vary": "Accept"})

    @router.get("/admin/sensors/{sensorId}/state-history")
    def state_history(
        request: Request, sensorId: str, start: AwareDatetime | None = Query(None, alias="from"),
        end: AwareDatetime | None = Query(None, alias="to"), limit: int = Query(30, ge=1, le=100),
        cursor: str | None = None, _=Depends(require_admin),
    ):
        sensor = known_sensor(sensorId)
        after = cursor_key(cursor)
        with reader() as (db, stamp):
            start, end = bounds(stamp, start, end, timedelta(days=7))
            rows = []
            if has_table(db, "sensor_operation_history"):
                rows = db.execute("""SELECT * FROM sensor_operation_history
                    WHERE sensor_id=? AND changed_at>=? AND changed_at<=?
                    AND (? IS NULL OR (changed_at,event_id)<(?,?))
                    ORDER BY changed_at DESC,event_id DESC LIMIT ?""",
                    (sensor, iso(start), iso(end), *(after[:1] + after if after else (None,) * 3), limit + 1))
            entries = []
            for row in rows:
                before, after_view = (json.loads(row[column]) for column in ("before_json", "after_json"))
                evidence = sorted(set(before.get("evidenceRefs", ())) | set(after_view.get("evidenceRefs", ())))
                retained = stored_observation_refs(db, evidence)
                entries.append({
                    "eventId": row["event_id"], "changedAt": row["changed_at"], "changeReason": row["reason"],
                    "actorPseudonym": row["actor"] or None, "rawAvailable": bool(retained),
                    "evidenceRefs": evidence, "retainedObservationRefs": retained,
                    "evaluatedAt": after_view["evaluatedAt"], "ruleVersion": after_view["analysisRuleVersion"],
                    "operationVersion": after_view["operationVersion"],
                    "gapSourceBefore": before["gapClass"], "gapSourceAfter": after_view["gapClass"],
                    **{prefix + key: value for prefix, item in (("previous", before), ("current", after_view))
                       for key, value in (
                           ("SensorState", item["sensorState"]), ("Need", item["needLevel"]),
                           ("NeedUnavailableReason", item["needUnavailableReason"]),
                           ("OperationState", item["operationState"]),
                           ("ActiveReasonCodes", [reason["code"] for reason in item["activeReasons"]]),
                       )},
                })
        page = page_result(entries, limit, lambda item: (item["changedAt"], item["eventId"]))
        if wants_html(request):
            return pages.history_list(sensor, page, {"from": iso(start), "to": iso(end), "limit": limit})
        return JSONResponse(page, headers={**PRIVATE_HEADERS, "Vary": "Accept"})

    def write_sensor_operation(sensorId, body):
        sensor = known_sensor(sensorId)
        if body.safetyRestrictionActive and body.operationState != "UNAVAILABLE":
            raise AdminError(422, "VALIDATION_ERROR", "안전 제한은 참여 불가 상태에서만 설정할 수 있습니다.")
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            map_snapshot = read_map_snapshot(db)
            location = next((item for item in mission_items(db, map_snapshot) if item.sensorId == sensor), None)
            stamp = clock()
            advance_attempts(db, stamp)

            def apply():
                as_of = datetime.fromisoformat(stamp)
                view = analysis_views(db, as_of, [sensor])[sensor]
                before = sensor_summary(db, sensor, as_of, view, location, map_snapshot)
                if before["operationVersion"] != body.expectedVersion:
                    return 409, error_body("OPERATION_VERSION_CONFLICT", "운영 상태를 새로 조회하세요.")
                requested = body.operationState
                if requested not in ("INSPECTION_PENDING", "UNAVAILABLE"):
                    requested = "GENERAL"
                version = str(uuid4())
                db.execute("""INSERT INTO sensor_operations VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(sensor_id) DO UPDATE SET state=excluded.state,safety=excluded.safety,
                    reason=excluded.reason,version=excluded.version,changed_at=excluded.changed_at""",
                    (sensor, requested, body.safetyRestrictionActive, body.reason, version, stamp))
                if body.safetyRestrictionActive:
                    rows = db.execute("""SELECT * FROM attempts WHERE sensor_id=?
                        AND status IN ('GPS_PENDING','ACTIVE','SUBMISSION_GRACE')""", (sensor,)).fetchall()
                    for row in rows:
                        safety_cancel(db, row, body.reason, stamp, "admin", version)
                eligible = view.high_reasons & view.field_recheck_codes if requested == "GENERAL" else set()
                reconcile_campaigns(db, sensor, eligible, ANALYSIS_RULE_VERSION, stamp, reset=True)
                after = sensor_summary(db, sensor, as_of, view, location, map_snapshot)
                record_sensor_state(db, after, before=before, actor="admin", reason=body.reason, reasons=view.reasons)
                return 200, {**after, "changedAt": stamp}

            code, result = admin_write(db, "sensor-operation", body.requestId,
                                       {"sensorId": sensor, **body.model_dump(mode="json")}, apply)
        return code, result

    @router.post("/admin/sensors/{sensorId}/operations")
    def operations(sensorId: str, body: SensorOperation, _=Depends(require_csrf)):
        code, result = write_sensor_operation(sensorId, body)
        return JSONResponse(result, status_code=code, headers=PRIVATE_HEADERS)

    def write_safety_cancellation(sessionId, body):
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            stamp = clock()
            advance_attempts(db, stamp)

            def apply():
                row = db.execute("SELECT * FROM attempts WHERE session_id=?", (sessionId,)).fetchone()
                if row is None:
                    return 404, error_body("SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
                issue = safety_cancel(db, row, body.reason, stamp, "admin", read_operation(db, row["sensor_id"])[3])
                if issue:
                    return 409, error_body(issue, "현재 상태의 세션을 안전 취소할 수 없습니다.")
                row = db.execute("SELECT * FROM attempts WHERE session_id=?", (sessionId,)).fetchone()
                return 200, session_view(db, row, stamp)

            code, result = admin_write(db, "safety-cancel", body.requestId,
                                       {"sessionId": sessionId, **body.model_dump(mode="json")}, apply)
        return code, result

    @router.post("/admin/attempts/{sessionId}/safety-cancel")
    def cancel_for_safety(sessionId: str, body: SafetyCancel, _=Depends(require_csrf)):
        code, result = write_safety_cancellation(sessionId, body)
        return JSONResponse(result, status_code=code, headers=PRIVATE_HEADERS)

    def browser_write(fields, admin, model, apply, target):
        csrf = fields.pop("csrfToken", None)
        if not same_token(csrf, admin[0]):
            return pages.frame("요청 확인 실패", pages.pages_link(target, "다시 조회"), status=403)
        try:
            if model is SensorOperation:
                safety = fields.get("safetyRestrictionActive")
                if safety not in (None, "true"):
                    return pages.frame("안전 제한 값 확인", pages.pages_link(target, "다시 조회"), status=422)
                fields["safetyRestrictionActive"] = safety == "true"
            code, result = apply(model.model_validate(fields))
        except ValidationError:
            return pages.frame("필수 입력 확인", pages.pages_link(target, "다시 조회"), status=422)
        except AdminError as exc:
            code, result = exc.response.status_code, json.loads(exc.response.body)
        if code == 200:
            return RedirectResponse(target, status_code=303, headers=PRIVATE_HEADERS)
        return pages.frame(result["error"]["message"], pages.pages_link(target, "다시 조회"), status=code)

    @router.post("/admin/sensors/{sensorId}/operations/form", include_in_schema=False)
    def operations_form(sensorId: str, fields=Depends(form_fields), admin=Depends(require_admin)):
        target = "/admin/sensors/" + quote(sensorId, safe="")
        return browser_write(fields, admin, SensorOperation, lambda body: write_sensor_operation(sensorId, body),
                             target)

    @router.post("/admin/attempts/{sessionId}/safety-cancel/form", include_in_schema=False)
    def safety_form(sessionId: str, fields=Depends(form_fields), admin=Depends(require_admin)):
        target = "/admin/attempts/" + quote(sessionId, safe="")
        return browser_write(fields, admin, SafetyCancel, lambda body: write_safety_cancellation(sessionId, body),
                             target)

    return router
