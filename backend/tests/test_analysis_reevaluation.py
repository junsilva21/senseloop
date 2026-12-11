"""Independent tick, durable event queue and shared sensor evaluation."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError

from analysis_reevaluation import (
    AnalysisOwnerUnavailable, AnalysisRequestConflict, analysis_owner,
    enqueue_analysis_recheck, run_analysis_cycle,
)
from analysis_recheck_worker import main, publish_analysis
from mobile_history_pipeline import collect_mobile_window
from direct_history_pipeline import collect_direct_window
from test_sensor_read_model import HistorySource
from field_ble_quality_store import RefreshResult, STORE_VERSION, refresh_field_ble_checkpoints
from history_database import HistoryDatabaseUnavailable
from test_ble_measurement_time import binding, event

NOW=datetime(2026,12,10,4,tzinfo=timezone.utc)
SENSOR="sensor 01"
SENSOR2="sensor 02"


def stamp(time):
    return time.isoformat(timespec="microseconds")


class AnalysisReevaluationTest(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"shared.sqlite3"
        self.clock=NOW
        env=patch.dict("os.environ",{"SENSELOOP_DIRECT_MAX_LAG_SECONDS":"600"})
        env.start()
        self.addCleanup(env.stop)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)

    def move(self, seconds):
        self.clock+=timedelta(seconds=seconds)

    def cycle(self, **kwargs):
        return run_analysis_cycle(self.path,clock=lambda:self.clock,**kwargs)

    def request(self, key, *, kind="FINAL_COMPLETION", sensor=SENSOR):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return enqueue_analysis_recheck(db,sensor_id=sensor,kind=kind,event_key=key,requested_at=self.clock)

    def rows(self, query, args=()):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(query,args).fetchall()

    def update(self, query, args=()):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute(query,args)

    def insert_completion(self, session, time, sensor=SENSOR):
        snapshot={"completion":{"completedAt":stamp(time)}}
        self.update("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                    (session,sensor,"private-user","COMPLETED",json.dumps(snapshot),stamp(time),None))

    def observe(self, event_id, observed, measured, *, enqueue=False):
        item=event(event_id,observed,measured)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("s1",SENSOR,"private-user","ACTIVE",json.dumps({"sensorBinding":binding()}),stamp(observed),None))
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("s1",event_id,json.dumps(item),"ACTIVE_QUALIFIED",None))
            if enqueue:
                enqueue_analysis_recheck(db,sensor_id=SENSOR,kind="OBSERVATION",
                                         event_key=json.dumps(["s1",event_id]),requested_at=self.clock)

    def test_full_tick_is_sixty_seconds_and_gap_changes_without_history_sync(self):
        self.insert_completion("old-session", NOW-timedelta(hours=48))
        first=self.cycle()
        self.assertTrue(first.full)
        self.assertEqual(34,first.sensors)
        self.assertEqual(48*3600*1000,first.snapshot["sensors"][SENSOR]["field"]["field_gap_ms"])
        self.move(59)
        self.assertEqual("IDLE",self.cycle().status)
        self.move(1)
        second=self.cycle()
        self.assertTrue(second.full)
        self.assertEqual(48*3600*1000+60_000,second.snapshot["sensors"][SENSOR]["field"]["field_gap_ms"])
        self.assertEqual([(stamp(self.clock),)],self.rows("SELECT last_full_at FROM analysis_recheck_control"))
        self.assertEqual(34,self.rows("SELECT count(*) FROM analysis_recheck_progress")[0][0])

    def test_time_tick_detects_configured_sync_lag_without_inventing_sensor_fault(self):
        row={"sensor":SENSOR,"mode":"direct","timestamp":(NOW-timedelta(seconds=1)).timestamp(),
             "temp":21,"co2":500}
        self.assertTrue(collect_direct_window(
            self.path,HistorySource([row]),sensor=SENSOR,start=NOW-timedelta(minutes=5),
            end=NOW,clock=lambda:NOW,
        ).complete)
        with patch.dict("os.environ",{"SENSELOOP_DIRECT_MAX_LAG_SECONDS":"60"}):
            first=self.cycle().snapshot["sensors"][SENSOR]
            self.assertTrue(first["direct"]["latest_available"])
            self.move(60)
            boundary=self.cycle().snapshot["sensors"][SENSOR]
            self.assertTrue(boundary["direct"]["latest_available"])
            self.move(60)
            delayed=self.cycle().snapshot["sensors"][SENSOR]
            self.assertFalse(delayed["direct"]["latest_available"])
            self.assertEqual("HISTORY_SYNC_DELAYED",delayed["direct"]["unavailable_reason"])
            self.assertNotIn("DIRECT_STALE",{reason["code"] for reason in delayed["active_reasons"]})
            self.assertNotIn("DIRECT_DELAYED",{reason["code"] for reason in delayed["active_reasons"]})
            self.assertIsNone(delayed["recheck_need"])

    def test_publisher_is_given_refresh_error_instead_of_silent_success(self):
        self.cycle()
        self.move(1)
        self.update("UPDATE field_ble_meta SET version='unsupported'")
        self.request("final")
        called=[]
        def publish(db,snapshot,*,ble_refresh_ok,ble_refresh_error):
            called.append((ble_refresh_ok,ble_refresh_error))
        result=self.cycle(publish=publish)
        self.assertEqual([(False,"VERSION_MISMATCH")],called)
        self.assertEqual(1,result.processed)

    def test_event_requests_coalesce_and_replay_is_deduplicated_across_cycles(self):
        self.cycle()
        self.move(1)
        self.assertTrue(self.request("one"))
        self.assertFalse(self.request("one"))
        self.assertTrue(self.request("one",kind="VERIFIED_NEGATIVE"))
        self.assertTrue(self.request("three",sensor=SENSOR2))
        cycle=self.cycle()
        self.assertFalse(cycle.full)
        self.assertEqual((2,3),(cycle.sensors,cycle.processed))
        self.assertEqual({SENSOR,SENSOR2},set(cycle.snapshot["sensors"]))
        self.assertFalse(self.request("one"))
        self.assertEqual("IDLE",self.cycle().status)
        self.assertEqual(3,self.rows("SELECT count(*) FROM analysis_recheck_requests WHERE processed_at IS NOT NULL")[0][0])
        with self.assertRaises(AnalysisRequestConflict):
            self.request("one",sensor=SENSOR2)

    def test_full_tick_coalesces_due_events_without_second_evaluation(self):
        self.cycle()
        self.move(60)
        self.request("a")
        self.request("b",sensor=SENSOR2)
        calls=[]
        def publish(db,snapshot,**refresh):
            calls.append(len(snapshot["sensors"]))
        result=self.cycle(publish=publish)
        self.assertTrue(result.full)
        self.assertEqual((34,2),(result.sensors,result.processed))
        self.assertEqual([34],calls)
        self.assertEqual("IDLE",self.cycle().status)

    def test_source_transaction_rollback_does_not_enqueue_ghost_request(self):
        self.cycle()
        self.move(10)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("uncommitted",SENSOR,"user","ACTIVE","{}",stamp(self.clock),None))
            enqueue_analysis_recheck(db,sensor_id=SENSOR,kind="OBSERVATION",
                                     event_key="rolled-back",requested_at=self.clock)
            db.rollback()
            with self.assertRaises(ValueError):
                enqueue_analysis_recheck(db,sensor_id=SENSOR,kind="OBSERVATION",
                                         event_key="outside",requested_at=self.clock)
        self.assertEqual([],self.rows("SELECT * FROM analysis_recheck_requests"))
        self.assertEqual([],self.rows("SELECT * FROM attempts WHERE session_id='uncommitted'"))
        self.assertEqual("IDLE",self.cycle().status)

    def test_eligible_observation_triggers_evaluation_before_next_full_tick(self):
        self.observe("stale",NOW,NOW-timedelta(hours=1))
        first=self.cycle()
        self.assertIn("BLE_DATA_STALE",{r["code"] for r in first.snapshot["sensors"][SENSOR]["active_reasons"]})
        self.move(5)
        self.observe("fresh",self.clock,self.clock,enqueue=True)
        source=self.rows("SELECT * FROM observations ORDER BY event_id")
        updated=self.cycle()
        self.assertFalse(updated.full)
        self.assertEqual((1,1),(updated.sensors,updated.processed))
        row=updated.snapshot["sensors"][SENSOR]
        self.assertNotIn("BLE_DATA_STALE",{r["code"] for r in row["active_reasons"]})
        self.assertEqual(stamp(self.clock),row["field"]["ble_measurement_at"])
        self.assertIsNone(row["field"]["field_gap_ms"])
        self.assertEqual(source,self.rows("SELECT * FROM observations ORDER BY event_id"))
        self.assertEqual("IDLE",self.cycle().status)

    def test_request_arriving_during_run_is_not_acknowledged_by_old_plan(self):
        self.cycle()
        self.move(1)
        self.request("before")
        def refresh(target,*,as_of):
            self.request("during",sensor=SENSOR2)
            return refresh_field_ble_checkpoints(target,as_of=as_of)
        with patch("analysis_reevaluation.refresh_field_ble_checkpoints",side_effect=refresh):
            result=self.cycle()
        self.assertEqual(1,result.processed)
        self.assertEqual([("during",)],self.rows("SELECT event_key FROM analysis_recheck_requests WHERE processed_at IS NULL"))
        next_result=self.cycle()
        self.assertEqual((1,1),(next_result.sensors,next_result.processed))
        self.assertEqual({SENSOR2},set(next_result.snapshot["sensors"]))

    def test_ble_incompatibility_only_defers_a_and_keeps_final_completion_independent(self):
        self.cycle()
        self.move(5)
        self.update("UPDATE field_ble_meta SET version='unsupported'")
        self.observe("positive",self.clock,self.clock,enqueue=True)
        self.insert_completion("completed",self.clock)
        self.request("completed",kind="FINAL_COMPLETION")
        partial=self.cycle(retry_seconds=10)
        self.assertEqual("DEFERRED",partial.status)
        self.assertEqual((1,1),(partial.processed,partial.deferred))
        self.assertEqual("VERSION_MISMATCH",partial.ble_error)
        self.assertEqual(0,partial.snapshot["sensors"][SENSOR]["field"]["field_gap_ms"])
        self.assertEqual([("OBSERVATION","VERSION_MISMATCH")],
                         self.rows("SELECT kind,last_error FROM analysis_recheck_requests WHERE processed_at IS NULL"))
        self.move(9)
        self.update("UPDATE field_ble_meta SET version=?",(STORE_VERSION,))
        self.assertEqual("IDLE",self.cycle().status)
        self.move(1)
        result=self.cycle(retry_seconds=10)
        self.assertEqual(1,result.processed)
        self.assertEqual([],self.rows("SELECT event_key FROM analysis_recheck_requests WHERE processed_at IS NULL"))

    def test_checkpoint_becomes_unusable_between_publish_and_read(self):
        self.cycle()
        self.move(2)
        self.observe("event",self.clock,self.clock,enqueue=True)
        def refresh(target,*,as_of):
            result=refresh_field_ble_checkpoints(target,as_of=as_of)
            self.assertTrue(result.published)
            self.update("UPDATE field_ble_meta SET version='unsupported'")
            return result
        observed=[]
        def publish(db,snapshot,*,ble_refresh_ok,ble_refresh_error):
            observed.append((ble_refresh_ok,ble_refresh_error))
        with patch("analysis_reevaluation.refresh_field_ble_checkpoints",side_effect=refresh):
            result=self.cycle(publish=publish)
        self.assertEqual((0,1),(result.processed,result.deferred))
        self.assertEqual("VERSION_MISMATCH",result.ble_error)
        self.assertEqual([(False,"VERSION_MISMATCH")],observed)

    def test_nonpublished_competing_refresh_does_not_acknowledge_a(self):
        self.cycle()
        self.move(2)
        self.observe("event",self.clock,self.clock,enqueue=True)
        with patch("analysis_reevaluation.refresh_field_ble_checkpoints",
                   return_value=RefreshResult(0,0,NOW,concurrent_refresh=True)):
            result=self.cycle(retry_seconds=1)
        self.assertEqual(1,result.deferred)
        self.assertEqual("BLE_REFRESH_CONCURRENT",result.ble_error)
        self.move(1)
        self.assertEqual(1,self.cycle().processed)

    def test_publisher_failure_leaves_queue_and_progress_uncommitted(self):
        self.cycle()
        self.move(1)
        self.request("final")
        prior=self.rows("SELECT * FROM analysis_recheck_progress WHERE sensor_id=?",(SENSOR,))
        def publish(db,snapshot,**refresh):
            self.assertIn("ble_refresh_ok",refresh)
            db.execute("CREATE TABLE publisher_fixture(value TEXT)")
            raise RuntimeError("simulated publication failure")
        with self.assertRaises(RuntimeError):
            self.cycle(publish=publish)
        self.assertEqual([("final",)],self.rows("SELECT event_key FROM analysis_recheck_requests WHERE processed_at IS NULL"))
        self.assertEqual(prior,self.rows("SELECT * FROM analysis_recheck_progress WHERE sensor_id=?",(SENSOR,)))
        self.assertEqual([],self.rows("SELECT name FROM sqlite_master WHERE name='publisher_fixture'"))
        self.assertEqual(1,self.cycle().processed)

    def test_owner_lock_blocks_concurrent_cycle(self):
        self.cycle()
        self.move(1)
        self.request("final")
        with analysis_owner(self.path):
            with self.assertRaises(AnalysisOwnerUnavailable):
                self.cycle()
        self.assertEqual([("final",)],self.rows("SELECT event_key FROM analysis_recheck_requests WHERE processed_at IS NULL"))
        self.assertEqual(1,self.cycle().processed)

    def test_existing_database_guard_when_removed_during_cycle(self):
        backup=self.path.with_suffix(".saved")
        def refresh(target,*,as_of):
            self.path.rename(backup)
            return RefreshResult(0,0,None)
        with patch("analysis_reevaluation.refresh_field_ble_checkpoints",side_effect=refresh):
            with self.assertRaises(HistoryDatabaseUnavailable):
                self.cycle()
        self.assertFalse(self.path.exists())

    def test_history_windows_trigger_one_evaluation_only_after_success(self):
        self.cycle(publish=publish_analysis)
        self.move(5)
        args = dict(sensor=SENSOR, start=self.clock - timedelta(hours=2), end=self.clock, clock=lambda: self.clock)
        failure = collect_direct_window(self.path, HistorySource(URLError("offline")), **args)
        self.assertFalse(failure.complete)
        self.assertEqual([], self.rows("SELECT kind FROM analysis_recheck_requests"))
        for kind, collect in (("direct", collect_direct_window), ("mobile", collect_mobile_window)):
            sample = {"sensor": SENSOR, "mode": kind, "timestamp": (self.clock-timedelta(minutes=70)).timestamp(),
                      "temp": 23, "co2": 540}
            self.assertTrue(collect(self.path, HistorySource([sample]), **args).complete)
            self.assertTrue(collect(self.path, HistorySource(AssertionError("duplicate")), **args).complete)
        self.assertEqual([("DIRECT_HISTORY",), ("MOBILE_HISTORY",)],
                         self.rows("SELECT kind FROM analysis_recheck_requests ORDER BY kind"))
        result = self.cycle(publish=publish_analysis)
        self.assertEqual((False, 1, 2), (result.full, result.sensors, result.processed))
        self.assertEqual([("DIRECT_STALE",)], self.rows("SELECT code FROM analysis_reason_episodes"))
        stored, = self.rows("SELECT payload FROM sensor_state_checkpoints WHERE sensor_id=?", (SENSOR,))
        self.assertEqual("INSPECTION_PENDING", json.loads(stored[0])["operationState"])
        self.assertEqual([], self.rows("SELECT * FROM sensor_recheck_campaigns"))
        self.assertEqual("IDLE", self.cycle(publish=publish_analysis).status)

    def test_admin_elapsed_time_excludes_history_request_latency(self):
        from admin_read_model import analysis_views
        measured = self.clock - timedelta(minutes=10)
        sample = {"sensor": SENSOR, "mode": "direct", "timestamp": measured.timestamp(), "temp": 20, "co2": 500}
        collect_direct_window(self.path, HistorySource([sample]), sensor=SENSOR,
                              start=self.clock-timedelta(hours=1), end=self.clock,
                              clock=lambda: self.clock+timedelta(minutes=2))
        self.move(120)
        with closing(sqlite3.connect(self.path)) as db:
            view = analysis_views(db, self.clock, [SENSOR])[SENSOR]
            detail, = [r for r in view.reasons if r["code"] == "DIRECT_DELAYED"]
            self.assertEqual(600, detail["actualValue"])
            self.assertEqual(300, detail["thresholdValue"])

    def test_publisher_rolls_back_reason_and_ack_on_operation_write_failure(self):
        self.cycle(publish=publish_analysis)
        self.move(2)
        self.observe("new-stale", self.clock, self.clock-timedelta(hours=2), enqueue=True)
        with patch("analysis_recheck_worker.write_sensor_states", side_effect=RuntimeError("test failure")):
            with self.assertRaisesRegex(RuntimeError, "test failure"):
                self.cycle(publish=publish_analysis)
        self.assertEqual([(None,)], self.rows("SELECT processed_at FROM analysis_recheck_requests"))
        self.assertEqual([], self.rows("SELECT code FROM analysis_reason_episodes"))
        self.assertEqual(1, self.cycle(publish=publish_analysis).processed)
        self.assertEqual([("BLE_DATA_STALE",)], self.rows("SELECT code FROM analysis_reason_episodes"))

    def test_cli_logs_aggregate_and_missing_db_refuses_create(self):
        out=io.StringIO()
        with patch("sys.argv",["analysis_recheck_worker","--db",str(self.path),"--once"]),redirect_stdout(out):
            self.assertEqual(0,main())
        report=json.loads(out.getvalue())
        self.assertTrue(report["full"])
        self.assertEqual(34,report["sensors"])
        self.assertNotIn("private-user",out.getvalue())
        missing=self.path.with_name("missing.sqlite3")
        with patch("sys.argv",["analysis_recheck_worker","--db",str(missing),"--once"]),redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exc:
                main()
        self.assertEqual(2,exc.exception.code)
        self.assertFalse(missing.exists())


if __name__=="__main__":
    unittest.main()
