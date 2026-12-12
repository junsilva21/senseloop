"""완료 쿨타임: 같은 사용자·센서는 최종 완료 시각부터 30분 동안 다시 시작할 수 없다."""
import sqlite3
import unittest

import main

COMPLETED = "2026-12-10T09:57:22.000000+00:00"


class CompletionCooldownTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        main.prepare_attempts(self.db)  # 테이블 생성 뒤 BEGIN IMMEDIATE
        self.db.execute(
            """INSERT INTO mission_monsters (session_id, instance_id, user_id, sensor_id,
                species_id, grade, element, acquired_at, cooldown_until)
               VALUES ('s1', 'i1', 'u1', 'sensor 07', 'normal-earth', 'NORMAL', 'EARTH', ?, ?)""",
            (COMPLETED, main.add_ms(COMPLETED, main.COMPLETION_COOLDOWN_MS)),
        )
        self.sensor07 = next(m for m in main.demo_missions() if m.sensorId == "sensor 07")

    def availability(self, offset_ms, user="u1", sensor=None):
        item = sensor or self.sensor07
        return main.apply_availability(self.db, item, user, main.add_ms(COMPLETED, offset_ms), False)

    def test_cooldown_is_thirty_minutes(self):
        self.assertEqual(main.COMPLETION_COOLDOWN_MS, 30 * 60 * 1000)

    def test_blocked_until_exactly_thirty_minutes(self):
        just_before = self.availability(30 * 60 * 1000 - 1)
        self.assertFalse(just_before.eligible)
        self.assertEqual(just_before.unavailableReason, "MISSION_COOLDOWN")
        self.assertEqual(just_before.cooldownRemainingMs, 1)

        at_limit = self.availability(30 * 60 * 1000)
        self.assertTrue(at_limit.eligible)
        self.assertEqual(at_limit.cooldownRemainingMs, 0)

    def test_remaining_time_reported_right_after_completion(self):
        item = self.availability(0)
        self.assertEqual(item.cooldownRemainingMs, 30 * 60 * 1000)

    def test_remaining_is_exact_at_interior_milliseconds(self):
        cutoff_in_ms = 30 * 60 * 1000
        self.assertEqual(2007, self.availability(cutoff_in_ms - 2007).cooldownRemainingMs)

    def test_preserve_preexisting_six_hour_deadline(self):
        legacy_ms = 6 * 60 * 60 * 1000
        self.db.execute("UPDATE mission_monsters SET cooldown_until=? WHERE session_id='s1'",
                        (main.add_ms(COMPLETED, legacy_ms),))
        after_half_hour = self.availability(30 * 60 * 1000)
        self.assertFalse(after_half_hour.eligible)
        self.assertEqual(legacy_ms - 30 * 60 * 1000, after_half_hour.cooldownRemainingMs)
        self.assertTrue(self.availability(legacy_ms).eligible)

    def test_gps_timeout_still_has_a_five_minute_limit(self):
        self.db.execute("DELETE FROM mission_monsters")
        self.db.execute(
            """INSERT INTO attempts
               (session_id,user_id,sensor_id,request_id,core_version,status,reason,started_at,gps_deadline,snapshot)
               VALUES ('gps-session','u1','sensor 07','request','core','FAILED','GPS_EXPIRED',?,?,'{}')""",
            (main.add_ms(COMPLETED, -180_000), COMPLETED),
        )
        self.assertEqual(1, self.availability(299_999).cooldownRemainingMs)
        self.assertTrue(self.availability(300_000).eligible)

    def test_other_user_and_other_sensor_are_not_blocked(self):
        self.assertTrue(self.availability(0, user="u2").eligible)
        other = next(m for m in main.demo_missions() if m.sensorId != "sensor 07" and m.eligible)
        self.assertTrue(self.availability(0, sensor=other).eligible)


if __name__ == "__main__":
    unittest.main()
