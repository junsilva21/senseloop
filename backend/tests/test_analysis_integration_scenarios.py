"""Cross-module scenarios using persisted test data (no Research/OCI requests).

The fixtures seed server-qualified observations and server-finalized attempts
at the storage boundary. They do not claim to test Android or API validation.
"""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from admin_sensor_view import create_admin_router
from analysis_snapshot import read_analysis_snapshot
from direct_history_pipeline import KST, collect_direct_window
from direct_temperature_dataset import read_temperature_dataset
from field_ble_quality_store import refresh_field_ble_checkpoints
from mobile_history_pipeline import collect_mobile_window
from research_map import MapClient, MapFetchError, read_map_snapshot, sync_map
from test_ble_measurement_time import binding, event
from test_sensor_read_model import HistorySource

BASE = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"


def stamp(value):
    return value.isoformat(timespec="microseconds")


def at(minutes):
    return BASE + timedelta(minutes=minutes)


def reading(measured, *, mode="direct", temp=21):
    return {"sensor": SENSOR, "mode": mode, "timestamp": measured.timestamp(), "temp": temp, "co2": 500}


def codes(row):
    return {reason["code"] for reason in row["active_reasons"]}


class SequenceSource:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.cursors = []

    def fetch_page(self, **kwargs):
        self.cursors.append(kwargs["cursor"])
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        return page


class AnalysisIntegrationScenariosTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "cross_module.sqlite3"
        self.env = patch.dict("os.environ", {"SENSELOOP_DIRECT_MAX_LAG_SECONDS":"7200"})
        self.env.start()
        self.addCleanup(self.env.stop)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
        self.session("active", "user-a", status="ACTIVE")

    def session(self, session_id, user, *, status="ACTIVE", completion=None):
        snapshot = {"sensorBinding": binding()}
        if completion is not None:
            snapshot["completion"] = completion
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO attempts VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(session_id) DO UPDATE SET status=excluded.status,snapshot=excluded.snapshot""",
                       (session_id,SENSOR,user,status,json.dumps(snapshot),stamp(BASE),None))

    def observe(self, event_id, observed, measured, *, temperature=2000,
                qualification="ACTIVE_QUALIFIED", phase="ACTIVE"):
        evidence = event(event_id, observed, measured, temperature=temperature, phase=phase)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("active",event_id,json.dumps(evidence),qualification,None))

    def collect(self, end, rows, *, mode="direct", start=None, checked=None):
        source = rows if hasattr(rows, "fetch_page") else HistorySource(rows)
        fn = collect_direct_window if mode=="direct" else collect_mobile_window
        return fn(self.path, source, sensor=SENSOR, start=start or end-timedelta(hours=2),
                  end=end, clock=lambda: checked or end)

    def row(self, now):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            result=read_analysis_snapshot(db, sensors=(SENSOR,), clock=lambda:now)["sensors"][SENSOR]
        self.assertEqual(before,self.path.read_bytes())
        return result

    def admin_row(self, now):
        endpoint=create_admin_router(lambda:self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime",wraps=datetime) as clock:
            clock.now.return_value=now
            html=endpoint(sensor=SENSOR,_=None).body.decode()
        return html.split('aria-label="센서 상태 목록"',1)[1].split("</tr>",2)[1]

    def refresh(self, now):
        return refresh_field_ble_checkpoints(self.path,as_of=now)

    def test_ble_quality_recovery_does_not_clear_direct_stale(self):
        self.assertTrue(self.collect(BASE,[reading(at(-90))]).complete)
        for minute in (1,2,3):
            self.observe(f"err-{minute}",at(minute),at(minute),temperature=-5000)
        self.refresh(at(4))
        failed=self.row(at(4))
        self.assertEqual(("INSPECTION_CANDIDATE","HIGH"), (failed["state"],failed["recheck_need"]))
        self.assertEqual({"DIRECT_STALE","MEASUREMENT_ERROR","PERSISTENT_MEASUREMENT_ERROR"},codes(failed))
        for minute in (5,6,7):
            self.observe(f"normal-{minute}",at(minute),at(minute))
        self.refresh(at(8))
        recovered=self.row(at(8))
        self.assertEqual(("CAUTION","HIGH"),(recovered["state"],recovered["recheck_need"]))
        self.assertEqual({"DIRECT_STALE"},codes(recovered))
        self.assertTrue(recovered["field"]["no_completion_history"])
        self.assertIn("Direct 장시간 미갱신",self.admin_row(at(8)))
        self.assertTrue(self.collect(at(9),[reading(at(8))]).complete)
        fresh=self.row(at(9))
        self.assertEqual(set(),codes(fresh))
        # Known-problem/other sources are not complete; not arbitrary NORMAL.
        self.assertEqual(("PENDING",None),(fresh["state"],fresh["recheck_need"]))

    def test_research_outage_pending_and_completed_are_independent_events(self):
        self.collect(BASE,[reading(at(-90))])
        self.observe("positive",at(5),at(5))
        self.refresh(at(6))
        self.assertFalse(self.collect(at(7),TimeoutError()).complete)
        pending={"receivedAt":stamp(at(7)),"storedAt":stamp(at(7)),
                 # A submitted but unfinalized snapshot must not clear the gap.
                 "completedAt":stamp(at(7))}
        self.session("active","user-a",status="COMPLETION_PENDING",completion=pending)
        row=self.row(at(8))
        self.assertFalse(row["direct"]["latest_available"])
        self.assertEqual({"DIRECT_STALE"},codes(row))
        self.assertIsNone(row["field"]["field_gap_ms"])
        self.assertEqual(stamp(at(5)),row["field"]["last_qualified_ble_observed_at"])
        self.session("active","user-a",status="COMPLETED",
                     completion={**pending,"verifiedAt":stamp(at(9)),"completedAt":stamp(at(9))})
        completed=self.row(at(9))
        self.assertEqual(0,completed["field"]["field_gap_ms"])
        self.assertEqual({"DIRECT_STALE"},codes(completed))
        self.assertFalse(completed["direct"]["latest_available"])
        self.collect(at(10),[reading(at(9))])
        restored=self.row(at(10))
        self.assertTrue(restored["direct"]["latest_available"])
        self.assertEqual(set(),codes(restored))
        self.assertEqual(60_000,restored["field"]["field_gap_ms"])
        self.assertEqual(stamp(at(9)),restored["field"]["last_completed_at"])

    def test_late_observation_replay_cannot_move_latest_evidence_or_final_completion_back(self):
        self.collect(BASE,[reading(at(-1))])
        self.observe("old",at(1),at(-60))
        self.refresh(at(2))
        self.assertIn("BLE_DATA_STALE",codes(self.row(at(2))))
        self.observe("fresh",at(5),at(5))
        self.refresh(at(6))
        self.session("active","user-a",status="COMPLETED",
                     completion={"receivedAt":stamp(at(6)),"storedAt":stamp(at(6)),
                                 "verifiedAt":stamp(at(7)),"completedAt":stamp(at(7))})
        before=self.row(at(8))
        self.assertNotIn("BLE_DATA_STALE",codes(before))
        self.observe("delayed-past",at(3),at(-90))
        self.refresh(at(9))
        after=self.row(at(9))
        self.assertEqual(stamp(at(5)),after["field"]["last_qualified_ble_observed_at"])
        self.assertEqual(stamp(at(5)),after["field"]["ble_measurement_at"])
        self.assertNotIn("BLE_DATA_STALE",codes(after))
        self.assertEqual(before["field"]["last_completed_at"],after["field"]["last_completed_at"])
        self.assertEqual(120_000,after["field"]["field_gap_ms"])

    def negative(self, session, user, performed):
        # Legacy 75s strict evidence remains accepted in either baseline.
        completed=performed+timedelta(seconds=1)
        self.session(session,user,status="COMPLETED",completion={
            "storedAt":stamp(completed),"verifiedAt":stamp(completed),"completedAt":stamp(completed),
            "submission":{"outcomeClaim":"NEGATIVE_COMPLETE","qualifiedNegativeScanMs":75_000,
                          "conditionMetOffsetMs":75_000,
                          "activeAnchorAt":stamp(performed-timedelta(seconds=75))},
        })
        return completed

    def test_independent_negative_evidence_six_hour_boundary_and_recovery(self):
        performed=at(5)
        self.negative("strict-1","user-a",performed)
        self.refresh(at(6))
        first=self.row(at(6))
        self.assertEqual({"BLE_NO_OBSERVATION_SINGLE"},codes(first))
        just_before=performed+timedelta(hours=6)-timedelta(milliseconds=1)
        self.negative("strict-before","user-a",just_before)
        self.refresh(just_before+timedelta(seconds=2))
        self.assertEqual({"BLE_NO_OBSERVATION_SINGLE"},codes(self.row(just_before+timedelta(seconds=2))))
        boundary=performed+timedelta(hours=6)
        final=self.negative("strict-boundary","user-a",boundary)
        self.refresh(final+timedelta(seconds=1))
        repeated=self.row(final+timedelta(seconds=1))
        self.assertEqual(("INSPECTION_CANDIDATE","HIGH"),(repeated["state"],repeated["recheck_need"]))
        self.assertEqual({"BLE_NO_OBSERVATION_REPEATED"},codes(repeated))
        # GPS_PENDING GHOST exclusion and SESSION_ONLY are not recovery evidence.
        pre=final+timedelta(seconds=5)
        self.observe("pre-active",pre,pre,qualification="PRE_ACTIVE_GHOST_EXCLUSION",phase="GPS_PENDING")
        limited=final+timedelta(seconds=6)
        self.observe("session-only",limited,limited,qualification="SESSION_ONLY")
        self.refresh(final+timedelta(seconds=7))
        self.assertEqual({"BLE_NO_OBSERVATION_REPEATED"},codes(self.row(final+timedelta(seconds=7))))
        positive=final+timedelta(seconds=8)
        self.observe("recovered",positive,positive)
        self.refresh(positive+timedelta(seconds=1))
        restored=self.row(positive+timedelta(seconds=1))
        self.assertNotIn("BLE_NO_OBSERVATION_REPEATED",codes(restored))
        self.assertEqual(stamp(final),restored["field"]["last_completed_at"])

    def test_temperature_day_remains_independent_of_mobile_and_map_failures(self):
        day=(BASE.astimezone(KST).date()-timedelta(days=1))
        first=datetime.combine(day,datetime.min.time(),tzinfo=KST).astimezone(timezone.utc)
        last=first+timedelta(days=1)
        raw=reading(first+timedelta(hours=1))
        partial=SequenceSource({"rows":[raw],"next_cursor":"rest"},TimeoutError())
        self.assertFalse(self.collect(last,partial,start=first,checked=BASE).complete)
        def dataset(now):
            with closing(sqlite3.connect(self.path)) as db:
                return read_temperature_dataset(db,day,evaluated_at=now,sensors=(SENSOR,))
        partial_data=dataset(BASE)
        self.assertFalse(partial_data.complete)
        resume=SequenceSource({"rows":[],"next_cursor":None})
        self.assertTrue(self.collect(last,resume,start=first,checked=at(1)).complete)
        self.assertEqual(["rest"],resume.cursors)
        complete=dataset(at(1))
        self.assertTrue(complete.complete)
        self.assertEqual(1,complete.independent_count)
        self.collect(last,[reading(first+timedelta(hours=1),mode="mobile",temp=66)],
                     mode="mobile",start=first,checked=at(2))
        client=Mock(spec=MapClient)
        client.fetch.side_effect=MapFetchError("HTTP_503","120")
        self.assertEqual("FAILED",sync_map(self.path,client,clock=lambda:at(3)).status)
        final=dataset(at(4))
        self.assertEqual(complete.dataset_version,final.dataset_version)
        self.assertEqual(complete.records,final.records)
        self.assertTrue(final.complete)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual("FAILED",read_map_snapshot(db)["status"])

    def test_existing_reader_snapshot_is_consistent_during_checkpoint_publish(self):
        # WAL fixture permits a writer while an already-open reader sees a fixed snapshot.
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual("wal",db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.observe("stale",at(1),at(-60))
        self.refresh(at(2))
        with closing(sqlite3.connect(self.path)) as view:
            view.execute("BEGIN")
            before=read_analysis_snapshot(view,sensors=(SENSOR,),clock=lambda:at(8))["sensors"][SENSOR]
            self.assertIn("BLE_DATA_STALE",codes(before))
            self.observe("fresh",at(5),at(5))
            self.refresh(at(6))
            during=read_analysis_snapshot(view,sensors=(SENSOR,),clock=lambda:at(8))["sensors"][SENSOR]
            self.assertEqual(before,during)
            self.assertTrue(view.in_transaction)
            view.rollback()
        after=self.row(at(8))
        self.assertNotIn("BLE_DATA_STALE",codes(after))
        self.assertEqual(stamp(at(5)),after["field"]["ble_measurement_at"])


if __name__=="__main__":
    unittest.main()
