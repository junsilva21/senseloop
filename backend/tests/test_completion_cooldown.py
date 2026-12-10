"""완료 쿨타임: 같은 사용자·센서는 최종 완료 시각부터 30분 동안 다시 시작할 수 없다."""
import sqlite3
import unittest
from contextlib import closing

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

    def test_other_user_and_other_sensor_are_not_blocked(self):
        self.assertTrue(self.availability(0, user="u2").eligible)
        other = next(m for m in main.demo_missions() if m.sensorId != "sensor 07" and m.eligible)
        self.assertTrue(self.availability(0, sensor=other).eligible)


if __name__ == "__main__":
    unittest.main()
