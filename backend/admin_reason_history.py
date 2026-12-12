"""Protected, read-only projection of durable reason episodes and events.

Works before the writer is deployed; does not replay analysis, create tables,
infer recovery from current state, or expose raw mission/Research payloads.
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlencode

from admin_field_missions import aware_time, column_names, dl, local_stamp, text
from history_page_payload import RETAINED_PREFIX, page_members
from sensor_read_model import has_table

STORE_VERSION = "analysis-reason-history-1"
PAGE_SIZE = 30
PERIODS = {"7": "최근 7일", "30": "최근 30일", "90": "최근 90일", "ALL": "전체 기록"}
CODES = {
    "DIRECT_DELAYED": "Direct 지연",
    "DIRECT_STALE": "Direct 장시간 미갱신",
    "BLE_NO_OBSERVATION_SINGLE": "적격 BLE 미수신",
    "BLE_NO_OBSERVATION_REPEATED": "독립 반복 BLE 미수신",
    "BLE_DATA_STALE": "BLE 측정 노후",
    "MEASUREMENT_ERROR": "일시 측정 오류",
    "PERSISTENT_MEASUREMENT_ERROR": "지속 측정 오류",
    "TIMESTAMP_ERROR": "측정 시각 오류",
}
MODES = {"direct": "Direct", "mobile": "Mobile", "ble": "현장 BLE"}
METRICS = {"TEMP": "온도", "CO2": "CO₂", "ECO2": "eCO₂", "GAS_UNKNOWN": "종류 미확정 가스",
           "TIMESTAMP": "측정 시각"}
UNCONFIRMED_REASONS = {"LEGACY_NEGATIVE_SOURCE_UNIDENTIFIED": "기존 미수신 요약 이력 · 원세션 식별 불가 · 기존 근거 보존"}
CERTAINTY = {"CONFIRMED": "기록상 활성", "UNCONFIRMED": "확인 보류 · 기존 근거 유지",
             "CLEARED": "종료"}
ACTIONS = {"ACTIVATED": "활성", "IMPORTED_UNCONFIRMED": "확인 보류 상태로 기록",
           "RECONFIRMED": "재확인 / 근거 갱신", "UNCONFIRMED": "확인 보류",
           "CLEARED": "사유 종료"}
CAUSES = {"PROMOTED_TO_DIRECT_STALE": "장시간 미갱신으로 승격",
          "PROMOTED_TO_REPEATED": "독립 반복 미수신으로 승격",
          "NEW_VALID_DIRECT": "새 유효 Direct 측정",
          "NEW_QUALIFIED_OBSERVATION": "새 적격 BLE 관측",
          "NEGATIVE_RETRACTED": "상충 관측으로 인정 미수신 근거 철회",
          "NEW_FRESH_BLE_MEASUREMENT": "새 신선 BLE 측정",
          "SCOPE_QUALITY_RECOVERY": "동일 경로·항목의 정상 측정으로 회복"}
STATE_NAMES = {"NORMAL": "정상", "CAUTION": "주의", "INSPECTION_CANDIDATE": "점검 후보",
               "PENDING": "판정 보류"}
NEEDS = {"LOW": "낮음", "MEDIUM": "중간", "HIGH": "높음"}
ERRORS = {
    "MISSING": "값 없음", "INVALID_NUMBER": "숫자 형식 오류", "READ_FAILURE": "읽기 실패",
    "SATURATED": "측정 포화", "OUT_OF_RANGE": "허용 범위 밖", "KNOWN_ZERO": "알려진 0값 오류",
    "INVALID_TIMESTAMP": "측정 시각 오류", "FUTURE_TIMESTAMP": "미래 측정 시각",
}
SCHEMA = {
    "analysis_reason_evaluations": {"sensor_id","evaluated_at","store_version"},
    "analysis_reason_episodes": {"episode_id","sensor_id","reason_key","code","mode","metric",
        "first_detected_at","last_confirmed_at","last_evaluated_at","cleared_at","certainty",
        "initial_json","confirmed_json","recovery_json"},
    "analysis_reason_events": {"event_id","episode_id","sensor_id","evaluated_at","action",
        "before_json","after_json","assessment_json"},
}


def object_value(raw):
    return raw if isinstance(raw,dict) else {}


def payload(raw):
    if raw is None:
        return {}
    value=json.loads(raw)
    if not isinstance(value,dict):
        raise ValueError("Invalid reason payload.")
    return value


def label(mapping, value, fallback="미확인"):
    return mapping.get(value,fallback) if isinstance(value,str) else fallback


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_history_query(days, before_at, before_id):
    """Validate a bounded keyset cursor; don't accept arbitrary SQL/offsets."""
    if days not in PERIODS:
        raise ValueError("Invalid history period.")
    if before_at is None and before_id is None:
        return None
    if (not isinstance(before_at,str) or len(before_at)>40
            or type(before_id) is not int or not 1<=before_id<=2**63-1):
        raise ValueError("Invalid history cursor.")
    parsed=aware_time(before_at)
    if parsed is None:
        raise ValueError("Invalid history cursor timestamp.")
    return stamp(parsed),before_id


