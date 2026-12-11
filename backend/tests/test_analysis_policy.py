"""Default ABI compatibility, strict settings and isolated nondefault policies."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis_policy import (
    AnalysisPolicyMismatch, AnalysisSettings, bind_policy, describe_policy,
    load_settings, require_policy,
)

BACKEND = Path(__file__).resolve().parents[1]
NOW = datetime(2026,12,10,12,tzinfo=timezone.utc)


class AnalysisPolicyTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        self.path = self.temp/"policy.sqlite3"
        with closing(sqlite3.connect(self.path)):
            pass
        self.config = self.temp/"policy.json"

    def settings_file(self, values):
        self.config.write_text(json.dumps(values),encoding="utf-8")
        return self.config

    def run_custom(self, args, values, *, expected=0):
        config = self.settings_file(values)
        env = {**os.environ,"SENSELOOP_ANALYSIS_SETTINGS":str(config),"PYTHONUTF8":"1"}
        env.pop("SENSELOOP_DIRECT_MAX_LAG_SECONDS",None)
        result = subprocess.run([sys.executable,*args],cwd=BACKEND,env=env,
                                encoding="utf-8",errors="replace",capture_output=True,timeout=20)
        self.assertEqual(expected,result.returncode,result.stdout+result.stderr)
        return result

    def test_defaults_preserve_existing_versions(self):
        from sensor_analysis.quality import RULE_VERSION,ERROR_WINDOW,REQUIRED_SAMPLES
        from sensor_analysis.ble_timestamp import BLE_STALE_AFTER
        from sensor_read_model import ANALYSIS_RULE_VERSION
        from field_ble_quality_store import STORE_VERSION
        self.assertEqual("v2026-11-22",ANALYSIS_RULE_VERSION)
        self.assertEqual("measurement-quality-2026-11-24",RULE_VERSION)
        self.assertEqual("field-ble-store-v1:field-ble-input-2026-11-24:measurement-quality-2026-11-24",STORE_VERSION)
        self.assertEqual((600,3,3600),(ERROR_WINDOW.total_seconds(),REQUIRED_SAMPLES,BLE_STALE_AFTER.total_seconds()))

    def test_partial_configuration_and_stable_content_versions(self):
        default=AnalysisSettings()
        settings=load_settings(self.settings_file({"direct_delayed_seconds":120,
                                                    "direct_stale_seconds":600}))
        same=load_settings(self.settings_file({"direct_stale_seconds":600,
                                                "direct_delayed_seconds":120,
                                                "quality_required_samples":3}))
        self.assertEqual(settings.decision_version,same.decision_version)
        self.assertEqual(settings.settings_version,same.settings_version)
        self.assertNotEqual(default.decision_version,settings.decision_version)
        self.assertNotEqual(default.rule_version("v"),settings.rule_version("v"))
        self.assertEqual(3,settings.quality_required_samples)

    def test_operational_knobs_do_not_change_checkpoint_versions(self):
        default=AnalysisSettings()
        runtime=replace(default,history_interval_seconds=600,raw_retention_days=14,
                        reevaluation_interval_seconds=90,map_interval_seconds=90)
        self.assertEqual(default.decision_version,runtime.decision_version)
        self.assertEqual("legacy",runtime.rule_version("legacy"))
        self.assertNotEqual(default.settings_version,runtime.settings_version)

    def test_bad_types_unknown_keys_and_cross_constraints(self):
        cases=[{"quality_required_samples":True},{"quality_required_samples":1},
               {"direct_delayed_seconds":3600},{"negative_independent_seconds":86400},
               {"history_interval_seconds":0},{"map_interval_seconds":59},
               {"raw_retention_days":366},{"comparison_tolerance_seconds":1.5},
               {"game_cooldown_seconds":1},{"unknown":"secret"}]
        for values in cases:
            with self.subTest(values=values),self.assertRaises(ValueError):
                load_settings(self.settings_file(values))
        self.config.write_text('{"direct_stale_seconds":3000,"direct_stale_seconds":4000}')
        with self.assertRaises(ValueError):
            load_settings(self.config)
        with self.assertRaises(ValueError):
            load_settings(self.temp/"missing.json")

    def test_default_read_is_legacy_compatible_and_does_not_write(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE historic(value)")
            db.execute("INSERT INTO historic VALUES(1)")
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            self.assertIsNone(require_policy(db,settings=AnalysisSettings()))
            self.assertIsNone(describe_policy(db)["bound_at"])
        self.assertEqual(before,self.path.read_bytes())

    def test_bind_default_records_actual_time_and_never_overwrites(self):
        with closing(sqlite3.connect(self.path)) as db:
            with self.assertRaises(ValueError):
                bind_policy(db)
            db.execute("BEGIN IMMEDIATE")
            first=bind_policy(db,clock=lambda:NOW)
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(first,bind_policy(db,clock=lambda:datetime.now(timezone.utc)))
            db.commit()
            self.assertEqual(first,require_policy(db))

    def test_nondefault_requires_empty_explicit_db_and_no_implicit_commit(self):
        custom=replace(AnalysisSettings(),direct_delayed_seconds=120)
        with closing(sqlite3.connect(self.path)) as db:
            with self.assertRaises(AnalysisPolicyMismatch):
                require_policy(db,settings=custom)
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(AnalysisPolicyMismatch):
                bind_policy(db,settings=custom)
            bind_policy(db,settings=custom,explicit=True,clock=lambda:NOW)
            self.assertTrue(db.in_transaction)
            db.rollback()
            self.assertEqual([],db.execute("SELECT name FROM sqlite_master").fetchall())
            db.execute("CREATE TABLE attempts(session_id)")
            db.execute("INSERT INTO attempts VALUES('existing')")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(AnalysisPolicyMismatch):
                bind_policy(db,settings=custom,explicit=True)
            db.rollback()
            self.assertEqual([("existing",)],db.execute("SELECT * FROM attempts").fetchall())

    def test_config_mismatch_even_when_default_process_opens_custom_db(self):
        custom=replace(AnalysisSettings(),direct_delayed_seconds=120)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            bind_policy(db,settings=custom,explicit=True,clock=lambda:NOW)
        before=self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            with self.assertRaises(AnalysisPolicyMismatch):
                require_policy(db)
            self.assertIsNotNone(require_policy(db,settings=custom))
        self.assertEqual(before,self.path.read_bytes())

    def test_cli_checks_do_not_create_files_and_do_not_rebind_existing_data(self):
        missing=self.temp/"does-not-exist.sqlite3"
        self.run_custom(["-m","analysis_policy","--init-db",str(missing)],
                        {"direct_delayed_seconds":120},expected=2)
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE history_sync_pages(value)")
            db.execute("INSERT INTO history_sync_pages VALUES(1)")
        before=self.path.read_bytes()
        self.run_custom(["-m","analysis_policy","--init-db",str(self.path)],
                        {"direct_delayed_seconds":120},expected=2)
        self.assertEqual(before,self.path.read_bytes())

    def test_nondefault_policy_actually_drives_direct_quality_ble_negative_and_comparison(self):
        config={"direct_delayed_seconds":60,"direct_stale_seconds":120,"ble_stale_seconds":90,
                "quality_error_window_seconds":300,"quality_required_samples":4,
                "negative_window_seconds":600,"negative_independent_seconds":60,
                "comparison_tolerance_seconds":15,"direct_max_sync_lag_seconds":900}
        self.run_custom(["-m","analysis_policy","--init-db",str(self.path)],config)
        script=r"""
