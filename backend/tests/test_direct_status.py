import unittest
from datetime import datetime, timedelta, timezone

from direct_status import DirectReason, evaluate_direct


NOW = datetime(2026, 12, 1, 7, tzinfo=timezone.utc)


class DirectStatusTest(unittest.TestCase):
    def test_delay_and_stale_boundaries(self):
        for seconds, reason, need in [
            (299, None, "LOW"),
            (300, DirectReason.DELAYED, "MEDIUM"),
            (3599, DirectReason.DELAYED, "MEDIUM"),
            (3600, DirectReason.STALE, "HIGH"),
        ]:
            with self.subTest(seconds=seconds):
                result = evaluate_direct(
                    evaluated_at=NOW,
                    last_direct_at=NOW - timedelta(seconds=seconds),
                    latest_available=True,
                )
                self.assertEqual(reason, result.reason)
                self.assertEqual(need, result.recheck_need)

    def test_outage_preserves_existing_reason(self):
        result = evaluate_direct(
            evaluated_at=NOW,
            last_direct_at=NOW - timedelta(hours=2),
            latest_available=False,
            previous_reason=DirectReason.DELAYED,
        )
        self.assertEqual(DirectReason.DELAYED, result.reason)
        self.assertEqual("MEDIUM", result.recheck_need)
        self.assertFalse(result.latest_available)
        self.assertIsNone(result.age)

    def test_no_measurement_leaves_need_unknown(self):
        result = evaluate_direct(
            evaluated_at=NOW,
            last_direct_at=None,
            latest_available=True,
        )
        self.assertIsNone(result.reason)
        self.assertIsNone(result.recheck_need)

    def test_missing_direct_history_preserves_previous_reason(self):
        result = evaluate_direct(
            evaluated_at=NOW,
            last_direct_at=None,
            latest_available=True,
            previous_reason=DirectReason.DELAYED,
        )
        self.assertTrue(result.latest_available)
        self.assertEqual(DirectReason.DELAYED, result.reason)
        self.assertEqual("MEDIUM", result.recheck_need)
        self.assertIsNone(result.age)

    def test_fresh_direct_measurement_clears_stale_reason(self):
        result = evaluate_direct(
            evaluated_at=NOW,
            last_direct_at=NOW - timedelta(seconds=10),
            latest_available=True,
            previous_reason=DirectReason.STALE,
        )
        self.assertIsNone(result.reason)
        self.assertEqual("LOW", result.recheck_need)