def _rows(cursor):
    names=[item[0] for item in cursor.description]
    return [dict(zip(names,row)) for row in cursor]


def read_admin_reason_history(db, sensor, *, as_of, days="7", cursor=None, limit=PAGE_SIZE):
    """Read stored version-1 history only, inside caller's read transaction.

    All open episodes at latest committed evaluation are independent of event
    period. Older event pages use (evaluated_at,event_id), not an unstable offset.
    """
    if days not in PERIODS or type(limit) is not int or not 1<=limit<=100:
        raise ValueError("Invalid history query.")
    now=stamp(as_of)
    since=None if days=="ALL" else stamp(as_of-timedelta(days=int(days)))
    present={name for name in SCHEMA if has_table(db,name)}
    if not present:
        return {"status":"NOT_CONNECTED"}
    if present!=set(SCHEMA) or any(not cols<=column_names(db,name) for name,cols in SCHEMA.items()):
        return {"status":"UNAVAILABLE"}
    mark=db.execute("""SELECT evaluated_at,store_version FROM analysis_reason_evaluations
                       WHERE sensor_id=?""",(sensor,)).fetchone()
    if mark is None:
        return {"status":"NOT_EVALUATED"}
    parsed_mark=aware_time(mark[0])
    if mark[1]!=STORE_VERSION or parsed_mark is None or mark[0]!=stamp(parsed_mark) or mark[0]>now:
        return {"status":"UNAVAILABLE"}
    active=_rows(db.execute("""SELECT episode_id,code,mode,metric,certainty,first_detected_at,
        last_confirmed_at,last_evaluated_at,initial_json,confirmed_json
        FROM analysis_reason_episodes WHERE sensor_id=? AND cleared_at IS NULL
          AND first_detected_at<=? ORDER BY mode,metric,code,episode_id LIMIT 101""",(sensor,mark[0])))
    if len(active)>100:
        return {"status":"UNAVAILABLE"}  # v1 scope count cannot legitimately reach this limit
    for row in active:
        if (aware_time(row["first_detected_at"]) is None or aware_time(row["last_evaluated_at"]) is None
                or row["last_evaluated_at"]>mark[0]):
            return {"status":"UNAVAILABLE"}
        row["initial"]=payload(row.pop("initial_json"))
        row["confirmed"]=payload(row.pop("confirmed_json"))
        if row["certainty"] == "UNCONFIRMED":
            latest=db.execute("""SELECT after_json FROM analysis_reason_events
                WHERE episode_id=? AND sensor_id=? AND evaluated_at<=?
                ORDER BY evaluated_at DESC,event_id DESC LIMIT 1""",
                (row["episode_id"],sensor,mark[0])).fetchone()
            row["unconfirmed_reason"]=payload(latest[0]).get("unconfirmed_reason") if latest else None
    conditions=["e.sensor_id=?","e.evaluated_at<=?"]
    values=[sensor,mark[0]]
    if since is not None:
        conditions.append("e.evaluated_at>=?")
        values.append(since)
    if cursor is not None:
        conditions.append("(e.evaluated_at<? OR (e.evaluated_at=? AND e.event_id<?))")
        values.extend((cursor[0],cursor[0],cursor[1]))
    values.append(limit+1)
    events=_rows(db.execute("""SELECT e.event_id,e.episode_id,e.evaluated_at,e.action,e.before_json,e.after_json,
        e.assessment_json,p.code,p.mode,p.metric,p.first_detected_at
        FROM analysis_reason_events e
        JOIN analysis_reason_episodes p ON p.episode_id=e.episode_id AND p.sensor_id=e.sensor_id
        WHERE """+" AND ".join(conditions)+
        " ORDER BY e.evaluated_at DESC,e.event_id DESC LIMIT ?",values))
    more=len(events)>limit
    events=events[:limit]
    for row in events:
        for name in ("before","after","assessment"):
            row[name]=payload(row.pop(name+"_json"))
    return {"status":"AVAILABLE","evaluated_at":mark[0],"active":active,"events":events,
            "next_cursor":(events[-1]["evaluated_at"],events[-1]["event_id"]) if more else None}


