"""FR-21~26: verified/stored evidence A is independent of final completion B."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis_snapshot import read_analysis_snapshot
from field_ble_quality_store import refresh_field_ble_checkpoints
from sensor_analysis.negative_evidence import read_verified_negatives
from sensor_read_model import read_field_evidence
from test_ble_measurement_time import binding, event

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"
SINGLE = "BLE_NO_OBSERVATION_SINGLE"
REPEATED = "BLE_NO_OBSERVATION_REPEATED"


def stamp(value):
    return value.isoformat(timespec="microseconds")


class VerifiedNegativeEvidenceTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "analysis.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE attempts(session_id PRIMARY KEY,sensor_id,user_id,status,snapshot,started_at,reason);
                CREATE TABLE observations(session_id,event_id,payload,qualification,reason,
                                          PRIMARY KEY(session_id,event_id));
            """)

    def seed(self, session="s1", user="u1", state="REWARD_PENDING", *, performed=NOW,
             stored=None, verified=None, qualified=70_000, frozen=70_000, fixed=True,
             completed=None, remove=(), **submission_changes):
        stored = stored or performed + timedelta(seconds=1)
        verified = verified or stored + timedelta(seconds=1)
        snapshot = {"sensorBinding":binding(), "settings":{}}
        if fixed:
            snapshot["settings"]["miningDamageUnitsPerMs"] = 10
        if frozen is not None:
            snapshot["ghostScanRequiredMs"] = frozen
        submission = {"outcomeClaim":"NEGATIVE_COMPLETE", "qualifiedNegativeScanMs":qualified,
                      "conditionMetOffsetMs":100_000,
                      "activeAnchorAt":stamp(performed-timedelta(milliseconds=100_000)),
                      **submission_changes}
        completion = {"storedAt":stamp(stored),"verifiedAt":stamp(verified),"submission":submission}
        if completed is not None:
            completion["completedAt"] = stamp(completed)
        for key in remove:
            completion.pop(key,None)
        snapshot["completion"] = completion
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO attempts VALUES(?,?,?,?,?,?,?)
                          ON CONFLICT(session_id) DO UPDATE SET status=excluded.status,snapshot=excluded.snapshot""",
                       (session,SENSOR,user,state,json.dumps(snapshot),stamp(performed-timedelta(minutes=2)),None))
        return verified

    def field(self, as_of):
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            result=read_field_evidence(db,as_of=as_of,sensors=(SENSOR,))[SENSOR]
        self.assertEqual(before,self.path.read_bytes())
        return result

    def records(self, as_of):
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            return read_verified_negatives(db,sensors=(SENSOR,),as_of=as_of)

    def test_reward_pending_verified_is_analysis_input_not_field_gap_completion(self):
        confirmed=self.seed()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            result=read_analysis_snapshot(db,sensors=(SENSOR,),clock=lambda:confirmed)["sensors"][SENSOR]
        self.assertEqual(("CAUTION","MEDIUM"),(result["state"],result["recheck_need"]))
        self.assertEqual([SINGLE],[reason["code"] for reason in result["active_reasons"]])
        self.assertIsNone(result["field"]["last_completed_at"])
        self.assertIsNone(result["field"]["field_gap_ms"])
        self.assertTrue(result["field"]["no_completion_history"])
        event_before=self.records(confirmed)[0]
        self.assertEqual(NOW,event_before.performed_at)
        self.assertEqual(confirmed,event_before.verified_at)
        self.assertEqual(70_000,event_before.required_scan_ms)
        final=confirmed+timedelta(minutes=5)
        self.seed(state="COMPLETED",completed=final)
        after=self.field(final)
        self.assertEqual(SINGLE,after.ble_reason)
        self.assertEqual(final,after.last_completed_at)
        self.assertEqual(0,after.field_gap_ms)
        self.assertEqual((event_before,),self.records(final))  # same event, no new count

    def test_unverified_or_wrong_state_excluded_despite_submission_claim(self):
        for index,state in enumerate(("ACTIVE","COMPLETION_PENDING","FAILED","CANCELLED","EXPIRED")):
            self.seed(str(index),str(index),state)
        self.seed("missing-verified","u2",remove=("verifiedAt",))
        self.seed("missing-storage","u3",remove=("storedAt",))
        self.seed("positive","u4",outcomeClaim="OBSERVED_COMPLETE")
        self.assertEqual((),self.records(NOW+timedelta(minutes=1)))
        self.assertIsNone(self.field(NOW+timedelta(minutes=1)).ble_reason)

    def test_frozen_threshold_exact_70_and_legacy_75_are_not_overwritten(self):
        self.seed("v2-exact",qualified=70_000)
        self.seed("v2-below",qualified=69_999)
        self.seed("frozen-old",qualified=70_000,frozen=75_000,fixed=True)
        self.seed("old-exact",qualified=75_000,frozen=75_000)
        self.seed("old-below",qualified=74_999,frozen=75_000)
        self.seed("future-frozen",qualified=79_999,frozen=80_000)
        records={r.session_id:r for r in self.records(NOW+timedelta(minutes=1))}
        self.assertEqual({"v2-exact","old-exact"},set(records))
        self.assertEqual(75_000,records["old-exact"].required_scan_ms)

    def test_legacy_fallback_matches_existing_v1_v2_snapshot_contract(self):
        self.seed("pre-v2-low",qualified=70_000,frozen=None,fixed=False)
        self.seed("pre-v2-exact",qualified=75_000,frozen=None,fixed=False)
        self.seed("v2-before-frozen",qualified=70_000,frozen=None,fixed=True)
        records={r.session_id:r.required_scan_ms for r in self.records(NOW+timedelta(minutes=1))}
        self.assertEqual({"pre-v2-exact":75_000,"v2-before-frozen":70_000},records)

    def test_invalid_policy_or_timing_does_not_become_verified_evidence(self):
        self.seed("bad-policy",frozen="70000")
        self.seed("bool-policy",frozen=True)
        self.seed("negative-offset",conditionMetOffsetMs=-1)
        self.seed("string-duration",qualified="70000")
        self.seed("naive-anchor",activeAnchorAt="2026-12-10T04:00:00")
        self.seed("verified-before-storage",stored=NOW+timedelta(seconds=2),verified=NOW+timedelta(seconds=1))
        self.seed("storage-before-performed",stored=NOW-timedelta(seconds=1),verified=NOW)
        self.seed("future-verified",verified=NOW+timedelta(hours=1))
        self.assertEqual((),self.records(NOW+timedelta(minutes=1)))

    def test_repeat_uses_verified_time_not_delayed_reward_time(self):
        first=self.seed("first","u1")
        performed2=NOW+timedelta(minutes=10)
        second=self.seed("second","u2",performed=performed2)
        repeated=self.field(second)
        self.assertEqual(REPEATED,repeated.ble_reason)
        self.assertIsNone(repeated.last_completed_at)
        # Reward arrives days later. Recognition/promotion must neither be
        # delayed until that moment nor disappear because the 24h window passed.
        final=second+timedelta(days=2)
        self.seed("first","u1",state="COMPLETED",completed=final-timedelta(seconds=1))
        self.seed("second","u2",state="COMPLETED",performed=performed2,completed=final)
        self.assertEqual(REPEATED,self.field(final).ble_reason)
        self.assertEqual(final,self.field(final).last_completed_at)
        self.assertEqual([first,second],[row.verified_at for row in self.records(final)])

    def test_same_user_independence_is_performed_interval_not_verification_interval(self):
        self.seed("first",performed=NOW,verified=NOW+timedelta(minutes=10))
        short=NOW+timedelta(hours=6)-timedelta(milliseconds=1)
        # Verification is more than six hours apart, but actual performance is not.
        verified=self.seed("short",performed=short,verified=NOW+timedelta(hours=7))
        self.assertEqual(SINGLE,self.field(verified).ble_reason)
        exact=NOW+timedelta(hours=6)
        verified=self.seed("exact",performed=exact,verified=NOW+timedelta(hours=7,seconds=1))
        self.assertEqual(REPEATED,self.field(verified).ble_reason)
        self.assertIsNone(self.field(verified).last_completed_at)

    def add_positive(self, observed, event_id="positive"):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("observing",SENSOR,"u3","ACTIVE",json.dumps({"sensorBinding":binding()}),stamp(observed),None))
            item=event(event_id,observed,observed)
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("observing",item["eventId"],json.dumps(item),"ACTIVE_QUALIFIED",None))

    def test_late_verified_old_negative_does_not_reverse_newer_positive_recovery(self):
        verified=self.seed("first","u1")
        self.assertEqual(SINGLE,self.field(verified).ble_reason)
        recovered_at=NOW+timedelta(minutes=10)
        self.add_positive(recovered_at)
        self.assertIsNone(self.field(recovered_at).ble_reason)
        delayed=self.seed("old-late","u2",performed=NOW+timedelta(minutes=5),
                          stored=NOW+timedelta(minutes=20),verified=NOW+timedelta(minutes=21))
        self.assertIsNone(self.field(delayed).ble_reason)
        self.assertIsNone(self.field(delayed).last_completed_at)

    def test_pending_after_checkpoint_visible_only_on_coherent_refresh(self):
        refresh_field_ble_checkpoints(self.path,as_of=NOW-timedelta(seconds=1))
        confirmed=self.seed()
        old=self.field(confirmed)
        self.assertIsNone(old.ble_reason)
        self.assertIsNone(old.last_completed_at)
        refresh_field_ble_checkpoints(self.path,as_of=confirmed)
        current=self.field(confirmed)
        self.assertEqual(SINGLE,current.ble_reason)
        self.assertIsNone(current.field_gap_ms)

    def test_late_old_single_does_not_promote_outside_confirmation_window(self):
        performed=NOW-timedelta(days=2)
        self.seed("late-a","u1",performed=performed,stored=NOW,verified=NOW)
        self.seed("late-b","u2",performed=performed+timedelta(minutes=1),
                  stored=NOW+timedelta(seconds=1),verified=NOW+timedelta(seconds=1))
        self.assertEqual(SINGLE,self.field(NOW+timedelta(seconds=1)).ble_reason)

    def test_repeat_window_left_boundary_is_exclusive(self):
        self.seed("first","u1",performed=NOW)
        second_verified=NOW+timedelta(hours=24)
        second_performed=second_verified-timedelta(seconds=1)
        self.seed("second","u2",performed=second_performed,stored=second_verified,verified=second_verified)
        self.assertEqual(SINGLE,self.field(second_verified).ble_reason)
        # Change only the fixture's first performed time to 1ms inside the
        # 24h window; a second independent user can now promote.
        self.seed("first","u1",performed=NOW+timedelta(milliseconds=1))
        self.assertEqual(REPEATED,self.field(second_verified).ble_reason)

    def test_canonical_session_duplicates_do_not_promote_in_legacy_copy(self):
        # A copied legacy schema can lack the production primary key.
        confirmed=self.seed()
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE unconstrained AS SELECT * FROM attempts")
            db.execute("DROP TABLE attempts")
            db.execute("ALTER TABLE unconstrained RENAME TO attempts")
            db.execute("INSERT INTO attempts SELECT * FROM attempts")
        self.assertEqual(1,len(self.records(confirmed)))
        self.assertEqual(SINGLE,self.field(confirmed).ble_reason)


if __name__=="__main__":
    unittest.main()
