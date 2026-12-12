"""Scoped known-issue lifecycle and its effect on new analysis inputs."""
import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from direct_history_pipeline import collect_direct_window
from direct_temperature_dataset import read_temperature_dataset, DATASET_RULE_VERSION
from analysis_snapshot import read_analysis_snapshot
from known_sensor_issues import (
    KnownIssueConflict, builtin_issue_references, main, read_known_issues,
    register_known_issue, resolve_known_issue,
)
from sensor_analysis.history import assess_history, RULE_VERSION
from sensor_analysis.ble_quality import assess_ble_quality, BLE_INPUT_RULE_VERSION
from mobile_history_pipeline import collect_mobile_window
from test_ble_measurement_time import event
from test_sensor_read_model import HistorySource

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)


class KnownSensorIssuesTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def register(self, **changes):
        fields = dict(issue_id="issue-1", sensor_id="opensrc3", mode="mobile",
                      metric="TEMP", issue_code="KNOWN_ZERO", evidence="Verified fixture evidence",
                      actor="operator-a", at=NOW, rule_version="test-rule-1")
        fields.update(changes)
        return register_known_issue(self.db, **fields)

    def resolve(self, **changes):
        fields = dict(issue_id="issue-1", evidence="Verified fixture repair",
                      actor="operator-b", at=NOW+timedelta(minutes=5), rule_version="test-rule-2")
        fields.update(changes)
        return resolve_known_issue(self.db, **fields)

    def report(self, **kwargs):
        return read_known_issues(self.db, as_of=kwargs.pop("as_of", NOW+timedelta(hours=1)), **kwargs)

    def test_builtin_scope_differs_between_input_and_dataset(self):
        refs = builtin_issue_references()
        self.assertEqual(8, len(refs))
        self.assertEqual({"sensor 31","sensor 32"}, {x["sensor_id"] for x in refs})
        self.assertEqual({"TEMP","HUMIDITY"}, {x["metric"] for x in refs})
        self.assertEqual({"ble"}, {x["mode"] for x in refs if x["metric"] == "HUMIDITY"})
        self.assertTrue(all(not x["can_resolve_in_register"] for x in refs))
        for ref in refs:
            expected = {"direct":("DIRECT_TEMPERATURE_DATASET",DATASET_RULE_VERSION),
                        "mobile":("HISTORY_INPUT",RULE_VERSION),
                        "ble":("BLE_INPUT",BLE_INPUT_RULE_VERSION)}
            self.assertEqual(expected[ref["mode"]], (ref["application"],ref["rule_version"]))
        empty = self.report(sensor_id="sensor 01")
        self.assertEqual("NOT_INITIALIZED",empty["registry_status"])
        self.assertEqual([],empty["builtin_policy_references"])
        self.assertFalse(empty["runtime_policy_changed"])
        self.assertEqual([], self.db.execute("SELECT name FROM sqlite_master").fetchall())

    def test_lifecycle_as_of_and_recurrence_preserve_previous_evidence(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            first = self.register()
            self.assertEqual("OPEN", first["status"])
            self.assertEqual("sensor 31", first["sensor_id"])
            self.assertEqual(first, self.register(sensor_id="sensor 31"))
            resolved = self.resolve()
            self.assertEqual(resolved,self.resolve())
            self.assertEqual(resolved,self.register())
        before = self.report(as_of=NOW)["registered_issues"][0]
        self.assertEqual("OPEN",before["status"])
        self.assertIsNone(before["resolved_by"])
        self.assertEqual([],self.report(as_of=NOW-timedelta(microseconds=1))["registered_issues"])
        exact = self.report(as_of=NOW+timedelta(minutes=5))["registered_issues"][0]
        self.assertEqual("RESOLVED",exact["status"])
        self.assertEqual("operator-a",exact["registered_by"])
        self.assertEqual("operator-b",exact["resolved_by"])
        self.assertEqual("test-rule-1",exact["registration_rule_version"])
        self.assertEqual("test-rule-2",exact["resolution_rule_version"])
        self.assertEqual("Verified fixture repair",exact["resolution_evidence"])
        self.assertEqual([], self.report(active_only=True)["registered_issues"])
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register(issue_id="issue-2",at=NOW+timedelta(minutes=6))
        all_rows = self.report()["registered_issues"]
        self.assertEqual(["RESOLVED","OPEN"],[x["status"] for x in all_rows])
        self.assertEqual(["issue-2"],[x["issue_id"] for x in self.report(active_only=True)["registered_issues"]])

    def test_only_exact_scope_matches_unconfirmed_is_not_wildcard(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register()
            self.register(issue_id="issue-2",mode="unconfirmed",metric="HUMIDITY")
            self.register(issue_id="issue-3",metric="ECO2",issue_code="GAS_DRIFT")
            self.register(issue_id="issue-4",sensor_id="sensor 32")
            self.resolve()
        self.assertEqual([], self.report(sensor_id="sensor 31",mode="direct",metric="TEMP")["registered_issues"])
        self.assertEqual([], self.report(sensor_id="sensor 31",mode="ble",metric="HUMIDITY")["registered_issues"])
        pending = self.report(sensor_id="sensor 31",mode="unconfirmed")["registered_issues"]
        self.assertEqual(["issue-2"],[x["issue_id"] for x in pending])
        self.assertEqual("UNCONFIRMED",pending[0]["scope_status"])
        self.assertEqual(["issue-3"],[x["issue_id"] for x in self.report(sensor_id="sensor 31",
                         mode="mobile",metric="ECO2",active_only=True)["registered_issues"]])
        self.assertEqual(["issue-4"],[x["issue_id"] for x in self.report(sensor_id="sensor 32",
                         mode="mobile",metric="TEMP",active_only=True)["registered_issues"]])

    def test_conflicts_and_backdated_recurrences_are_rejected(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register()
            with self.assertRaises(KnownIssueConflict):
                self.register(evidence="Different evidence")
            with self.assertRaises(KnownIssueConflict):
                self.register(issue_id="another-active")
            with self.assertRaises(ValueError):
                self.resolve(at=NOW-timedelta(seconds=1))
            self.resolve()
            with self.assertRaises(KnownIssueConflict):
                self.resolve(evidence="Different fix")
            with self.assertRaises(KnownIssueConflict):
                self.register(issue_id="backdated",at=NOW+timedelta(minutes=1))
            with self.assertRaises(KnownIssueConflict):
                self.resolve(issue_id="not-present")
        self.assertEqual(1,len(self.report()["registered_issues"]))
        self.assertEqual("RESOLVED",self.report()["registered_issues"][0]["status"])

    def test_validation_and_explicit_transaction(self):
        with self.assertRaises(ValueError):
            self.register()
        with self.assertRaises(ValueError):
            self.resolve()
        self.db.execute("BEGIN IMMEDIATE")
        for values in ({"sensor_id":"sensor 99"},{"mode":"all"},{"metric":"ALL"},
                       {"evidence":" "},{"actor":""},{"rule_version":""},
                       {"at":NOW.replace(tzinfo=None)},{"issue_code":"bad code"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.register(**values)
        self.assertEqual("NOT_INITIALIZED",self.report()["registry_status"])
        self.db.rollback()
        self.assertEqual([],self.db.execute("SELECT name FROM sqlite_master").fetchall())

    def test_caller_rollback_includes_registry_and_source_changes(self):
        self.db.execute("CREATE TABLE caller_source(value TEXT)")
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("INSERT INTO caller_source VALUES('fixture')")
        self.register()
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(1,len(self.report()["registered_issues"]))
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual([],self.db.execute("SELECT * FROM caller_source").fetchall())
        self.assertEqual("NOT_INITIALIZED",self.report()["registry_status"])
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register()
        self.db.execute("BEGIN IMMEDIATE")
        self.resolve()
        self.db.rollback()
        self.assertEqual("OPEN",self.report()["registered_issues"][0]["status"])

    def test_read_only_cli_no_creation_or_mutation(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register()
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True)) as reader:
            result = read_known_issues(reader,as_of=NOW,sensor_id="opensrc3",mode="mobile")
            self.assertFalse(reader.in_transaction)
        self.assertEqual(1,len(result["registered_issues"]))
        self.assertEqual(before,self.path.read_bytes())
        with patch("sys.argv",["known_sensor_issues","--db",str(self.path),"--sensor","sensor 31",
                               "--mode","mobile"]),redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0,main())
        self.assertEqual("issue-1",json.loads(out.getvalue())["registered_issues"][0]["issue_id"])
        self.assertEqual(before,self.path.read_bytes())
        missing=self.path.with_name("missing.sqlite3")
        for args in (["--db",str(missing)],["--db",str(self.path),"--resolve","issue-1"]):
            with patch("sys.argv",["known_sensor_issues",*args]),redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    main()
                self.assertEqual(2,exc.exception.code)
        self.assertFalse(missing.exists())

    def test_register_and_resolve_do_not_reclassify_measurements_or_ads(self):
        raw = {"sensor":"sensor 31","mode":"mobile","timestamp":NOW.timestamp(),"temp":0,"co2":500}
        before = assess_history(raw,NOW)
        self.assertEqual("KNOWN_ZERO",before.temperature.error)
        self.assertIsNone(before.gas.error)
        self.assertIsNone(assess_history({**raw,"mode":"direct"},NOW).temperature.error)
        self.assertIsNone(assess_history({**raw,"sensor":"sensor 01"},NOW).temperature.error)
        self.assertIsNone(assess_history({**raw,"temp":20},NOW).temperature.error)
        field = event("e1",NOW,NOW,packet_type="OPENSRC",name="opensrc3",temperature=0,gas=500)
        field["sensorId"]="sensor 31"
        binding = {"labId":"sensor 31","packetType":"OPENSRC","bleName":"opensrc3"}
        ble = assess_ble_quality(field,binding,"fixture-session")
        self.assertEqual("KNOWN_ZERO",ble.temperature.error)
        self.assertIsNone(ble.gas.error)
        self.assertTrue(field["targetObserved"])
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register()
            self.resolve()
        self.assertEqual(before,assess_history(raw,NOW))
        self.assertEqual(ble,assess_ble_quality(field,binding,"fixture-session"))
        report=self.report(sensor_id="sensor 31",mode="mobile")
        self.assertEqual("RESOLVED",report["registered_issues"][0]["status"])
        self.assertEqual("BUILTIN_TEMPERATURE_EXCLUSION",report["builtin_policy_references"][0]["effect"])

    def test_direct_dataset_only_excludes_known_zero_sensors(self):
        first = datetime(2026,12,9,15,tzinfo=timezone.utc)
        last = first+timedelta(days=1)
        for sensor in ("sensor 31","sensor 01"):
            raw = {"sensor":sensor,"mode":"direct","timestamp":first.timestamp(),"temp":0,"co2":500}
            result=collect_direct_window(self.path,HistorySource([raw]),sensor=sensor,
                                         start=first,end=last,clock=lambda:last)
            self.assertTrue(result.complete)
        data=read_temperature_dataset(self.db,last.astimezone(timezone(timedelta(hours=9))).date()-timedelta(days=1),
                                      evaluated_at=last,sensors=("sensor 31","sensor 01"))
        self.assertTrue(data.complete)
        self.assertEqual({"sensor 31":0,"sensor 01":1},data.counts_by_sensor)

    def test_registered_metadata_leaves_existing_assessments_and_shared_decision_intact(self):
        sensor = "sensor 31"
        raw = {"sensor":sensor,"mode":"direct","timestamp":(NOW-timedelta(minutes=1)).timestamp(),
               "temp":20,"co2":500}
        self.assertTrue(collect_direct_window(self.path,HistorySource([raw]),sensor=sensor,
                        start=NOW-timedelta(hours=1),end=NOW,clock=lambda:NOW).complete)
        tables = ("history_sync_pages","direct_history_assessments","direct_history_windows",
                  "measurement_quality_checkpoints","measurement_quality_seen","measurement_quality_transitions")
        before = {table:self.db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
        snapshot = read_analysis_snapshot(self.db,sensors=(sensor,),clock=lambda:NOW)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register(mode="direct",issue_code="REPORTED_TEMP_PROBLEM")
            self.resolve()
        self.assertEqual(before,{table:self.db.execute(f"SELECT * FROM {table}").fetchall() for table in tables})
        current = read_analysis_snapshot(self.db,sensors=(sensor,),clock=lambda:NOW)
        scopes = current["sensors"][sensor].pop("known_issues")
        self.assertEqual("REGISTER_ONLY", scopes[0]["effect"])
        self.assertEqual([], snapshot["sensors"][sensor].pop("known_issues"))
        self.assertEqual(snapshot,current)

    def test_registered_zero_applies_only_during_effective_sensor_and_path(self):
        sensor = "sensor 01"

        def collect(sensor_id, mode, at):
            raw = {"sensor": sensor_id, "mode": mode,
                   "timestamp": (at - timedelta(seconds=30)).timestamp(), "temp": 0, "co2": 500}
            collector = collect_direct_window if mode == "direct" else collect_mobile_window
            result = collector(self.path, HistorySource([raw]), sensor=sensor_id,
                               start=at-timedelta(minutes=1), end=at, clock=lambda:at)
            self.assertTrue(result.complete)

        collect(sensor, "direct", NOW-timedelta(minutes=1))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.register(sensor_id=sensor, mode="direct")
            self.register(issue_id="scope-unknown", sensor_id="sensor 02", mode="unconfirmed")
            self.register(issue_id="mobile-only", sensor_id="sensor 03", mode="mobile")
        self.assertTrue(self.report(as_of=NOW, sensor_id=sensor)["runtime_policy_changed"])
        self.assertFalse(self.report(as_of=NOW, sensor_id="sensor 02")["runtime_policy_changed"])
        for owner, mode in ((sensor,"direct"),(sensor,"mobile"),("sensor 02","direct"),("sensor 03","mobile")):
            collect(owner, mode, NOW)

        active = read_analysis_snapshot(self.db,sensors=(sensor,),clock=lambda:NOW)["sensors"][sensor]
        self.assertEqual("TEMPERATURE_ZERO_EXCLUSION", active["known_issues"][0]["effect"])
        self.assertEqual("test-rule-1", active["known_issues"][0]["rule_version"])
        self.assertTrue(any(r["mode"]=="direct" and r["metric"]=="TEMP"
                            and any("KNOWN_ZERO" in e["errors"] for e in r["evidence"])
                            for r in active["active_reasons"]))

        end = NOW+timedelta(minutes=5)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.resolve(at=end)
        collect(sensor, "direct", end)
        self.assertFalse(self.report(as_of=end, sensor_id=sensor)["runtime_policy_changed"])
        current = read_analysis_snapshot(self.db,sensors=(sensor,),clock=lambda:end)["sensors"][sensor]
        self.assertEqual([], current["known_issues"])
        rows = self.db.execute("""SELECT sensor,mode,json_extract(temperature,'$.error'),
            json_extract(gas,'$.error') FROM direct_history_assessments ORDER BY sensor,mode,measured_at""").fetchall()
        self.assertEqual([
            (sensor, "direct", None, None),
            (sensor, "direct", "KNOWN_ZERO", None),
            (sensor, "direct", None, None),
            (sensor, "mobile", None, None),
            ("sensor 02", "direct", None, None),
            ("sensor 03", "mobile", "KNOWN_ZERO", None),
        ],rows)


if __name__ == "__main__":
    unittest.main()