def _number(value, suffix=""):
    # Measurement values may be Decimal strings. Never render arbitrary text
    # attached to nominally numeric evidence fields.
    if type(value) not in (int,float,str):
        return "미기록"
    raw=str(value)
    if len(raw)>64 or re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?",raw) is None:
        return "미기록"
    return escape(raw)+suffix


def _ms(value):
    if type(value) is not int or value<0:
        return "미기록"
    seconds,remainder=divmod(value,1000)
    return f"{seconds}.{remainder:03d}초"


def _time(value):
    if aware_time(value) is None:
        return "미기록"
    result=local_stamp(value)
    return result[:-7] if result.endswith(".000000") else result


def duration(start,end):
    a,b=aware_time(start),aware_time(end)
    if a is None or b is None or b<a:
        return "미산출"
    seconds=(b-a)//timedelta(seconds=1)
    days,seconds=divmod(seconds,86400)
    hours,seconds=divmod(seconds,3600)
    minutes,seconds=divmod(seconds,60)
    return (f"{days}일 " if days else "")+f"{hours}시간 {minutes}분 {seconds}초"


def _scope(row):
    metric=label(METRICS,row.get("metric"),"")
    return escape(" · ".join(filter(None,(label(MODES,row.get("mode")),metric,label(CODES,row.get("code"),"기타 사유")))))


def _flag(value):
    return "예" if value is True else "아니오" if value is False else "미기록"