from datetime import datetime,timedelta,timezone
from contextlib import closing
import sqlite3,sys
from pathlib import Path
from analysis_policy import SETTINGS
from analysis_snapshot import read_analysis_snapshot
from direct_status import evaluate_direct
from direct_history_pipeline import collect_direct_window
from sensor_analysis.history import assess_history,nearest_direct
from sensor_analysis.quality import evaluate_measurement_quality,RULE_VERSION
from sensor_analysis.ble_timestamp import BleMeasurementTime
from sensor_read_model import negative_reason
from sensor_measurement_history import MeasurementHistory,compare_latest_measurements
from admin_measurement_history import comparison_table
now=datetime(2026,12,10,12,tzinfo=timezone.utc)
sensor='sensor 01'
def dt(n): return now+timedelta(seconds=n)
def raw(n,temp=20,mode='direct'):
    return {'sensor':sensor,'mode':mode,'timestamp':dt(n).timestamp(),'temp':temp,'co2':500}
def status(n):
    return evaluate_direct(evaluated_at=now,last_direct_at=dt(-n),latest_available=True).reason
assert status(59) is None
assert status(60)=='DIRECT_DELAYED' and status(119)=='DIRECT_DELAYED' and status(120)=='DIRECT_STALE'
class Source:
    def fetch_page(self,**kw):
        return {"rows":[raw(-120,-50),raw(-130,-50),raw(-140,-50),raw(-150,-50)],"next_cursor":None}
path=Path(sys.argv[1])
result=collect_direct_window(path,Source(),sensor=sensor,start=dt(-300),end=now,clock=lambda:now)
assert result.complete, result
assert result.status.reason=='DIRECT_STALE',result
with closing(sqlite3.connect(path)) as db:
    snapshot=read_analysis_snapshot(db,sensors=(sensor,),clock=lambda:now)
    row=snapshot['sensors'][sensor]
    assert snapshot['analysis_policy']['decision_version']==SETTINGS.decision_version
    assert snapshot['direct_max_sync_lag_seconds']==900
    reasons={r['code']:r for r in row['active_reasons']}
    assert reasons['DIRECT_STALE']['evidence']['threshold_seconds']==120
    assert 'PERSISTENT_MEASUREMENT_ERROR' in reasons,reasons
    assert reasons['PERSISTENT_MEASUREMENT_ERROR']['rule_version']==RULE_VERSION
