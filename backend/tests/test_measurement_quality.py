import unittest
from datetime import datetime, timedelta, timezone

from direct_status import DirectReason
from sensor_read_model import DirectSnapshot, FieldEvidence, summarize_confirmed_reasons
from sensor_analysis.history import assess_history
from sensor_analysis.quality import QualityScope, evaluate_measurement_quality

NOW = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
SENSOR = "sensor 01"


def sample(minutes, *, arrival=None, temp=20, gas=500, sensor=SENSOR,
           mode="direct", gas_kind=None, **extra):
    measured = NOW + timedelta(minutes=minutes)
    evaluated = NOW + timedelta(minutes=arrival if arrival is not None else minutes)
    return assess_history({
        "sensor": sensor, "mode": mode, "timestamp": measured.timestamp(),
        "temp": temp, "co2": gas, **extra,
    }, evaluated, gas_kind=gas_kind)


def report(rows, minutes):
    return evaluate_measurement_quality(rows, as_of=NOW + timedelta(minutes=minutes))


def reasons(result, metric="TEMP", mode="direct", sensor=SENSOR):
    snapshot = result.snapshots.get(QualityScope(sensor, mode, metric))
    return {reason.code: reason for reason in snapshot.reasons} if snapshot else {}


class MeasurementQualityTest(unittest.TestCase):
    def test_single_field_error_does_not_invalidate_other_field(self):
        result = report([sample(0, temp=-50)], 0)
        warning = reasons(result)["MEASUREMENT_ERROR"]
        self.assertEqual(("CAUTION", "MEDIUM"), (warning.state, warning.need_level))
        self.assertEqual(("READ_FAILURE",), warning.evidence[0].errors)
        self.assertEqual({}, reasons(result, "GAS_UNKNOWN"))

    def test_three_distinct_errors_with_equal_values_promote_at_ten_minute_boundary(self):
        rows = [sample(n, temp=-50) for n in (0, 5, 10)]
        result = report(rows, 10)
        reason = reasons(result)["PERSISTENT_MEASUREMENT_ERROR"]
        self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"), (reason.state, reason.need_level))
        self.assertEqual(3, len(reason.evidence))
        self.assertEqual(NOW + timedelta(minutes=10), reason.activated_at)
        outside = report([sample(n, temp=-50) for n in (0, 5, 10.01)], 11)
        self.assertNotIn("PERSISTENT_MEASUREMENT_ERROR", reasons(outside))

    def test_duplicate_timestamp_and_normal_between_errors_do_not_promote(self):
        duplicate = [sample(0, temp=-50, raw_id=n) for n in range(3)]
        self.assertNotIn("PERSISTENT_MEASUREMENT_ERROR", reasons(report(duplicate, 0)))
        mixed = [sample(0, temp=-50), sample(1), sample(2, temp=-50)]
        self.assertNotIn("PERSISTENT_MEASUREMENT_ERROR", reasons(report(mixed, 2)))

    def test_history_window_aging_and_other_path_cannot_clear_promotion(self):
        rows = [sample(n, temp=-50) for n in (0, 1, 2)]
        rows += [sample(n, mode="mobile") for n in (3, 4, 5)]
        rows += [sample(n, sensor="sensor 02") for n in (3, 4, 5)]
        result = report(rows, 60)
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR", reasons(result))
        self.assertEqual({}, reasons(result, mode="mobile"))
        self.assertEqual({}, reasons(result, sensor="sensor 02"))

    def test_one_normal_clears_warning_but_three_are_required_for_persistent(self):
        rows = [sample(n, temp=-50, gas=0) for n in (0, 1, 2)]
        rows += [sample(n, gas=0) for n in (3, 4, 5)]
        one = report(rows, 3)
        self.assertNotIn("MEASUREMENT_ERROR", reasons(one))
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR", reasons(one))
        two = report(rows, 4)
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR", reasons(two))
        three = report(rows, 5)
        self.assertEqual({}, reasons(three))
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR", reasons(three, "GAS_UNKNOWN"))
        cleared = [e for e in three.transitions if e.action == "CLEARED" and e.scope.metric == "TEMP"]
        self.assertEqual(["MEASUREMENT_ERROR", "PERSISTENT_MEASUREMENT_ERROR"],
                         [e.code for e in cleared])
        self.assertEqual(3, len(cleared[-1].evidence))

    def test_old_backfill_does_not_create_recent_promotion_or_reverse_recovery(self):
        old = [sample(n, arrival=60, temp=-50) for n in (0, 1, 2)]
        self.assertNotIn("PERSISTENT_MEASUREMENT_ERROR", reasons(report(old, 60)))
        rows = [sample(n, temp=-50) for n in (0, 1, 2)]
        rows += [sample(n) for n in (3, 4, 5)]
        rows += [sample(1.5, arrival=61, temp=-50)]
        self.assertEqual({}, reasons(report(reversed(rows), 61)))

    def test_same_time_conflict_cannot_prove_recovery(self):
        rows = [sample(n, temp=-50) for n in (0, 1, 2)]
        rows += [sample(3), sample(4), sample(5, temp=20), sample(5, temp=21)]
        result = report(rows, 5)
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR", reasons(result))
        self.assertTrue(result.snapshots[QualityScope(SENSOR, "direct", "TEMP")].latest[-1].ambiguous)
        self.assertEqual({}, reasons(report(rows + [sample(n) for n in (6, 7, 8)], 8)))

    def test_timestamp_error_has_separate_scope_and_is_never_counted_as_three(self):
        invalid = [sample(n, timestamp="bad", raw_id=n, temp=-50) for n in (0, 1, 2)]
        result = report(invalid, 2)
        self.assertEqual({}, reasons(result))
        warning = reasons(result, "TIMESTAMP")["TIMESTAMP_ERROR"]
        self.assertIsNone(warning.evidence[0].measured_at)
        self.assertEqual("MEDIUM", warning.need_level)
        self.assertEqual({}, reasons(report(invalid + [sample(3)], 3), "TIMESTAMP"))

    def test_future_error_stays_quarantined_and_retransmission_cannot_recover(self):
        future = sample(2, arrival=0)
        self.assertEqual(("FUTURE_TIMESTAMP",), future.input_errors)
        retry = assess_history(future.raw, NOW + timedelta(hours=1))
        result = report([future, retry], 60)
        self.assertIn("TIMESTAMP_ERROR", reasons(result, "TIMESTAMP"))
        self.assertEqual({}, reasons(result))
        self.assertEqual({}, reasons(report([future, retry, sample(61)], 61), "TIMESTAMP"))

    def test_known_zero_and_gas_kinds_are_not_mixed(self):
        bad = [sample(n, mode="mobile", sensor="sensor 31", temp=0, gas=0,
                      gas_kind="ECO2") for n in (0, 1, 2)]
        other_kind = [sample(n, mode="mobile", sensor="sensor 31", gas_kind="CO2")
                      for n in (3, 4, 5)]
        result = report(bad + other_kind, 5)
        self.assertEqual({}, reasons(result, mode="mobile", sensor="sensor 31"))
        self.assertIn("PERSISTENT_MEASUREMENT_ERROR",
                      reasons(result, "ECO2", "mobile", "sensor 31"))
        self.assertEqual({}, reasons(result, "CO2", "mobile", "sensor 31"))

    def test_no_data_unmanaged_and_future_assessments_are_excluded(self):
        rows = [sample(0, sensor="pws01", temp=-50), sample(0, mode="other", temp=-50),
                sample(3, temp=-50)]
        self.assertEqual({}, report(rows, 2).snapshots)
        self.assertEqual({}, report([], 30).snapshots)

    def test_timestamp_warning_cannot_clear_on_old_or_same_batch_data(self):
        rows = [sample(0), sample(2, timestamp="bad"), sample(2)]
        self.assertIn("TIMESTAMP_ERROR", reasons(report(rows, 2), "TIMESTAMP"))
        rows += [sample(1, arrival=3)]
        self.assertIn("TIMESTAMP_ERROR", reasons(report(rows, 3), "TIMESTAMP"))
        rows += [sample(4)]
        self.assertEqual({}, reasons(report(rows, 4), "TIMESTAMP"))

    def test_combined_status_uses_highest_confirmed_quality_and_preserves_other_reasons(self):
        direct = DirectSnapshot(SENSOR, reason=DirectReason.STALE)
        field = FieldEvidence(None, None, None, True, None)
        warning = tuple(reasons(report([sample(0, temp=-50)], 0)).values())
        repeated = tuple(reasons(report([sample(n, temp=-50) for n in (0, 1, 2)], 2)).values())
        self.assertEqual(("CAUTION", "HIGH"), summarize_confirmed_reasons(
            direct, field, missing_inputs=("quality coverage",), quality_reasons=warning))
        self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"), summarize_confirmed_reasons(
            direct, field, missing_inputs=("quality coverage",), quality_reasons=repeated))
        self.assertEqual(("CAUTION", "HIGH"), summarize_confirmed_reasons(
            direct, field, missing_inputs=("quality coverage",), quality_reasons=()))
        self.assertEqual(("CAUTION", "MEDIUM"), summarize_confirmed_reasons(
            DirectSnapshot(SENSOR), field, missing_inputs=("coverage",), quality_reasons=warning))
        self.assertEqual(("PENDING", None), summarize_confirmed_reasons(
            DirectSnapshot(SENSOR), field, missing_inputs=("coverage",)))

    def test_different_paths_do_not_combine_for_three_errors(self):
        rows = [sample(0, temp=-50), sample(1, temp=-50, mode="mobile"),
                sample(2, temp=-50)]
        for mode in ("direct", "mobile"):
            self.assertNotIn("PERSISTENT_MEASUREMENT_ERROR", reasons(report(rows, 2), mode=mode))

    def test_recovery_requires_three_consecutive_normals_after_new_error(self):
        rows = [sample(n, temp=-50) for n in (0, 1, 2)]
        rows += [sample(3), sample(4), sample(5, temp=-50),
                 sample(6), sample(7), sample(8)]
        code = "PERSISTENT_MEASUREMENT_ERROR"
        scope = QualityScope(SENSOR, "direct", "TEMP")
        # Normal, normal, error, normal, normal: no recovery.
        for minute in range(3, 8):
            with self.subTest(minute=minute):
                result = report(rows, minute)
                reason = reasons(result)[code]
                self.assertEqual(("INSPECTION_CANDIDATE", "HIGH"),
                                 (reason.state, reason.need_level))
                self.assertEqual(NOW + timedelta(minutes=2), reason.activated_at)
                self.assertFalse(any(e.scope == scope and e.code == code and
                                     e.action == "CLEARED" for e in result.transitions))
        # The latest three normals must all follow the intervening error.
        recovered = report(rows, 8)
        self.assertEqual({}, reasons(recovered))
        cleared = [e for e in recovered.transitions
                   if e.scope == scope and e.code == code and e.action == "CLEARED"]
        self.assertEqual(1, len(cleared))
        self.assertEqual(NOW + timedelta(minutes=8), cleared[0].at)
        self.assertEqual([NOW + timedelta(minutes=n) for n in (6, 7, 8)],
                         [item.measured_at for item in cleared[0].evidence])