class SourceCheck:
    """Bounded, cached checks of explicitly referenced original storage only.

    Missing rows are not claimed to have been deleted. Never render payloads;
    only existence/identity is checked. Limit read work on long timelines.
    """
    def __init__(self,db,sensor,budget=60):
        self.db=db
        self.sensor=sensor
        self.budget=budget
        self.cache={}
        self.columns={}

    def has(self,table,names):
        if table not in self.columns:
            self.columns[table]=column_names(self.db,table) if has_table(self.db,table) else set()
        return set(names)<=self.columns[table]

    def check(self,kind,*keys):
        if any(not isinstance(value,str) or not value or len(value)>1024 for value in keys):
            return "원본 참조 미확인"
        key=(kind,*keys)
        if key not in self.cache:
            if self.budget<=0:
                return "원본 확인 범위 제한"
            self.budget-=1
            try:
                self.cache[key]=self._lookup(kind,*keys)
            except (ValueError,TypeError,sqlite3.OperationalError,RecursionError):
                self.cache[key]="원본 확인 불가"
        return self.cache[key]

    def _lookup(self,kind,*keys):
        db=self.db
        if kind in ("session","observation"):
            if not self.has("attempts",("session_id","sensor_id")):
                return "원세션 저장 구조 미확인"
            session=keys[0]
            found=db.execute("SELECT 1 FROM attempts WHERE session_id=? AND sensor_id=?",
                             (session,self.sensor)).fetchone()
            if not found:
                return "참조 원세션 없음 · 미보존 여부 미확인"
            if kind=="session":
                return "원세션 기록 있음"
            if not self.has("observations",("session_id","event_id")):
                return "관측 원본 저장 구조 미확인"
            if self.has("observation_raw_retention",("session_id","event_id")) and db.execute(
                "SELECT 1 FROM observation_raw_retention WHERE session_id=? AND event_id=?", (session,keys[1]),
            ).fetchone():
                return "Raw 보존 만료 · 관측 요약 유지"
            exists=db.execute("SELECT 1 FROM observations WHERE session_id=? AND event_id=?",
                              (session,keys[1])).fetchone()
            return "관측 원본 행 있음" if exists else "참조 관측 원본 없음 · 미보존/누락 여부 미확인"
        if kind=="window":
            window=keys[0]
            parts=json.loads(window)
            if (not isinstance(parts,list) or len(parts)!=4 or parts[:2]!=["direct-analysis-v1",self.sensor]):
                return "완료창 참조 미확인"
            if not self.has("history_sync_pages",("window_key","page_number","next_cursor")):
                return "수집 원본 저장 구조 미확인"
            count,lo,hi,finals,last=db.execute("""SELECT COUNT(*),MIN(page_number),MAX(page_number),
                SUM(next_cursor IS NULL),MAX(CASE WHEN next_cursor IS NULL THEN page_number END)
                FROM history_sync_pages WHERE window_key=?""",(window,)).fetchone()
            if not count:
                return "참조 수집창 원본 페이지 없음 · 미보존/누락 여부 미확인"
            if lo==1 and hi==count and finals==1 and last==hi:
                if self.has("history_sync_pages",("rows_json",)) and db.execute(
                    """SELECT 1 FROM history_sync_pages
                       WHERE window_key=? AND substr(rows_json,1,?)=? LIMIT 1""",
                    (window,len(RETAINED_PREFIX),RETAINED_PREFIX),
                ).fetchone():
                    return "수집창 커서 연결 확인 · Raw 보존 만료"
                return "참조 수집창 원본 페이지 연결 확인"
            return "참조 수집창 원본 페이지 일부만 확인"
        if kind=="fingerprint":
            fp,mode=keys
            if mode not in ("direct","mobile") or not re.fullmatch(r"[0-9a-f]{64}",fp):
                return "측정 원본 참조 미확인"
            if not self.has("direct_history_assessments",("fingerprint","window_key","page_number","sensor","mode")):
                return "최초 전처리 저장 구조 미확인"
            row=db.execute("""SELECT window_key,page_number FROM direct_history_assessments
                WHERE fingerprint=? AND sensor=? AND mode=?""",(fp,self.sensor,mode)).fetchone()
            if row is None:
                return "참조 전처리 행 없음 · 미보존 여부 미확인"
            if not self.has("history_sync_pages",("window_key","page_number","rows_json")):
                return "측정 원본 저장 구조 미확인"
            # Guard large legacy pages; do not scan unrelated retained windows.
            page=db.execute("""SELECT CASE WHEN length(rows_json)<=1048576 THEN rows_json END
                FROM history_sync_pages WHERE window_key=? AND page_number=?""",tuple(row)).fetchone()
            if page is None:
                return "최초 저장 원본 페이지 없음 · 미보존/누락 여부 미확인"
            if page[0] is None:
                return "원본 페이지 크기 제한으로 확인 보류"
            retained, entries=page_members(page[0])
            if fp in entries:
                return "Raw 보존 만료 · 최초 평가 참조 유지" if retained else "최초 저장 원본 측정 확인"
            return "최초 저장 페이지에서 원본 측정 미확인"
        return "원본 참조 미확인"


