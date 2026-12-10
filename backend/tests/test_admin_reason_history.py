"""Read-only Admin projection tests; independent of writer PR merge."""
import asyncio
import base64
import json
import os
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import FastAPI

from admin_reason_history import (
    PAGE_SIZE, SourceCheck, parse_history_query, read_admin_reason_history, render_admin_reason_history,
)
from admin_sensor_view import create_admin_router
from sensor_analysis.history import history_row_fingerprint

NOW=datetime(2026,12,10,4,tzinfo=timezone.utc)
SENSOR="sensor 01"
OTHER="sensor 02"
KEY="direct:DIRECT_STALE"


def stamp(delta=0):
    return (NOW+timedelta(seconds=delta)).isoformat(timespec="microseconds")


def direct_proof():
    return {"reason_key":KEY,"code":"DIRECT_STALE","mode":"direct","metric":None,
            "need":"HIGH","state":"CAUTION","activated_at":None,"confirmed_at":stamp(-300),
            "rule_version":"v-saved-rule","config_version":"v-saved-config",
            "config":{"direct_stale_seconds":3600},
            "evidence":{"last_measured_at":stamp(-3900),"checked_at":stamp(-300),
                        "coverage_end_at":stamp(-300),"age_ms":3600000,
                        "threshold_seconds":3600,"latest_available":True,
                        "window_has_measurement":False}}


def get(app,params=None,auth=None):
    # Actual framework routing/auth using only the project's existing FastAPI
    # dependency and stdlib ASGI messages (no optional httpx required).
    headers=[]
    if auth:
        headers.append((b"authorization",b"Basic "+base64.b64encode(":".join(auth).encode())))
    scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.3"},
           "http_version":"1.1","method":"GET","scheme":"http","path":"/admin/",
           "raw_path":b"/admin/","root_path":"","query_string":urlencode(params or {}).encode(),
           "headers":headers,"client":("127.0.0.1",12345),"server":("localhost",80)}
    messages=[]
    async def receive():
        return {"type":"http.request","body":b"","more_body":False}
    async def send(message):
        messages.append(message)
    asyncio.run(app(scope,receive,send))
    start=next(m for m in messages if m["type"]=="http.response.start")
    body=b"".join(m.get("body",b"") for m in messages if m["type"]=="http.response.body")
    return start["status"], {k.decode():v.decode() for k,v in start["headers"]},body.decode("utf-8")


