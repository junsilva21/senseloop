import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sensor_analysis.history import SENSORS, assess_history, canonical_sensor, nearest_direct

AT = datetime(2026, 11, 24, 3, tzinfo=timezone.utc)
TS = int(AT.timestamp())


def sample(row=None, **kwargs):
    source = dict(sensor="sensor 01", mode="direct", timestamp=TS, temp=20, co2=500)
    source.update(row or {})
    return assess_history(source, AT, **kwargs)


class HistoryTests(unittest.TestCase):
    def test_registry_and_exclusions(self):
        self.assertEqual(34, len(set(SENSORS)))
        for n, expected in enumerate([7, 15, 31, 32, 33], 1):
            self.assertEqual(canonical_sensor(f"opensrc{n}"), f"sensor {expected:02d}")
        for name in ("vs01", "vs02", "pws01", "sensor 35", "sensor 00", None):
            self.assertIsNone(canonical_sensor(name))

    def test_invalid_identity_retains_raw_and_blocks_use(self):
        raw = {"sensor": "pws01", "mode": "other", "temp": 12, "timestamp": TS}
        result = assess_history(raw, AT)
        self.assertEqual(set(result.input_errors), {"UNMANAGED_SENSOR", "UNKNOWN_MODE"})
        self.assertIsNone(result.usable_value("TEMP"))
        raw["temp"] = 99
        self.assertEqual(12, result.raw["temp"])

    def test_inclusive_field_ranges(self):
        for value, error in [(-40,None),(85,None),(-40.1,"OUT_OF_RANGE"),(-50,"READ_FAILURE")]:
            self.assertEqual(error, sample({"temp":value}).temperature.error)
        for value, error in [(400,None),(64999,None),(399,"OUT_OF_RANGE"),(0,"READ_FAILURE"),
                             (65000,"SATURATED"),(None,"MISSING"),(True,"INVALID_NUMBER")]:
            self.assertEqual(error, sample({"co2":value}).gas.error)

    def test_future_cutoff_uses_original_evaluation(self):
        for delta, ok in [("29.999",True),("30",True),("30.001",False)]:
            row = sample({"timestamp": str(Decimal(TS) + Decimal(delta))})
            self.assertEqual(ok, row.usable_value("TEMP") is not None)
            self.assertEqual(AT, row.evaluated_at)
            self.assertEqual(() if ok else ("FUTURE_TIMESTAMP",), row.input_errors)

    def test_unusable_timestamp_does_not_become_current_time(self):
        for value in ("", None, "NaN", True, "garbage"):
            row = sample({"timestamp": value})
            self.assertIsNone(row.measured_at)
            self.assertIsNone(row.usable_value("TEMP"))

    def test_known_zero_only_affects_configured_path_and_field(self):
        row = sample({"sensor":"opensrc3", "mode":"mobile", "temp":0})
        self.assertEqual("KNOWN_ZERO", row.temperature.error)
        self.assertEqual(500, row.usable_value("ECO2"))
        self.assertIsNone(row.usable_value("CO2"))
        self.assertEqual(0, sample({"temp":0}).usable_value("TEMP"))
        self.assertEqual(0, sample({"sensor":"opensrc3","mode":"mobile","temp":0},
                                   known_zero_paths=frozenset()).usable_value("TEMP"))

    def test_nearest_valid_same_metric_same_sensor(self):
        mobile = sample({"mode":"mobile","timestamp":TS-120})
        early = sample({"timestamp":TS-180})
        late = sample({"timestamp":TS-60})
        ignored = [sample({"sensor":"sensor 02","timestamp":TS-120}),
                   sample({"temp":-50,"timestamp":TS-120}), mobile]
        self.assertIs(early, nearest_direct(mobile, ignored+[late,early], "TEMP"))
        self.assertIs(late, nearest_direct(mobile, [late], "TEMP"))
        self.assertIsNone(nearest_direct(mobile,[sample({"timestamp":TS-180.001})],"TEMP"))
        self.assertIsNone(nearest_direct(mobile,[early],"CO2"))

    def test_timezones_and_clock(self):
        with self.assertRaises(ValueError):
            assess_history({}, AT.replace(tzinfo=None))
        local = AT.astimezone(timezone(timedelta(hours=9)))
        self.assertEqual(AT, assess_history({"timestamp": TS}, local).measured_at)