assert BleMeasurementTime('s','e','GENERAL',now,dt(-89)).reason is None
assert BleMeasurementTime('s','e','GENERAL',now,dt(-90)).reason=='BLE_DATA_STALE'
assert negative_reason([('u',dt(-61),dt(-61)),('u',now,now)],None)=='BLE_NO_OBSERVATION_REPEATED'
assert negative_reason([('u',dt(-59),dt(-59)),('u',now,now)],None)=='BLE_NO_OBSERVATION_SINGLE'
assert negative_reason([('u1',dt(-600),dt(-600)),('u2',now,now)],None)=='BLE_NO_OBSERVATION_SINGLE'
bad=[assess_history(raw(-i,-50),now) for i in (1,2,3)]
r=evaluate_measurement_quality(bad,as_of=now)
assert not any(x.code=='PERSISTENT_MEASUREMENT_ERROR' for s in r.snapshots.values() for x in s.reasons)
mobile=assess_history(raw(-50,20,'mobile'),now)
direct=assess_history(raw(-65),now)
far=assess_history(raw(-66),now)
assert nearest_direct(mobile,[direct],'TEMP')==direct
assert nearest_direct(mobile,[far],'TEMP') is None
h=MeasurementHistory(dt(-100),now,(),(far,))
m=MeasurementHistory(dt(-100),now,(),(mobile,),'mobile')
assert compare_latest_measurements(h,m)[0].unavailable_reason=='NO_VALID_DIRECT_WITHIN_CONFIGURED_WINDOW'
assert '15초 이내' in comparison_table(h,m)
assert '±15초' in comparison_table(h,m)
"""
        self.run_custom(["-c",script,str(self.path)],config)

    def test_mismatched_process_stops_before_history_request(self):
        self.run_custom(["-m","analysis_policy","--init-db",str(self.path)],
                        {"direct_delayed_seconds":120})
        from direct_history_pipeline import collect_direct_window
        class NeverCall:
            def fetch_page(self, **kw):
                raise AssertionError("Mismatched process must not query Research.")
        before=self.path.read_bytes()
        from datetime import timedelta
        with self.assertRaises(AnalysisPolicyMismatch):
            collect_direct_window(self.path,NeverCall(),sensor="sensor 01",start=NOW-timedelta(minutes=5),
                                  end=NOW,clock=lambda:NOW)
        self.assertEqual(before,self.path.read_bytes())


    def test_worker_cli_operational_defaults_and_explicit_override(self):
        script=r"""
import os,sys
from unittest.mock import patch,Mock
from pathlib import Path
from field_ble_quality_store import RefreshResult
import direct_sync_worker as worker
import map_sync_worker as map_worker
from contextlib import nullcontext
os.environ.update(RESEARCH_BASE_URL='https://example.invalid',RESEARCH_API_KEY='local-fake-key')
db=sys.argv[1]
for extra, expected in (([],7200),(['--interval-seconds','300'],3600),(['--interval-seconds','5400'],5400)):
    with patch.object(sys,'argv',['worker','--db',db,'--once',*extra]), \
         patch.object(worker,'HistoryClient'), \
         patch.object(worker,'refresh_field_ble_checkpoints',return_value=RefreshResult(0,0,None)), \
         patch.object(worker,'run_cycle',return_value=[]) as run:
        assert worker.main()==0
        assert run.call_args.args[2].total_seconds()==expected
with patch.object(sys,'argv',['map','--db',db,'--once']), \
     patch.object(map_worker,'MapClient'), \
     patch.object(map_worker,'map_owner',return_value=nullcontext()), \
     patch.object(map_worker,'run_worker',return_value=0) as run:
    assert map_worker.main()==0
    assert run.call_args.kwargs['interval_seconds']==90
"""
        self.run_custom(["-c",script,str(self.path)],
                        {"history_interval_seconds":7200,"map_interval_seconds":90})


    def test_runtime_settings_revision_history_preserves_previous_version_and_first_use(self):
        default=AnalysisSettings()
        other=replace(default,history_interval_seconds=600)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            bind_policy(db,settings=default,clock=lambda:NOW)
            from datetime import timedelta
            later=NOW+timedelta(minutes=1)
            bind_policy(db,settings=other,clock=lambda:later)
            bind_policy(db,settings=other,clock=lambda:later+timedelta(minutes=1))
            first=describe_policy(db,settings=default)
            second=describe_policy(db,settings=other)
            self.assertEqual(first["bound_at"],second["bound_at"])
            self.assertEqual(later,datetime.fromisoformat(second["settings_first_used_at"]))
            self.assertEqual(NOW,datetime.fromisoformat(first["settings_first_used_at"]))
            self.assertEqual(2,db.execute("SELECT COUNT(*) FROM analysis_policy_settings_revisions").fetchone()[0])
