"""Reason episodes with actual stored history/field fixtures, no live API."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis_reason_history import record_reason_history, read_reason_history, publish_reason_history
from analysis_snapshot import read_analysis_snapshot
from direct_history_pipeline import collect_direct_window
from field_ble_quality_store import refresh_field_ble_checkpoints
from mobile_history_pipeline import collect_mobile_window
from test_ble_measurement_time import binding, event
from test_sensor_read_model import HistorySource

BASE = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"


def at(minutes):
    return BASE + timedelta(minutes=minutes)


def stamp(value):
    return value.isoformat(timespec="microseconds")


def reading(measured, *, mode="direct", temp=21):
    return {"sensor": SENSOR, "mode": mode, "timestamp": measured.timestamp(), "temp": temp, "co2": 500}


class ReasonHistoryTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("active", SENSOR, "private-user", "ACTIVE",
                        json.dumps({"sensorBinding": binding()}), stamp(BASE), None))

    def collect(self, minute, rows, *, mode="direct", start=None):
        end = at(minute)
        fn = collect_direct_window if mode=="direct" else collect_mobile_window
        return fn(self.path, HistorySource(rows), sensor=SENSOR,
                  start=start or end-timedelta(hours=2), end=end, clock=lambda:end)

    def observe(self, key, observed, measured, *, temperature=2000, qualification="ACTIVE_QUALIFIED"):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("active", key, json.dumps(event(key, observed, measured, temperature=temperature)),
                        qualification, None))

    def negative(self, session, user, minute):
        performed = at(minute)
        confirmed = performed + timedelta(seconds=1)
        submission = {"outcomeClaim": "NEGATIVE_COMPLETE",
                      "activeAnchorAt": stamp(performed-timedelta(seconds=75)),
                      "conditionMetOffsetMs":75000, "qualifiedNegativeScanMs":75000}
        completion = {"submission":submission, "storedAt":stamp(performed),
                      "verifiedAt":stamp(confirmed), "completedAt":stamp(confirmed)}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       (session,SENSOR,user,"COMPLETED",json.dumps({"completion":completion}),
                        stamp(BASE),None))

    def refresh(self, minute):
        refresh_field_ble_checkpoints(self.path, as_of=at(minute))

    def evaluate(self, minute, *, lag=None, ble_ok=True):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return record_reason_history(db, as_of=at(minute), sensors=(SENSOR,),
                                         max_sync_lag=lag, ble_refresh_ok=ble_ok)[SENSOR]

    def history(self, minute, *, since=None, limit=200):
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            before = self.path.read_bytes()
            result = read_reason_history(db, SENSOR, as_of=at(minute), since=since, limit=limit)
            self.assertFalse(db.in_transaction)
            self.assertEqual(before, self.path.read_bytes())
            return result

    def active(self, minute):
        return {entry["reason_key"]: entry for entry in self.history(minute)["open_episodes"]}

    def actions(self, minute, code):
        return [item["action"] for item in reversed(self.history(minute)["events"])
                if ((item["before"] or item["after"] or {}).get("code") == code)]

    def test_direct_first_detection_reconfirmation_and_exact_coverage_age(self):
        self.collect(0,[reading(at(-60))])
        self.evaluate(1)
        first=self.active(1)["direct:DIRECT_STALE"]
        self.assertEqual(stamp(at(1)), first["first_detected_at"])
        self.assertEqual(stamp(at(0)), first["confirmed"]["confirmed_at"])
        proof=first["initial"]["evidence"]
        self.assertEqual(3600_000,proof["age_ms"])
        self.assertEqual(stamp(at(0)),proof["coverage_end_at"])
        self.assertEqual(3600,proof["threshold_seconds"])
        self.assertIsNotNone(proof["window_key"])
        self.evaluate(2)
        second=self.active(2)["direct:DIRECT_STALE"]
        self.assertEqual(first["episode_id"],second["episode_id"])
        self.assertEqual(first["first_detected_at"],second["first_detected_at"])
        self.assertEqual(stamp(at(2)),second["last_evaluated_at"])
        self.assertEqual(stamp(at(2)),second["last_confirmed_at"])
        self.assertEqual(["ACTIVATED"],self.actions(2,"DIRECT_STALE"))

    def test_failure_and_missing_source_do_not_clear_or_reconfirm(self):
        self.collect(0,[reading(at(-5))])
        self.evaluate(1)
        self.collect(2,TimeoutError())
        self.evaluate(3)
        reason=self.active(3)["direct:DIRECT_DELAYED"]
        self.assertEqual("UNCONFIRMED",reason["certainty"])
        self.assertEqual(stamp(at(1)),reason["last_confirmed_at"])
        self.assertEqual(stamp(at(3)),reason["last_evaluated_at"])
        # An empty incompatible/missing source cannot be interpreted as recovery.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM direct_history_windows")
        self.evaluate(4)
        self.assertEqual("UNCONFIRMED",self.active(4)["direct:DIRECT_DELAYED"]["certainty"])
        self.assertEqual(["ACTIVATED","UNCONFIRMED"],self.actions(4,"DIRECT_DELAYED"))

    def test_same_state_reason_changes_recorded_and_promotion_not_normal_recovery(self):
        self.collect(0,[reading(at(-5))])
        first=self.evaluate(1)
        self.collect(60,[],start=at(0))
        second=self.evaluate(61)
        self.assertEqual("CAUTION",first["state"])
        self.assertEqual(first["state"],second["state"])
        self.assertEqual({"direct:DIRECT_STALE"},set(self.active(61)))
        cleared=next(e for e in self.history(61)["events"] if e["action"]=="CLEARED")
        self.assertEqual("DIRECT_DELAYED",cleared["before"]["code"])
        self.assertEqual("PROMOTED_TO_DIRECT_STALE",cleared["after"]["cause"])
        self.assertEqual("CAUTION",cleared["assessment"]["state"])

    def test_recovery_then_new_occurrence_has_new_episode(self):
        self.collect(0,[reading(at(-60))])
        self.evaluate(1)
        first=self.active(1)["direct:DIRECT_STALE"]
        self.collect(2,[reading(at(1))])
        self.evaluate(3)
        self.assertEqual({},self.active(3))
        self.assertEqual(["ACTIVATED","CLEARED"],self.actions(3,"DIRECT_STALE"))
        self.collect(61,[],start=at(2))
        self.evaluate(62)
        second=self.active(62)["direct:DIRECT_STALE"]
        self.assertNotEqual(first["episode_id"],second["episode_id"])
        self.assertEqual(stamp(at(62)),second["first_detected_at"])

    def test_old_or_duplicate_evaluation_is_idempotent_after_restart(self):
        self.collect(0,[reading(at(-60))])
        self.evaluate(1)
        self.evaluate(1)
        self.evaluate(0)
        self.assertEqual(1,len(self.history(1)["events"]))
        self.assertEqual(stamp(at(1)),self.active(1)["direct:DIRECT_STALE"]["last_evaluated_at"])

    def test_quality_scopes_and_three_normal_recovery(self):
        for mode in ("direct","mobile"):
            self.collect(4,[reading(at(i),mode=mode,temp=-5000) for i in (1,2,3)],mode=mode)
        self.evaluate(5)
        for mode in ("direct","mobile"):
            key=mode+":TEMP:PERSISTENT_MEASUREMENT_ERROR"
            reason=self.active(5)[key]["confirmed"]
            self.assertEqual(3,reason["evidence"]["threshold"]["required_samples"])
            self.assertEqual(3,len(reason["evidence"]["samples"]))
            self.assertTrue(reason["evidence"]["samples"][0]["fingerprints"])
        self.collect(7,[reading(at(i)) for i in (5,6)],start=at(4))
        self.evaluate(8)
        self.assertIn("direct:TEMP:PERSISTENT_MEASUREMENT_ERROR",self.active(8))
        self.collect(9,[reading(at(8))],start=at(7))
        self.evaluate(10)
        current=self.active(10)
        self.assertNotIn("direct:TEMP:PERSISTENT_MEASUREMENT_ERROR",current)
        self.assertIn("mobile:TEMP:PERSISTENT_MEASUREMENT_ERROR",current)
        clear=next(e for e in self.history(10)["events"] if e["action"]=="CLEARED"
                   and e["before"]["reason_key"]=="direct:TEMP:PERSISTENT_MEASUREMENT_ERROR")
        self.assertEqual(3,len(clear["after"]["evidence"]["samples"]))

    def test_ble_timestamp_recovery_and_late_old_observation(self):
        self.observe("stale",at(1),at(-60))
        self.refresh(2)
        self.evaluate(2)
        before=self.active(2)["ble:TIMESTAMP:BLE_DATA_STALE"]
        self.assertEqual("stale",before["confirmed"]["evidence"]["event_id"])
        self.observe("fresh",at(4),at(4))
        self.refresh(5)
        self.evaluate(5)
        self.observe("late-old",at(3),at(-90))
        self.refresh(6)
        self.evaluate(6)
        self.assertNotIn("ble:TIMESTAMP:BLE_DATA_STALE",self.active(6))
        self.assertEqual(["ACTIVATED","CLEARED"],self.actions(6,"BLE_DATA_STALE"))

    def test_ble_checkpoint_version_failure_preserves_quality_and_direct(self):
        self.collect(0,[reading(at(-60))])
        for i in (1,2,3):
            self.observe("err-"+str(i),at(i),at(i),temperature=-5000)
        self.refresh(4)
        self.evaluate(4)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE field_ble_meta SET version='unsupported'")
        self.evaluate(5)
        active=self.active(5)
        self.assertEqual("CONFIRMED",active["direct:DIRECT_STALE"]["certainty"])
        self.assertEqual("UNCONFIRMED",active["ble:TEMP:PERSISTENT_MEASUREMENT_ERROR"]["certainty"])
        self.assertEqual(stamp(at(4)),active["ble:TEMP:PERSISTENT_MEASUREMENT_ERROR"]["last_confirmed_at"])
        self.assertNotIn("CLEARED",self.actions(5,"PERSISTENT_MEASUREMENT_ERROR"))

    def test_negative_promotion_and_window_expiry_and_only_new_observation_recovers(self):
        self.negative("neg1","user1",1)
        self.refresh(2)
        self.evaluate(2)
        first=self.active(2)["ble:BLE_NO_OBSERVATION_SINGLE"]
        self.assertEqual(stamp(at(1)),first["confirmed"]["evidence"]["last_negative_performed_at"])
        self.negative("neg2","user2",3)
        self.refresh(4)
        self.evaluate(4)
        repeated=self.active(4)["ble:BLE_NO_OBSERVATION_REPEATED"]
        self.assertEqual(2,repeated["confirmed"]["evidence"]["negative_count"])
        self.refresh(1500)
        self.evaluate(1500)
        self.assertEqual(repeated["episode_id"],self.active(1500)["ble:BLE_NO_OBSERVATION_REPEATED"]["episode_id"])
        self.observe("old",at(0),at(0))
        self.refresh(1501)
        self.evaluate(1501)
        self.assertIn("ble:BLE_NO_OBSERVATION_REPEATED",self.active(1501))
        self.observe("positive",at(5),at(5))
        self.refresh(1502)
        self.evaluate(1502)
        self.assertNotIn("ble:BLE_NO_OBSERVATION_REPEATED",self.active(1502))
        recovery=next(e["after"] for e in self.history(1502)["events"] if e["action"]=="CLEARED"
                      and e["before"]["code"]=="BLE_NO_OBSERVATION_REPEATED")
        self.assertEqual("NEW_QUALIFIED_OBSERVATION",recovery["cause"])
        self.assertEqual(stamp(at(5)),recovery["evidence"]["observed_at"])
        self.assertEqual("positive",recovery["evidence"]["observation_ref"]["event_id"])

    def test_period_filter_does_not_delete_old_history(self):
        self.collect(0,[reading(at(-60))])
        self.evaluate(1)
        now=8*24*60
        self.evaluate(now)
        self.assertEqual([], self.history(now)["events"])
        self.assertIn("direct:DIRECT_STALE",self.active(now))
        self.assertEqual(1,len(self.history(now,since=BASE)["events"]))

    def test_config_change_records_reconfirmation_without_reset(self):
        self.collect(0,[reading(at(-5))])
        self.evaluate(1,lag=timedelta(seconds=600))
        initial=self.active(1)["direct:DIRECT_DELAYED"]
        self.evaluate(2,lag=timedelta(seconds=900))
        current=self.active(2)["direct:DIRECT_DELAYED"]
        self.assertEqual(initial["episode_id"],current["episode_id"])
        self.assertNotEqual(initial["confirmed"]["config_version"],current["confirmed"]["config_version"])
        self.assertEqual(["ACTIVATED","RECONFIRMED"],self.actions(2,"DIRECT_DELAYED"))

    def test_caller_rollback_and_unopened_db_read(self):
        self.collect(0,[reading(at(-60))])
        self.assertEqual([],self.history(1)["events"])
        with closing(sqlite3.connect(self.path)) as db:
            with self.assertRaises(ValueError):
                record_reason_history(db, as_of=at(1),sensors=(SENSOR,))
            db.execute("BEGIN IMMEDIATE")
            record_reason_history(db, as_of=at(1),sensors=(SENSOR,))
            self.assertTrue(db.in_transaction)
            db.rollback()
        self.assertEqual([],self.history(1)["events"])

    def test_worker_publisher_consistent_snapshot_and_changed_source_rejected(self):
        self.collect(0,[reading(at(-60))])
        with closing(sqlite3.connect(self.path)) as db:
            snapshot=read_analysis_snapshot(db,sensors=(SENSOR,),clock=lambda:at(1))
        self.collect(1,[reading(at(0))])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(RuntimeError,"changed"):
                publish_reason_history(db,snapshot,ble_refresh_ok=True,ble_refresh_error=None)
            db.rollback()
            fresh=read_analysis_snapshot(db,sensors=(SENSOR,),clock=lambda:at(2))
            db.execute("BEGIN IMMEDIATE")
            publish_reason_history(db,fresh,ble_refresh_ok=True,ble_refresh_error=None)
            db.commit()
        self.assertEqual(stamp(at(2)),self.history(2)["last_evaluated_at"])
        self.assertEqual({},self.active(2))

    def test_quality_cleared_and_reactivated_between_ticks(self):
        self.collect(4,[reading(at(i),temp=-5000) for i in (1,2,3)])
        self.evaluate(4)
        initial=self.active(4)["direct:TEMP:PERSISTENT_MEASUREMENT_ERROR"]
        self.collect(8,[reading(at(i)) for i in (5,6,7)],start=at(4))
        self.collect(12,[reading(at(i),temp=-5000) for i in (9,10,11)],start=at(8))
        self.evaluate(12)
        current=self.active(12)["direct:TEMP:PERSISTENT_MEASUREMENT_ERROR"]
        self.assertNotEqual(initial["episode_id"],current["episode_id"])
        closed=next(e for e in self.history(12)["closed_episodes"]
                    if e["episode_id"]==initial["episode_id"])
        self.assertEqual(stamp(at(4)),closed["first_detected_at"])
        self.assertEqual(stamp(at(8)),closed["recovery"]["source_recovered_at"])
        self.assertEqual(stamp(at(12)),closed["cleared_at"])

    def withdraw(self, session, minute):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE observation_audit
                (session_id,event_id,stored_at,verified_at,ghost_conflict)""")
            db.execute("INSERT INTO observation_audit VALUES (?,'late',?,?,'AFTER_REWARD')",
                       (session, stamp(at(minute)), stamp(at(minute))))

    def test_withdraw_latest_extra_negative_retains_confirmed_pair(self):
        self.negative("a", "x", 1)
        self.negative("b", "y", 2)
        self.negative("c", "z", 3)
        self.refresh(4)
        self.evaluate(4)
        key = "ble:BLE_NO_OBSERVATION_REPEATED"
        original = self.active(4)[key]
        self.withdraw("c", 5)
        self.refresh(6)
        self.evaluate(6)
        pair = self.active(6)[key]
        self.assertEqual(original["episode_id"], pair["episode_id"])
        self.assertEqual("CONFIRMED", pair["certainty"])
        self.assertEqual(2, pair["confirmed"]["evidence"]["negative_count"])
        self.assertFalse(self.history(6)["closed_episodes"])

    def test_withdraw_one_negative_keeps_independent_session(self):
        self.negative("a", "x", 1)
        self.negative("b", "y", 2)
        self.refresh(3)
        self.evaluate(3)
        self.assertIn("ble:BLE_NO_OBSERVATION_REPEATED", self.active(3))
        self.withdraw("b", 4)
        self.refresh(5)
        self.evaluate(5)
        self.evaluate(6)
        history = self.history(6)
        closed, = history["closed_episodes"]
        active, = history["open_episodes"]
        self.assertEqual("NEGATIVE_RETRACTED", closed["recovery"]["cause"])
        self.assertEqual("b", closed["recovery"]["evidence"]["session_id"])
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE", active["code"])
        self.assertEqual(["a"], [r["session_id"] for r in active["confirmed"]["evidence"]["sessions"]])

    def test_repeated_recovers_before_different_negative_between_ticks(self):
        self.negative("a", "x", 1)
        self.negative("b", "y", 2)
        self.refresh(3)
        self.evaluate(3)
        prior = self.active(3)["ble:BLE_NO_OBSERVATION_REPEATED"]
        proof = prior["confirmed"]["evidence"]
        self.assertEqual(["a", "b"], [entry["session_id"] for entry in proof["sessions"]])
        self.assertEqual({"different_users": True, "actual_interval_ms": 60000}, proof["independence"])
        self.observe("positive", at(4), at(4))
        self.negative("c", "x", 6)
        self.refresh(7)
        self.evaluate(7)
        self.evaluate(7)
        self.assertEqual(["ble:BLE_NO_OBSERVATION_SINGLE"], list(self.active(7)))
        closed, = self.history(7)["closed_episodes"]
        self.assertEqual(prior["episode_id"], closed["episode_id"])
        self.assertEqual("NEW_QUALIFIED_OBSERVATION", closed["recovery"]["cause"])
        self.assertEqual("positive", closed["recovery"]["evidence"]["observation_ref"]["event_id"])
        self.assertEqual(["ACTIVATED", "CLEARED"], self.actions(7, "BLE_NO_OBSERVATION_REPEATED"))
        self.assertEqual(["ACTIVATED"], self.actions(7, "BLE_NO_OBSERVATION_SINGLE"))

    def test_negative_recovery_and_new_same_reason_between_ticks(self):
        self.negative("neg1","user1",1)
        self.refresh(2)
        self.evaluate(2)
        initial=self.active(2)["ble:BLE_NO_OBSERVATION_SINGLE"]
        self.observe("positive",at(3),at(3))
        self.negative("neg2","user1",4)
        self.refresh(5)
        self.evaluate(5)
        current=self.active(5)["ble:BLE_NO_OBSERVATION_SINGLE"]
        self.assertNotEqual(initial["episode_id"],current["episode_id"])
        self.assertEqual(["ACTIVATED","CLEARED","ACTIVATED"],self.actions(5,"BLE_NO_OBSERVATION_SINGLE"))

    def test_repeated_recovery_and_new_single_between_ticks(self):
        self.negative("neg1","user1",1)
        self.negative("neg2","user2",2)
        self.refresh(3)
        self.evaluate(3)
        repeated=self.active(3)["ble:BLE_NO_OBSERVATION_REPEATED"]
        self.observe("positive",at(4),at(4))
        self.negative("neg3","user1",6)
        self.refresh(7)
        row=self.evaluate(7)
        self.assertEqual(["BLE_NO_OBSERVATION_SINGLE"],
                         [r["code"] for r in row["active_reasons"]])
        for minute in (7,8,8):
            self.evaluate(minute)
        history=self.history(8)
        self.assertEqual(1,len(history["closed_episodes"]))
        self.assertEqual(1,len(history["open_episodes"]))
        closed=history["closed_episodes"][0]
        current=history["open_episodes"][0]
        self.assertEqual(repeated["episode_id"],closed["episode_id"])
        self.assertEqual(stamp(at(3)),closed["first_detected_at"])
        self.assertEqual(stamp(at(7)),closed["cleared_at"])
        self.assertEqual("NEW_QUALIFIED_OBSERVATION",closed["recovery"]["cause"])
        self.assertEqual(stamp(at(4)),closed["recovery"]["evidence"]["observed_at"])
        self.assertEqual("positive",closed["recovery"]["evidence"]["observation_ref"]["event_id"])
        self.assertEqual(stamp(at(4)),closed["recovery"]["source_recovered_at"])
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE",current["code"])
        self.assertEqual("CONFIRMED",current["certainty"])
        self.assertNotEqual(repeated["episode_id"],current["episode_id"])
        self.assertEqual(stamp(at(7)),current["first_detected_at"])
        self.assertEqual(stamp(at(6)),current["confirmed"]["evidence"]["last_negative_performed_at"])
        self.assertEqual(1,current["confirmed"]["evidence"]["negative_count"])
        self.assertEqual(["ACTIVATED","CLEARED"],self.actions(8,"BLE_NO_OBSERVATION_REPEATED"))
        self.assertEqual(["ACTIVATED"],self.actions(8,"BLE_NO_OBSERVATION_SINGLE"))

    def test_single_recovery_then_repeated_is_not_promotion(self):
        self.negative("neg1","user1",1)
        self.refresh(2)
        self.evaluate(2)
        self.observe("positive",at(3),at(3))
        self.negative("neg2","user1",4)
        self.negative("neg3","user2",5)
        self.refresh(6)
        self.evaluate(6)
        self.evaluate(7)
        history=self.history(7)
        self.assertEqual(1,len(history["closed_episodes"]))
        self.assertEqual(1,len(history["open_episodes"]))
        closed=history["closed_episodes"][0]
        current=history["open_episodes"][0]
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE",closed["code"])
        self.assertEqual("NEW_QUALIFIED_OBSERVATION",closed["recovery"]["cause"])
        self.assertEqual(stamp(at(3)),closed["recovery"]["source_recovered_at"])
        self.assertEqual("BLE_NO_OBSERVATION_REPEATED",current["code"])
        self.assertEqual(2,current["confirmed"]["evidence"]["negative_count"])

    def test_changed_negative_reason_waits_for_healthy_ble_refresh(self):
        self.negative("neg1","user1",1)
        self.negative("neg2","user2",2)
        self.refresh(3)
        self.evaluate(3)
        self.observe("positive",at(4),at(4))
        self.negative("neg3","user1",6)
        self.refresh(7)
        self.evaluate(7,ble_ok=False)
        history=self.history(7)
        self.assertEqual([],history["closed_episodes"])
        self.assertEqual(1,len(history["open_episodes"]))
        self.assertEqual("BLE_NO_OBSERVATION_REPEATED",history["open_episodes"][0]["code"])
        self.assertEqual("UNCONFIRMED",history["open_episodes"][0]["certainty"])
        self.refresh(8)
        self.evaluate(8)
        history=self.history(8)
        self.assertEqual(1,len(history["closed_episodes"]))
        self.assertEqual(1,len(history["open_episodes"]))
        self.assertEqual("NEW_QUALIFIED_OBSERVATION",history["closed_episodes"][0]["recovery"]["cause"])
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE",history["open_episodes"][0]["code"])

    def test_nondefault_policy_history_matches_direct_and_negative_decisions(self):
        """Use a new process + explicitly bound empty DB, as deployment requires."""
        import os
        import subprocess
        import sys
        import textwrap

        folder = self.path.parent
        config = folder / "nondefault.json"
        config.write_text(json.dumps({"direct_delayed_seconds":120,"direct_stale_seconds":600,
                                      "negative_window_seconds":240,"negative_independent_seconds":120}),
                          encoding="utf-8")
        path = folder / "custom.sqlite3"
        script = textwrap.dedent("""
            import json, sqlite3, sys
            from contextlib import closing
            from datetime import timedelta
            from pathlib import Path
            sys.path.insert(0, "tests")
            from analysis_policy import SETTINGS, bind_policy
            from analysis_reason_history import record_reason_history, read_reason_history
            from analysis_snapshot import read_analysis_snapshot
            from direct_history_pipeline import collect_direct_window
            from test_analysis_reason_history import BASE, SENSOR, at, stamp, reading
            from test_sensor_read_model import HistorySource

            path = Path(sys.argv[1])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                bind_policy(db, explicit=True, clock=lambda:BASE)
            collect_direct_window(path, HistorySource([reading(BASE)]), sensor=SENSOR,
                                  start=BASE-timedelta(hours=1),end=at(3),clock=lambda:at(3))
            def evaluate(minute):
                with closing(sqlite3.connect(path)) as db, db:
                    live = read_analysis_snapshot(db, sensors=(SENSOR,), clock=lambda:at(minute))["sensors"][SENSOR]
                    db.execute("BEGIN IMMEDIATE")
                    stored_row = record_reason_history(db, as_of=at(minute), sensors=(SENSOR,))[SENSOR]
                    assert live["active_reasons"] == stored_row["active_reasons"]
                    history = read_reason_history(db,SENSOR, as_of=at(minute))
                    return {x["code"]: x for x in live["active_reasons"]}, {x["code"]:x for x in history["open_episodes"]}

            def check_threshold(code, seconds, live, history):
                proof = history[code]["confirmed"]
                assert live[code]["evidence"]["threshold_seconds"] == seconds
                assert proof["evidence"]["threshold_seconds"] == seconds, proof
                assert proof["config"]["direct_delayed_seconds"] == 120, proof
                assert proof["config"]["direct_stale_seconds"] == 600, proof
                assert proof["config"]["negative_window_seconds"] == 240, proof
                assert proof["config"]["negative_independent_seconds"] == 120, proof
                assert proof["rule_version"] == live[code]["rule_version"]
            live, history = evaluate(3)
            check_threshold("DIRECT_DELAYED",120,live,history)
            collect_direct_window(path, HistorySource([]), sensor=SENSOR,
                                  start=at(3),end=at(10),clock=lambda:at(10))
            live, history = evaluate(10)
            check_threshold("DIRECT_STALE",600,live,history)

            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason)")
                def negative(session, user, minute):
                    performed = at(minute)
                    confirmed = performed+timedelta(seconds=1)
                    submission = {"outcomeClaim":"NEGATIVE_COMPLETE",
                                  "activeAnchorAt":stamp(performed-timedelta(seconds=75)),
                                  "conditionMetOffsetMs":75000,"qualifiedNegativeScanMs":75000}
                    completion = {"submission":submission,"storedAt":stamp(performed),
                                  "verifiedAt":stamp(confirmed),"completedAt":stamp(confirmed)}
                    db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                               (session,SENSOR,user,"COMPLETED",json.dumps({"completion":completion}),stamp(BASE),None))
                negative("n1","same-user",11)
                negative("n2","same-user",14)
            live, history = evaluate(15)
            code = "BLE_NO_OBSERVATION_REPEATED"
            assert code in live, live
            proof = history[code]["confirmed"]
            assert proof["evidence"]["threshold"] == {"window_seconds":240,"events":2,
                                                     "same_user_interval_seconds":120}, proof
            assert proof["config"]["negative_window_seconds"] == 240, proof
            assert proof["config"]["negative_independent_seconds"] == 120, proof
            assert proof["rule_version"] == live[code]["rule_version"]
            assert proof["evidence"]["negative_count"] == 2
            print("nondefault policy matches stored evidence")
        """)
        env = {**os.environ,"SENSELOOP_ANALYSIS_SETTINGS":str(config),"PYTHONUTF8":"1"}
        env.pop("SENSELOOP_DIRECT_MAX_LAG_SECONDS",None)
        result = subprocess.run([sys.executable,"-c",script,str(path)], cwd=Path(__file__).resolve().parents[1],
                                env=env,encoding="utf-8",errors="replace",capture_output=True,timeout=20)
        self.assertEqual(0,result.returncode,result.stdout+result.stderr)

    def legacy_summary(self, minute, code):
        """Fixture for the old #44 storage format (no source IDs)."""
        episode = self.active(minute)["ble:"+code]
        with closing(sqlite3.connect(self.path)) as db, db:
            for column in ("initial_json", "confirmed_json"):
                data=json.loads(db.execute(f"SELECT {column} FROM analysis_reason_episodes WHERE episode_id=?",
                                           (episode["episode_id"],)).fetchone()[0])
                data["evidence"]["source_refs"]="SUMMARY_ONLY"
                for key in ("sessions","last_verified_session_id","independence"):
                    data["evidence"].pop(key,None)
                db.execute(f"UPDATE analysis_reason_episodes SET {column}=? WHERE episode_id=?",
                           (json.dumps(data),episode["episode_id"]))
        return self.active(minute)["ble:"+code]

    def test_legacy_single_exact_retraction_preserves_old_summary_and_is_idempotent(self):
        self.negative("legacy","private",1)
        self.refresh(2)
        self.evaluate(2)
        prior=self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        self.withdraw("legacy",3)
        self.refresh(4)
        self.evaluate(4)
        self.evaluate(5)
        self.evaluate(5)
        history=self.history(5)
        self.assertEqual([],history["open_episodes"])
        closed,=history["closed_episodes"]
        self.assertEqual(prior["episode_id"],closed["episode_id"])
        self.assertEqual(prior["confirmed"],closed["confirmed"])
        proof=closed["recovery"]["evidence"]
        self.assertEqual("NEGATIVE_RETRACTED",closed["recovery"]["cause"])
        self.assertEqual("RECONSTRUCTED_LEGACY_SUMMARY",proof["source_refs"])
        self.assertEqual(["legacy"],[x["session_id"] for x in proof["sessions"]])
        self.assertNotIn("private",json.dumps(proof))
        self.assertEqual(["ACTIVATED","CLEARED"],self.actions(5,"BLE_NO_OBSERVATION_SINGLE"))

    def test_legacy_pair_exact_retraction_keeps_other_independent_session(self):
        self.negative("a","x",1)
        self.negative("b","y",2)
        self.refresh(3)
        self.evaluate(3)
        self.legacy_summary(3,"BLE_NO_OBSERVATION_REPEATED")
        self.withdraw("b",4)
        self.refresh(5)
        self.evaluate(5)
        history=self.history(5)
        closed,=history["closed_episodes"]
        active,=history["open_episodes"]
        self.assertEqual("NEGATIVE_RETRACTED",closed["recovery"]["cause"])
        self.assertEqual(["a","b"],[x["session_id"] for x in closed["recovery"]["evidence"]["sessions"]])
        self.assertEqual("BLE_NO_OBSERVATION_SINGLE",active["code"])
        self.assertEqual(["a"],[x["session_id"] for x in active["confirmed"]["evidence"]["sessions"]])

    def test_legacy_failed_pending_session_exact_after_verified_retraction(self):
        self.negative("legacy","u",1)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE attempts SET status='REWARD_PENDING' WHERE session_id='legacy'")
        self.refresh(2)
        self.evaluate(2)
        self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        self.withdraw("legacy",3)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE observation_audit SET ghost_conflict='BEFORE_REWARD'")
            db.execute("UPDATE attempts SET status='FAILED',reason='COMPLETION_EVIDENCE_INVALID' WHERE session_id='legacy'")
        self.refresh(4)
        self.evaluate(4)
        closed,=self.history(4)["closed_episodes"]
        self.assertEqual("BEFORE_REWARD",closed["recovery"]["evidence"]["ghost_conflict"])
        self.assertEqual("NEGATIVE_RETRACTED",closed["recovery"]["cause"])

    def test_legacy_ambiguous_or_missing_source_is_not_cleared_or_overwritten(self):
        from admin_reason_history import read_admin_reason_history, render_admin_reason_history
        self.negative("legacy","u",1)
        self.refresh(2)
        self.evaluate(2)
        prior=self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        # Another valid candidate at exactly the same source times. The prior
        # summary cannot prove which session originally supported it.
        self.negative("ambiguous","v",1)
        self.withdraw("legacy",3)
        self.refresh(4)
        self.evaluate(4)
        self.evaluate(5)
        current=self.active(5)["ble:BLE_NO_OBSERVATION_SINGLE"]
        self.assertEqual("UNCONFIRMED",current["certainty"])
        self.assertEqual(prior["confirmed"],current["confirmed"])
        self.assertEqual([],self.history(5)["closed_episodes"])
        self.assertEqual(["ACTIVATED","UNCONFIRMED"],self.actions(5,"BLE_NO_OBSERVATION_SINGLE"))
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            before=self.path.read_bytes()
            admin=read_admin_reason_history(db,SENSOR,as_of=at(5))
            row,=admin["active"]
            self.assertEqual("LEGACY_NEGATIVE_SOURCE_UNIDENTIFIED",row["unconfirmed_reason"])
            html=render_admin_reason_history(db,SENSOR,as_of=at(5))
            self.assertIn("기존 미수신 요약 이력 · 원세션 식별 불가",html)
            self.assertEqual(before,self.path.read_bytes())
        self.evaluate(6,ble_ok=False)
        self.assertEqual(["ACTIVATED","UNCONFIRMED"],self.actions(6,"BLE_NO_OBSERVATION_SINGLE"))
        # No automatic normal recovery from contradiction; a separately
        # verified positive observation still recovers the sensor.
        self.observe("positive",at(7),at(7))
        self.refresh(8)
        self.evaluate(8)
        closed,=self.history(8)["closed_episodes"]
        self.assertEqual("NEW_QUALIFIED_OBSERVATION",closed["recovery"]["cause"])

    def test_legacy_unknown_audit_timestamp_does_not_guess_retraction(self):
        self.negative("legacy","u",1)
        self.refresh(2)
        self.evaluate(2)
        self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        self.withdraw("legacy",3)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE observation_audit SET stored_at=NULL,verified_at=NULL")
        self.refresh(4)
        self.evaluate(4)
        self.assertEqual([],self.history(4)["closed_episodes"])
        self.assertEqual("UNCONFIRMED",self.active(4)["ble:BLE_NO_OBSERVATION_SINGLE"]["certainty"])

    def test_legacy_missing_original_snapshot_preserves_unconfirmed(self):
        self.negative("legacy","u",1)
        self.refresh(2)
        self.evaluate(2)
        self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        self.withdraw("legacy",3)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE attempts SET snapshot='{}' WHERE session_id='legacy'")
        self.refresh(4)
        self.evaluate(4)
        self.assertEqual([],self.history(4)["closed_episodes"])
        event=self.history(4)["events"][0]
        self.assertEqual("LEGACY_NEGATIVE_SOURCE_UNIDENTIFIED",event["after"]["unconfirmed_reason"])

    def test_legacy_single_can_promote_without_retraction(self):
        self.negative("a","u",1)
        self.refresh(2)
        self.evaluate(2)
        self.legacy_summary(2,"BLE_NO_OBSERVATION_SINGLE")
        self.negative("b","v",3)
        self.refresh(4)
        self.evaluate(4)
        history=self.history(4)
        closed,=history["closed_episodes"]
        active,=history["open_episodes"]
        self.assertEqual("PROMOTED_TO_REPEATED",closed["recovery"]["cause"])
        self.assertEqual("BLE_NO_OBSERVATION_REPEATED",active["code"])