def _field_ref(checker,ref,observation=True):
    ref=object_value(ref)
    session=ref.get("session_id")
    event=ref.get("event_id")
    if not isinstance(session,str) or not session:
        return "원세션 참조 미기록"
    detail="세션 "+text(session)
    if observation:
        detail+=" / 사건 "+text(event)
        source=checker.check("observation",session,event)
    else:
        source=checker.check("session",session)
    return detail+" · "+escape(source)


def _sample_rows(samples,metric,mode,checker):
    if not isinstance(samples,list):
        return ""
    items=[]
    unit={"TEMP":" °C","CO2":" ppm","ECO2":" ppm","GAS_UNKNOWN":" ppm"}.get(metric,"")
    for sample in samples[:20]:
        sample=object_value(sample)
        raw_errors=sample.get("errors",[])
        errors=[label(ERRORS,error,"기타 오류") for error in raw_errors[:12]] if isinstance(raw_errors,list) else []
        refs=[]
        for ref in sample.get("field_refs",[])[:10] if isinstance(sample.get("field_refs"),list) else []:
            refs.append(_field_ref(checker,ref))
        has_field_refs=bool(refs)
        fps=sample.get("fingerprints")
        if isinstance(fps,list):
            for fp in fps[:10]:
                if isinstance(fp,str) and re.fullmatch(r"[0-9a-f]{64}",fp):
                    state=checker.check("fingerprint",fp,mode) if mode!="ble" else (
                        "위 현장 참조 기준" if has_field_refs else "현장 원본 참조 미확인")
                    refs.append(f"측정 참조 {escape(fp)} · {escape(state)}")
        state=("동일 시각 값 충돌" if sample.get("ambiguous") is True else
               "유효" if sample.get("valid") is True else "오류 또는 미확인")
        items.append("<li>"+f"측정 {_time(sample.get('measured_at'))} / 근거 평가 {_time(sample.get('evaluated_at'))}"
                     +" · 값 "+_number(sample.get("value"),unit)+" · "+escape(state)
                     +(" · "+escape(", ".join(errors)) if errors else "")
                     +("<small>"+"</small><small>".join(refs)+"</small>" if refs else "<small>원본 참조 미기록</small>")
                     +"</li>")
    if len(samples)>20:
        items.append("<li>추가 표본은 표시 범위 제한</li>")
    return "<ul>"+"".join(items)+"</ul>" if items else ""


