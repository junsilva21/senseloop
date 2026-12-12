"""Read-only selected sensor details and separation of claims from server facts."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from admin_field_missions import render_field_mission_details, pseudonym
from admin_sensor_view import create_admin_router

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"


def stamp(delta=0):
    return (NOW + timedelta(seconds=delta)).isoformat(timespec="microseconds")


class AdminFieldMissionsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "db.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY, user_id, sensor_id, status,
                   reason, started_at, snapshot, core_version, gps_deadline, gps_at,
                   active_deadline, submission_deadline, gps_request);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                   PRIMARY KEY(session_id,event_id));
            """)

    def mission(self, session, state, *, sensor=SENSOR, reason=None, completion=None,
                started=0, gps=True):
        snapshot = {"grade":"HIDDEN_START_GRADE", "recommendationScore": "HIDDEN_SCORE",
                    "token":"PRIVATE_TOKEN", "sensorBinding": {"labId":sensor, "latitude":"PRIVATE_COORD"},
                    "settings":{"ruleVersion":"rule-1", "minScanMs":30000,
                                "startRadiusMeters":50, "startAccuracyMeters":30}}
        if completion is not None:
            snapshot["completion"] = completion
        gps_request = json.dumps({"requestId":"PRIVATE_REQUEST", "latitude":"PRIVATE_COORD",
                                  "measuredAt":stamp(-1), "accuracyMeters":12, "fixAgeMs":1000}) if gps else None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (session,"PRIVATE_USER",sensor,state,reason,stamp(started),json.dumps(snapshot),
                        "core-v2",stamp(180),stamp(1) if gps else None,
                        stamp(301) if gps else None,stamp(901) if gps else None,gps_request))

    def observation(self, session, event_id, *, qualification="ACTIVE_QUALIFIED",
                    reason=None, second=20, raw=None, **extra):
        payload = {"sensorId":SENSOR, "observedAt":stamp(second), "measuredAt":stamp(second-1),
                   "phase":"ACTIVE", "targetObserved":True, "packetParsed":True,
                   "distanceMeters":12, "accuracyMeters":8,
                   "advertisement":{"rawData":"PRIVATE_PACKET","mac":"PRIVATE_MAC"}, **extra}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       (session,event_id,json.dumps(payload) if raw is None else raw,qualification,reason))

    @staticmethod
    def completion(*, outcome="OBSERVED_COMPLETE", done=True):
        result = {"receivedAt":stamp(60.100001), "storedAt":stamp(60.200002),
                  "submission":{"outcomeClaim":outcome, "totalValidScanMs":75000,
                                "qualifiedNegativeScanMs":75000 if outcome=="NEGATIVE_COMPLETE" else 0,
                                "miningActiveMs":75000, "conditionMetOffsetMs":75000,
                                "evidencePersistedOffsetMs":75000, "gpsIntervals":[{}],
                                "researchUploads":[{"status":"SUCCEEDED","recordId":"PRIVATE_RECORD"},
                                                   {"status":"UNKNOWN", "sender":"PRIVATE_SENDER"}]}}
        if done:
            result.update(verifiedAt=stamp(60.300003),completedAt=stamp(60.400004),
                          reward={"monster":{"grade":"NORMAL","element":"EARTH","instanceId":"PRIVATE_INSTANCE"},
                                  "grants":[{"type":"COLLECTION_SUCCESS","amountUnits":5000000}],
                                  "cooldownUntil":stamp(60.400004 + 30 * 60)})
        return result

    def details(self, sensor=SENSOR):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            html = render_field_mission_details(db,sensor)
        self.assertEqual(before,self.path.read_bytes())
        return html

    def test_four_completion_times_and_awarded_reward(self):
        self.mission("completed","COMPLETED",completion=self.completion())
        html = self.details()
        for label, time in (("최초 서버 수신","13:01:00.100001"), ("영속 저장 기록","13:01:00.200002"),
                            ("검증 완료 기록","13:01:00.300003"), ("최종 보상 확정","13:01:00.400004")):
            self.assertIn(f"{label}</dt><dd>2026-12-10 {time}",html)
        self.assertIn("서버 최종 완료 · 관측 완료",html)
        self.assertIn("수집 성공: 5000000 내부 단위",html)
        self.assertIn("일반 유효 스캔 기준(원세션)</dt><dd>30000 ms",html)
        self.assertIn("SUCCEEDED 1건",html)
        self.assertIn("UNKNOWN 1건",html)

    def test_pending_and_failed_claims_do_not_confirm_reward_or_gap(self):
        for state in ("COMPLETION_PENDING","REWARD_PENDING","FAILED","SUBMISSION_GRACE"):
            self.mission(state,state,reason="OBSERVATION_EVIDENCE_INCOMPLETE",
                         completion=self.completion(outcome="NEGATIVE_COMPLETE",done=False))
        html=self.details()
        self.assertEqual(4,html.count("최종 완료 미확정"))
        self.assertEqual(4,html.count("미확정 · 보상 미표시"))
        self.assertIn("단말 완료 주장</dt><dd>엄격 미수신 완료",html)
        self.assertNotIn("서버 최종 완료 · 엄격 미수신 완료",html)
        self.assertNotIn("확정 몬스터:",html)

    def test_negative_completion_is_separate_from_observation_and_upload(self):
        self.mission("negative","COMPLETED",completion=self.completion(outcome="NEGATIVE_COMPLETE"))
        html = self.details()
        self.assertIn("서버 최종 완료 · 엄격 미수신 완료",html)
        self.assertIn("엄격 미수신 누적(제출)</dt><dd>75000 ms",html)
        self.assertIn("저장된 관측 0건",html)
        self.assertIn("SenseLoop 최종 완료와 독립",html)

    def test_observation_categories_payload_claims_and_server_reasons(self):
        self.mission("active","ACTIVE")
        self.observation("active","qualified",packetParsed=False)
        self.observation("active","session",qualification="SESSION_ONLY",second=21)
        self.observation("active","pre",qualification="PRE_ACTIVE_GHOST_EXCLUSION",phase="GPS_PENDING",second=22)
        self.observation("active","unqualified",qualification="UNQUALIFIED",targetObserved=False,second=23)
        self.observation("active","rejected",qualification=None,reason="OBSERVATION_TIME_INVALID",second=24)
        html=self.details()
        for label in ("ACTIVE 적격 1건","세션 전용 (분석 회복 근거 제외) 1건",
                      "GPS_PENDING GHOST 제외 전용 1건","미적격 1건","서버 제외 1건",
                      "OBSERVATION_TIME_INVALID","파싱 주장","개별 관측의 서버 수신·영속 저장 시각은 현재 미기록"):
            self.assertIn(label,html)
        self.assertIn("저장된 관측 5건",html)

    def test_bounded_recent_observations_and_full_counts(self):
        self.mission("active","ACTIVE")
        for n in range(25):
            self.observation("active",f"event-{n:02d}",second=n)
        html=self.details()
        self.assertIn("저장된 관측 25건",html)
        self.assertIn("최근 20건 / 전체 25건",html)
        self.assertIn("event-24",html)
        self.assertNotIn("event-00",html)

    def test_recent_twenty_boundary_preserves_microsecond_order(self):
        self.mission("active", "ACTIVE")
        for n in range(19):
            self.observation("active", f"newer-{n:02d}", second=21+n)
        # julianday would treat these as equal and select a-old by event id.
        self.observation("active", "a-old", observedAt=stamp(20.000100))
        self.observation("active", "z-new", observedAt=stamp(20.000200))
        html = self.details()
        self.assertIn("최근 20건 / 전체 21건", html)
        self.assertIn("z-new", html)
        self.assertIn("13:00:20.000200", html)
        self.assertNotIn("a-old", html)

    def test_same_instant_different_offsets_tie_by_event_id_invalid_last(self):
        self.mission("active", "ACTIVE")
        self.observation("active", "z-equal", observedAt="2026-12-10T13:00:20.000200+09:00")
        self.observation("active", "a-equal", observedAt="2026-12-10T04:00:20.000200+00:00")
        self.observation("active", "older", observedAt=stamp(20.000100))
        self.observation("active", "invalid", observedAt="2026-12-10T13:00:21")
        html = self.details()
        positions = [html.index(f"<td>{event}</td>") for event in ("a-equal", "z-equal", "older", "invalid")]
        self.assertEqual(sorted(positions), positions)

    def test_privacy_escaping_and_selected_sensor(self):
        self.mission("<script>session</script>","ACTIVE")
        self.observation("<script>session</script>","<img src=x onerror=alert(1)>")
        self.mission("other-sensor","COMPLETED",sensor="sensor 02",completion=self.completion())
        html=self.details()
        for value in ("PRIVATE_USER","PRIVATE_TOKEN","PRIVATE_COORD","PRIVATE_REQUEST",
                      "PRIVATE_PACKET","PRIVATE_MAC","HIDDEN_START_GRADE","HIDDEN_SCORE","other-sensor",
                      "<script>","<img src="):
            self.assertNotIn(value,html)
        self.assertIn("&lt;script&gt;session&lt;/script&gt;",html)
        self.assertIn(pseudonym("PRIVATE_USER"),html)

    def test_legacy_optional_fields_and_malformed_observation(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE attempts")
            db.execute("CREATE TABLE attempts(session_id,sensor_id,status,reason,started_at,snapshot)")
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?)",("legacy",SENSOR,"GPS_PENDING",None,stamp(),"{}"))
        self.observation("legacy","bad-json",raw="{broken")
        html=self.details()
        self.assertIn("GPS_PENDING",html)
        self.assertIn("승인 기록 없음",html)
        self.assertIn("bad-json",html)
        self.assertIn("미기록",html)

    def test_limit_ten_sessions_and_preserve_distinct_states(self):
        for n in range(12):
            self.mission(f"session{n:02d}", "FAILED" if n==10 else "EXPIRED" if n==11 else "CANCELLED",
                         started=n,reason="GPS_EXPIRED" if n==10 else None)
        html=self.details()
        self.assertEqual(10,html.count('<details class="detail">'))
        self.assertIn("GPS_EXPIRED",html)
        self.assertIn("EXPIRED",html)
        self.assertIn("CANCELLED",html)
        self.assertNotIn("session00",html)
        self.assertNotIn("session01",html)

    def test_admin_route_keeps_summary_and_details_only_when_selected(self):
        self.mission("finished","COMPLETED",completion=self.completion())
        endpoint=create_admin_router(lambda:self.path).routes[0].endpoint
        before=self.path.read_bytes()
        with patch("admin_sensor_view.datetime",wraps=datetime) as clock:
            clock.now.return_value=NOW+timedelta(minutes=2)
            summary=endpoint(_=None).body.decode()
            html=endpoint(sensor=SENSOR,_=None).body.decode()
        self.assertIn("최근 미션 이력",html)
        self.assertIn("현장 검증 상세",html)
        self.assertIn("finished",html)
        self.assertNotIn("현장 검증 상세",summary)
        self.assertEqual(before,self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