class AdminReasonHistoryTest(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"history.sqlite3"
        with closing(sqlite3.connect(self.path)):
            pass

    def initialize(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            # The writer v1 contract. Deliberately only fixture rows, no dependency
            # on an unmerged writer module, API or production data.
            db.executescript("""
                CREATE TABLE analysis_reason_evaluations(sensor_id TEXT PRIMARY KEY,
                    evaluated_at TEXT,store_version TEXT);
                CREATE TABLE analysis_reason_episodes(episode_id INTEGER PRIMARY KEY,
                    sensor_id TEXT,reason_key TEXT,code TEXT,mode TEXT,metric TEXT,
                    first_detected_at TEXT,last_confirmed_at TEXT,last_evaluated_at TEXT,
                    cleared_at TEXT,certainty TEXT,initial_json TEXT,confirmed_json TEXT,recovery_json TEXT);
                CREATE TABLE analysis_reason_events(event_id INTEGER PRIMARY KEY,
                    episode_id INTEGER,sensor_id TEXT,evaluated_at TEXT,action TEXT,
                    before_json TEXT,after_json TEXT,assessment_json TEXT);
            """)

    def mark(self,sensor=SENSOR,version="analysis-reason-history-1",delta=0):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT OR REPLACE INTO analysis_reason_evaluations VALUES(?,?,?)",
                       (sensor,stamp(delta),version))

    def episode(self,id_=1,*,sensor=SENSOR,data=None,certainty="CONFIRMED",start=-3600,confirmed=-60,
                cleared=None):
        data=direct_proof() if data is None else data
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO analysis_reason_episodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (id_,sensor,data["reason_key"],data["code"],data["mode"],data["metric"],
                 stamp(start),None if confirmed is None else stamp(confirmed),stamp(0 if cleared is None else cleared),
                 None if cleared is None else stamp(cleared),certainty,json.dumps(data),json.dumps(data),None))

    def event(self,id_,episode=1,*,sensor=SENSOR,delta=-60,action="ACTIVATED",before=None,after=None):
        if after is None:
            after=direct_proof()
        summary={"state":"CAUTION","recheck_need":"HIGH","last_completed_at":None,
                 "field_gap_ms":None,"operation":"NOT_INTEGRATED","insufficient_data":True}
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO analysis_reason_events VALUES(?,?,?,?,?,?,?,?)",
                (id_,episode,sensor,stamp(delta),action,json.dumps(before) if before is not None else None,
                 json.dumps(after),json.dumps(summary)))

    def read(self,**kwargs):
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory=sqlite3.Row
            result=read_admin_reason_history(db,SENSOR,as_of=NOW,**kwargs)
        self.assertEqual(before,self.path.read_bytes())
        return result

    def html(self,**kwargs):
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            result=render_admin_reason_history(db,SENSOR,as_of=NOW,**kwargs)
        self.assertEqual(before,self.path.read_bytes())
        return result

    def seed(self):
        self.initialize()
        self.mark()
        self.episode()
        self.event(1)

    def test_absent_writer_tables_safe_and_read_only(self):
        self.assertEqual("NOT_CONNECTED",self.read()["status"])
        html=self.html()
        self.assertIn("미연결",html)
        self.assertNotIn("정상 확정</td>",html)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual([],db.execute("SELECT name FROM sqlite_master").fetchall())

    def test_initialized_empty_is_not_evaluated_then_evaluated_empty(self):
        self.initialize()
        self.assertEqual("NOT_EVALUATED",self.read()["status"])
        self.mark()
        self.assertEqual("AVAILABLE",self.read()["status"])
        self.assertIn("미종료 사유 기록 없음 (현재 정상 여부와 별개)",self.html())

    def test_version_mismatch_partial_schema_and_corrupt_json_dont_break_dashboard(self):
        self.initialize()
        self.mark(version="future")
        self.assertIn("구조 또는 규칙 버전 미확인",self.html())
        self.mark()
        self.episode()
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE analysis_reason_episodes SET confirmed_json='not-json'")
        self.assertIn("사유 이력 조회 불가",self.html())
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DROP TABLE analysis_reason_events")
        self.assertEqual("UNAVAILABLE",self.read()["status"])

    def test_active_episode_times_threshold_and_original_saved_versions(self):
        self.seed()
        html=self.html()
        for term in ("Direct 장시간 미갱신","기록상 활성","2026-12-10 12:00:00",
                     "2026-12-10 12:59:00","2026-12-10 13:00:00","3600.000초",
                     "3600초","v-saved-rule","v-saved-config","1시간 0분 0초"):
            self.assertIn(term,html)
        self.assertIn("완료 이력 없음",html)

    def test_unconfirmed_preserves_distinct_times_and_no_false_recovery(self):
        self.initialize()
        self.mark()
        self.episode(certainty="UNCONFIRMED",confirmed=None)
        self.event(1,action="UNCONFIRMED",before=direct_proof(),after={"certainty":"UNCONFIRMED"})
        html=self.html()
        self.assertIn("확인 보류 · 기존 근거 유지",html)
        self.assertIn("확인 보류 · 기존 활성 근거 보존",html)
        self.assertNotIn("새 유효 Direct 측정",html)

    def test_promotion_and_actual_recovery_show_distinct_recorded_causes(self):
        self.initialize()
        self.mark()
        self.episode(certainty="CLEARED",start=-400,cleared=-60)
        self.event(1,delta=-60,action="CLEARED",before=direct_proof(),
                   after={"cause":"PROMOTED_TO_DIRECT_STALE",
                          "evidence":{"age_ms":3600000},"config":{"direct_stale_seconds":3600}})
        self.episode(2,certainty="CLEARED",start=-300,cleared=-20)
        self.event(2,episode=2,delta=-20,action="CLEARED",before=direct_proof(),
                   after={"cause":"NEW_VALID_DIRECT","evidence":{"age_ms":2000}})
        html=self.html()
        self.assertIn("사유 종료 · 장시간 미갱신으로 승격",html)
        self.assertIn("사유 종료 · 새 유효 Direct 측정",html)
        self.assertIn("0시간 4분 40초",html)

    def test_period_and_sensor_scope_and_open_episodes_independent(self):
        self.initialize()
        self.mark()
        self.mark(OTHER)
        self.episode(start=-10*86400)
        self.episode(2,sensor=OTHER)
        self.event(1,delta=-10*86400)
        self.event(2,delta=-60)
        self.event(3,episode=2,sensor=OTHER)
        # Corrupt cross-sensor event references must not show foreign data.
        self.event(4,episode=2,sensor=SENSOR)
        self.assertEqual([2],[e["event_id"] for e in self.read()["events"]])
        self.assertEqual([2,1],[e["event_id"] for e in self.read(days="30")["events"]])
        self.assertEqual(1,len(self.read()["active"]))

    def test_keyset_pagination_equal_timestamps_without_duplicates(self):
        self.seed()
        for i in range(2,PAGE_SIZE+5):
            self.event(i,delta=-60)
        first=self.read()
        second=self.read(cursor=first["next_cursor"])
        ids=[e["event_id"] for e in first["events"]+second["events"]]
        self.assertEqual(list(range(PAGE_SIZE+4,0,-1)),ids)
        self.assertIsNone(second["next_cursor"])
        html=self.html(query={"need":"HIGH","sort":"need"})
        self.assertIn("이전 기록 더 보기",html)
        self.assertIn("need=HIGH",html)
        self.assertIn("rh_before_id=",html)
        self.assertIn("최신 기록으로",self.html(cursor=first["next_cursor"]))

    def test_raw_reference_presence_then_absence_preserves_summary(self):
        self.initialize()
        self.mark()
        data=direct_proof()
        key=json.dumps(["direct-analysis-v1",SENSOR,stamp(-7200),stamp(-300)])
        data["evidence"]["window_key"]=key
        self.episode(data=data)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE history_sync_pages(window_key,page_number,rows_json,next_cursor)")
            db.execute("INSERT INTO history_sync_pages VALUES(?,?,?,?)",(key,1,"[]",None))
        self.assertIn("원본 페이지 연결 확인",self.html())
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM history_sync_pages")
        html=self.html()
        self.assertIn("원본 페이지 없음 · 미보존/누락 여부 미확인",html)
        self.assertIn("3600.000초",html)

    def test_quality_evidence_original_fingerprint_and_missing_page(self):
        self.initialize()
        self.mark()
        raw={"sensor":SENSOR,"mode":"mobile","timestamp":1,"temp":-50}
        fp=history_row_fingerprint(raw)
        entry={"reason_key":"mobile:TEMP:PERSISTENT_MEASUREMENT_ERROR",
               "code":"PERSISTENT_MEASUREMENT_ERROR","mode":"mobile","metric":"TEMP",
               "rule_version":"stored-quality","config_version":"stored-version",
               "evidence":{"samples":[{"measured_at":stamp(-120),"evaluated_at":stamp(-60),
                            "fingerprints":[fp],"errors":["READ_FAILURE"],"value":"-50","valid":False}],
                           "threshold":{"required_samples":3,"error_window_seconds":600},
                           "current_metric_policy":{"min":-40,"max":85}}}
        self.episode(data=entry)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE direct_history_assessments(fingerprint,window_key,page_number,sensor,mode)")
            db.execute("INSERT INTO direct_history_assessments VALUES(?,?,?,?,?)",(fp,"key",1,SENSOR,"mobile"))
            db.execute("CREATE TABLE history_sync_pages(window_key,page_number,rows_json,next_cursor)")
            db.execute("INSERT INTO history_sync_pages VALUES(?,?,?,?)",("key",1,json.dumps([raw]),None))
        self.assertIn("최초 저장 원본 측정 확인",self.html())
        self.assertIn("-50 °C",self.html())
        self.assertIn("600초",self.html())
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM history_sync_pages")
        html=self.html()
        self.assertIn("최초 저장 원본 페이지 없음",html)
        self.assertIn("-50 °C",html)

    def test_negative_summary_and_exact_sessions_hide_user_and_raw_fields(self):
        self.initialize()
        self.mark()
        proof={"reason_key":"ble:BLE_NO_OBSERVATION_REPEATED","code":"BLE_NO_OBSERVATION_REPEATED",
               "mode":"ble","metric":None,"rule_version":"v","config_version":"c",
               "evidence":{"negative_count":3,"threshold":{"window_seconds":86400,"events":2,
                             "same_user_interval_seconds":21600},"source_refs":"SUMMARY_ONLY",
                             "raw":"SECRET_PACKET","user_id":"PRIVATE_USER","token":"PRIVATE_TOKEN"}}
        self.episode(data=proof)
        self.assertIn("개별 원세션 참조 미연결",self.html())
        proof["evidence"].update(source_refs="VERIFIED_SESSION_PROOF",
            sessions=[{"session_id":"session<1>","performed_at":stamp(-100),
                       "stored_at":stamp(-99),"verified_at":stamp(-98),"qualified_scan_ms":70000,
                       "required_scan_ms":70000,"user_id":"PRIVATE_USER","token":"PRIVATE_TOKEN"}],
            independence={"different_users":True,"actual_interval_ms":100000})
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE attempts(session_id,sensor_id)")
            db.execute("INSERT INTO attempts VALUES(?,?)",("session<1>",SENSOR))
            db.execute("UPDATE analysis_reason_episodes SET confirmed_json=?",(json.dumps(proof),))
        html=self.html()
        self.assertIn("session&lt;1&gt;",html)
        self.assertIn("원세션 기록 있음",html)
        self.assertIn("70.000초",html)
        self.assertNotIn("session<1>",html)
        for secret in ("SECRET_PACKET","PRIVATE_USER","PRIVATE_TOKEN"):
            self.assertNotIn(secret,html)

    def test_history_query_rejects_invalid_cursor(self):
        self.assertIsNone(parse_history_query("7",None,None))
        self.assertEqual((stamp(-1),2),parse_history_query("ALL",stamp(-1),2))
        for params in (("0",None,None),("7",stamp(),None),("7","bad",1),
                       ("7","2026-12-10T04:00:00",1),("7",stamp(),0),("7",stamp(),True)):
            with self.subTest(params=params),self.assertRaises(ValueError):
                parse_history_query(*params)

    def test_actual_authenticated_route_keeps_existing_sections_and_no_write(self):
        self.seed()
        app=FastAPI()
        app.include_router(create_admin_router(lambda:self.path))
        before=self.path.read_bytes()
        env={"ADMIN_ID":"local-test-admin","ADMIN_PASSWORD":"local-test-password"}
        with patch.dict(os.environ,env),patch("admin_sensor_view.datetime",wraps=datetime) as clock:
            clock.now.return_value=NOW
            status,_,_=get(app,{"sensor":SENSOR})
            self.assertEqual(401,status)
            auth=(env["ADMIN_ID"],env["ADMIN_PASSWORD"])
            status,headers,body=get(app,{"sensor":SENSOR},auth)
            self.assertEqual(200,status,body)
            self.assertIn("이상 사유별 판정 이력",body)
            self.assertIn("v-saved-rule",body)
            self.assertIn("운영 Gate",body)
            self.assertEqual("no-store",headers["cache-control"])
            self.assertIn("default-src 'none'",headers["content-security-policy"])
            status,_,body=get(app,auth=auth)
            self.assertEqual(200,status)
            self.assertNotIn("이상 사유별 판정 이력",body)
            status,_,_=get(app,{"sensor":SENSOR,"rh_before_id":1},auth)
            self.assertEqual(422,status)
        self.assertEqual(before,self.path.read_bytes())

    def test_ble_stale_ref_and_recovery_remain_readable_without_raw_observation(self):
        self.initialize()
        self.mark()
        entry={"reason_key":"ble:TIMESTAMP:BLE_DATA_STALE","code":"BLE_DATA_STALE",
               "mode":"ble","metric":"TIMESTAMP","rule_version":"saved-ble",
               "evidence":{"session_id":"ble-session","event_id":"obs-1",
                           "observed_at":stamp(-10),"measured_at":stamp(-3610),
                           "age_ms":3600000,"threshold_seconds":3600}}
        self.episode(data=entry)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE attempts(session_id,sensor_id)")
            db.execute("INSERT INTO attempts VALUES(?,?)",("ble-session",SENSOR))
            db.execute("CREATE TABLE observations(session_id,event_id,payload)")
            db.execute("INSERT INTO observations VALUES(?,?,?)",
                       ("ble-session","obs-1",'{"advertisement":"SECRET_RAW"}'))
        self.assertIn("관측 원본 행 있음",self.html())
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM observations")
        html=self.html()
        self.assertIn("참조 관측 원본 없음",html)
        self.assertIn("3600.000초",html)
        self.assertNotIn("SECRET_RAW",html)

    def test_source_check_is_cached_bounded_and_does_not_resolve_another_sensor(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE attempts(session_id,sensor_id)")
            db.execute("INSERT INTO attempts VALUES(?,?)",("other",OTHER))
            checker=SourceCheck(db,SENSOR,budget=1)
            first=checker.check("session","other")
            self.assertIn("없음",first)
            self.assertEqual(first,checker.check("session","other"))
            self.assertEqual("원본 확인 범위 제한",checker.check("session","next"))