def evidence_html(data,row,checker):
    """Whitelist typed fields in saved evidence; never dump JSON."""
    data=object_value(data)
    evidence=object_value(data.get("evidence"))
    code,mode,metric=row.get("code"),row.get("mode"),row.get("metric")
    config=object_value(data.get("config"))
    if not evidence:
        return "<p>상세 근거 미기록</p>"
    fields=[]
    for key,name in (("last_measured_at","마지막 측정"),("measured_at","측정"),
                     ("checked_at","완료창 확인"),("coverage_end_at","조회 완료창 끝"),
                     ("observed_at","적격 관측"),("last_negative_performed_at","최근 미수신 수행"),
                     ("last_negative_confirmed_at","최근 미수신 확인"),
                     ("checkpoint_at","BLE 체크포인트")):
        if key in evidence:
            fields.append((name+" (KST)",_time(evidence[key])))
    for key,name in (("age_ms","실측 경과"),("negative_count","관측 이후 인정 근거 수 (독립 횟수 아님)")):
        if key in evidence:
            fields.append((name,_ms(evidence[key]) if key=="age_ms" else _number(evidence[key],"건")))
    if "latest_available" in evidence:
        fields.append(("최신 자료 확인",_flag(evidence["latest_available"])))
    if "window_has_measurement" in evidence:
        fields.append(("해당 창 유효 이력",_flag(evidence["window_has_measurement"])))
    if "threshold_seconds" in evidence:
        fields.append(("판정 기준",_number(evidence["threshold_seconds"],"초")))
    elif "age_ms" in evidence:
        # Recovery payload has no separate threshold; only use the stored config.
        key={"DIRECT_STALE":"direct_stale_seconds","DIRECT_DELAYED":"direct_delayed_seconds",
             "BLE_DATA_STALE":"ble_stale_seconds"}.get(code)
        if key in config:
            fields.append(("해당 사유 기준",_number(config[key],"초")))
    threshold=object_value(evidence.get("threshold"))
    if not threshold and code=="PERSISTENT_MEASUREMENT_ERROR":
        threshold={key:config[key] for key in ("required_samples","error_window_seconds") if key in config}
    for key,name,unit in (("required_samples","지속 오류/회복 독립 표본","건"),
                          ("error_window_seconds","오류 승격 창","초"),
                          ("window_seconds","미수신 독립 집계 창","초"),
                          ("events","반복 승격 기준","건"),
                          ("same_user_interval_seconds","동일 사용자 독립 간격","초")):
        if key in threshold:
            fields.append((name,_number(threshold[key],unit)))
    policy=object_value(evidence.get("current_metric_policy"))
    if "min" in policy and "max" in policy:
        unit=" °C" if metric=="TEMP" else " ppm"
        fields.append(("기록된 유효 범위",_number(policy["min"],unit)+" ~ "+_number(policy["max"],unit)))
    for key,name,unit in (("read_failure","읽기 실패값",""),("saturation","포화값",""),
                          ("future_seconds","미래 시각 허용 기준","초")):
        if key in policy:
            fields.append((name,_number(policy[key],unit)))
    window=evidence.get("window_key")
    if window is not None:
        fields.append(("완료창 원본",escape(checker.check("window",window))+
                       " · 창 페이지 기준, 개별 측정 보존 여부와 별개"))
    if evidence.get("ghost_conflict") in ("BEFORE_REWARD", "AFTER_REWARD"):
        fields.append(("근거 철회", "보상 확정 전" if evidence["ghost_conflict"] == "BEFORE_REWARD"
                       else "보상 확정 후 · 기존 보상 유지"))
    if evidence.get("session_id") is not None:
        fields.append(("현장 근거",_field_ref(checker,evidence)))
    if isinstance(evidence.get("observation_ref"),dict):
        fields.append(("회복 관측 근거",_field_ref(checker,evidence["observation_ref"])))
    measurement=object_value(evidence.get("measurement"))
    if measurement:
        fields.append(("관측/측정 및 경과",_time(measurement.get("observed_at"))+" / "+
                       _time(measurement.get("measured_at"))+" · "+_ms(measurement.get("age_ms"))))
    sessions=evidence.get("sessions")
    if isinstance(sessions,list) and sessions:
        for entry in sessions[:10]:
            entry=object_value(entry)
            fields.append(("검증된 미수신 원세션",_field_ref(checker,entry,False)+
                "<small>수행 "+_time(entry.get("performed_at"))+" · 저장 "+_time(entry.get("stored_at"))+
                " · 검증 "+_time(entry.get("verified_at"))+"</small><small>실제/원세션 기준 스캔 "+
                _ms(entry.get("qualified_scan_ms"))+" / "+_ms(entry.get("required_scan_ms"))+"</small>"))
    elif evidence.get("source_refs")=="SUMMARY_ONLY":
        fields.append(("미수신 근거","요약만 저장됨 · 개별 원세션 참조 미연결"))
    independence=object_value(evidence.get("independence"))
    if independence:
        fields.append(("독립성","서로 다른 사용자: "+_flag(independence.get("different_users"))+
                       " · 실제 간격 "+_ms(independence.get("actual_interval_ms"))))
    if "source_recovered_at" in data:
        fields.append(("원천 회복 시각 (KST)",_time(data["source_recovered_at"])))
    if evidence.get("rule_version"):
        fields.append(("근거 규칙 버전",text(evidence["rule_version"])))
    samples=_sample_rows(evidence.get("samples"),metric,mode,checker)
    return (dl(fields) if fields else "")+samples if fields or samples else "<p>표시 가능한 근거 미기록</p>"


def _detail(data,row,checker,title):
    data=object_value(data)
    if not data:
        return ""
    cause=label(CAUSES,data.get("cause"),"") if "cause" in data else ""
    config=object_value(data.get("config"))
    version=data.get("rule_version") or config.get("analysis_rule_version")
    items=[("원천 최초 활성 시각 (KST)",_time(data.get("activated_at"))),
           ("원천 확인 시각 (KST)",_time(data.get("confirmed_at"))),
           ("적용 분석/품질 규칙",text(version)),
           ("판정 근거 설정 버전",text(data.get("config_version")))]
    for key,name in (("decision_version","판단 설정 버전"),("settings_version","전체 설정 버전")):
        if key in config:
            items.append((name,text(config[key])))
    if cause:
        items.append(("종료 사유",escape(cause)))
    if data.get("certainty")=="UNCONFIRMED":
        items.append(("판정","확인 보류 · 기존 활성 근거 보존"))
        explanation=label(UNCONFIRMED_REASONS,data.get("unconfirmed_reason"),"")
        if explanation:
            items.append(("미확인 사유",escape(explanation)))
    return ('<details><summary>'+escape(title)+'</summary>'+dl(items)+
            evidence_html(data,row,checker)+'</details>')


def _table(headings,rows,aria):
    return ('<div class="table-wrap" role="region" tabindex="0" aria-label="'+escape(aria)+'"><table>'
            '<thead><tr>'+''.join(f'<th scope="col">{escape(h)}</th>' for h in headings)+
            '</tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>')


def _row(cells):
    return '<tr>'+''.join(f'<td>{cell}</td>' for cell in cells)+'</tr>'


def _link(query,sensor,days,cursor=None):
    values={**query,"sensor":sensor,"rh_days":days}
    if cursor is not None:
        values.update(rh_before_at=cursor[0],rh_before_id=cursor[1])
    return "/admin/?"+escape(urlencode(values),quote=True)+"#reason-history"


def render_admin_reason_history(db,sensor,*,as_of,days="7",cursor=None,query=None):
    """Read and render on the existing authenticated dashboard only."""
    query=query or {}
    out=['<section class="detail reason-history" id="reason-history" aria-labelledby="reason-history-title">',
         '<h2 id="reason-history-title">이상 사유별 판정 이력</h2>',
         '<p class="muted">상단의 현재 판정과 별개로 마지막 영속 저장 평가를 표시합니다. '
         '활성 사유 없음은 센서 정상 확정이 아니며, 조회 실패나 시간 경과만으로 회복하지 않습니다. '
         '모든 시각은 KST입니다.</p>']
    try:
        history=read_admin_reason_history(db,sensor,as_of=as_of,days=days,cursor=cursor)
        status=history["status"]
        if status!="AVAILABLE":
            message={"NOT_CONNECTED":"이상 사유 이력 저장 기능 미연결 또는 아직 테이블 없음",
                     "NOT_EVALUATED":"이 센서의 영속 평가 기록 없음",
                     "UNAVAILABLE":"이력 저장 구조 또는 규칙 버전 미확인 · 기존 기록 보존"}[status]
            return "".join(out)+f'<p class="history-warnings">{escape(message)}</p></section>'
        checker=SourceCheck(db,sensor)
        out.append(f'<p>마지막 저장 평가: <strong>{_time(history["evaluated_at"])}</strong></p>')
        out.append('<h3>기록상 미종료 사유 (기간 필터와 독립)</h3>')
        active=[]
        for row in history["active"]:
            initial=row["initial"]
            confirmed=row["confirmed"]
            state=escape(label(CERTAINTY,row["certainty"]))
            reason=label(UNCONFIRMED_REASONS,row.get("unconfirmed_reason"),"")
            if reason:
                state+="<small>"+escape(reason)+"</small>"
            active.append(_row((_scope(row),state,_time(row["first_detected_at"]),
                _time(row["last_confirmed_at"]),_time(row["last_evaluated_at"]),
                duration(row["first_detected_at"],row["last_evaluated_at"]),
                _detail(confirmed,row,checker,"최근 확인 근거")+_detail(initial,row,checker,"최초 활성 근거"))))
        if active:
            out.append(_table(("사유","저장 판정","최초 감지","최근 확인","최근 재평가",
                               "기록상 유지 기간","실측값·기준·버전·근거"),active,"미종료 사유"))
        else:
            out.append('<p class="muted">마지막 영속 평가 기준 미종료 사유 기록 없음 (현재 정상 여부와 별개)</p>')
        hidden={**query,"sensor":sensor}
        fields=''.join(f'<input type="hidden" name="{escape(str(k),quote=True)}" value="{escape(str(v),quote=True)}">'
                       for k,v in hidden.items())
        choices=''.join(f'<option value="{key}"'+(' selected' if days==key else '')+'>'+escape(name)+'</option>'
                        for key,name in PERIODS.items())
        out.append('<h3>사유 변경 기록</h3><form class="reason-history-form" method="get" action="/admin/#reason-history" '
                   'aria-label="이상 사유 이력 기간 조회">'+fields+'<label for="rh-days">기간</label>'
                   '<select id="rh-days" name="rh_days">'+choices+'</select><button type="submit">기간 조회</button></form>')
        events=[]
        for row in history["events"]:
            after=row["after"]
            before=row["before"]
            action=label(ACTIONS,row["action"],"변경 유형 미확인")
            if row["action"]=="CLEARED":
                cause=label(CAUSES,after.get("cause"),"종료 근거 미기록")
                action+=" · "+cause
            assessment=row["assessment"]
            aggregate=escape(label(STATE_NAMES,assessment.get("state"))+" / "+
                             label(NEEDS,assessment.get("recheck_need"),"미산출"))
            gap=assessment.get("field_gap_ms")
            origin=("완료 이력 없음" if assessment.get("last_completed_at") is None else
                    _time(assessment["last_completed_at"])+" · 공백 "+_ms(gap))
            evidence=_detail(before,row,checker,"변경 전 사유 근거")+_detail(after,row,checker,"변경 후/종료 근거")
            events.append(_row((_time(row["evaluated_at"]),_scope(row),escape(action),
                _time(row["first_detected_at"]),duration(row["first_detected_at"],row["evaluated_at"])
                if row["action"]=="CLEARED" else "—",aggregate,origin,evidence)))
        if events:
            out.append(_table(("기록 시각","사유","변경","최초 감지","종료까지 기록 기간",
                               "당시 상태 / 필요도","당시 최종 완료 / 공백","저장된 변경 근거"),
                              events,"사유 변경 기록"))
        else:
            out.append('<p class="muted">선택한 기간/페이지에 저장된 변경 기록 없음</p>')
        if cursor is not None:
            out.append(f'<a href="{_link(query,sensor,days)}">최신 기록으로</a> ')
        if history["next_cursor"] is not None:
            out.append(f'<a href="{_link(query,sensor,days,history["next_cursor"])}">이전 기록 더 보기</a>')
        out.append('<p class="muted">페이지당 최대 '+str(PAGE_SIZE)+'건 · 원본 확인은 저장된 참조만 대상으로 합니다. '
                   '원본 없음은 삭제 확정이 아니며 보존된 판정 요약을 그대로 표시합니다. '
                   '게임 보상·추첨 및 운영 Gate의 변경 이력은 별도 Backend 기록입니다.</p>')
        return "".join(out)+"</section>"
    except (sqlite3.OperationalError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        # Isolate this optional history panel from existing actual sensor views.
        return "".join(out[:3])+'<p class="history-warnings">사유 이력 조회 불가 · 기존 기록 보존</p></section>'
