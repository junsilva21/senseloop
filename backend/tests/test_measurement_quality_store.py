import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from admin_quality_view import quality_missing_inputs
from admin_sensor_view import create_admin_router
from direct_history_pipeline import collect_direct_window
from measurement_quality_store import read_quality_checkpoints, read_recent_quality_transitions
from mobile_history_pipeline import collect_mobile_window
from sensor_analysis.quality import QualityScope

NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
SENSOR = "sensor 01"
PERSISTENT = "PERSISTENT_MEASUREMENT_ERROR"


def time(minutes):
    return NOW + timedelta(minutes=minutes)


def reading(minutes, *, sensor=SENSOR, mode="direct", temp=20, **extra):
    return dict(sensor=sensor, mode=mode, timestamp=time(minutes).timestamp(),
                temp=temp, co2=500, **extra)


class Source:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.cursors = []

    def fetch_page(self, *, cursor, **_):
        self.cursors.append(cursor)
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        rows, next_cursor = page
        return {"rows": rows, "next_cursor": next_cursor}


class QualityStoreTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "quality.sqlite3"

    def collect(self, start, end, source, *, mode="direct", sensor=SENSOR, now=None):
        collect = collect_direct_window if mode == "direct" else collect_mobile_window
        return collect(self.path, source, sensor=sensor, start=time(start), end=time(end),
                       clock=lambda: time(end if now is None else now))

    def seed(self, *, mode="direct"):
        return self.collect(-10, 0, Source((
            [reading(n, temp=-50, mode=mode) for n in (-3, -2, -1)], None)), mode=mode)

    def snapshots(self, minute=100):
        with closing(sqlite3.connect(self.path)) as db:
            return read_quality_checkpoints(db, as_of=time(minute))

    def reasons(self, *, mode="direct", metric="TEMP", minute=100):
        stored = self.snapshots(minute).get((SENSOR, mode))
        if stored is None:
            return {}
        scope = QualityScope(SENSOR, mode, metric)
        snap = stored.report.snapshots.get(scope)
        return {r.code: r for r in snap.reasons} if snap else {}

    def events(self, minute=100):
        with closing(sqlite3.connect(self.path)) as db:
            return [event for event, _ in read_recent_quality_transitions(db, SENSOR, as_of=time(minute))]

    def test_recovery_requires_three_independent_normals_across_restarts(self):
        self.seed()
        self.assertIn(PERSISTENT, self.reasons())
        # Each call reopens the DB. Mobile recovery cannot clear Direct.
        self.collect(0, 4, Source(([reading(n, mode="mobile") for n in (1, 2, 3)], None)),
                     mode="mobile")
        self.assertIn(PERSISTENT, self.reasons())
        self.collect(0, 3, Source(([reading(1), reading(2)], None)))
        self.assertIn(PERSISTENT, self.reasons())
        self.collect(3, 4, Source(([reading(3, temp=-50)], None)))
        self.collect(4, 6, Source(([reading(4), reading(5)], None)))
        self.assertIn(PERSISTENT, self.reasons())
        self.collect(6, 7, Source(([reading(6)], None)))
        self.assertEqual({}, self.reasons())
        changes = [e for e in self.events() if e.code == PERSISTENT]
        self.assertEqual(["CLEARED", "ACTIVATED"], [e.action for e in changes])
        self.assertEqual(time(7), changes[0].at)
        self.assertEqual([time(n) for n in (4, 5, 6)],
                         [e.measured_at for e in changes[0].evidence])

    def test_partial_window_and_empty_window_do_not_recover(self):
        self.seed()
        normal = [reading(n) for n in (1, 2, 3)]
        partial = self.collect(0, 4, Source((normal, "next"), TimeoutError()))
        self.assertFalse(partial.complete)
        self.assertEqual(time(0), self.snapshots()[(SENSOR, "direct")].report.evaluated_at)
        self.assertIn(PERSISTENT, self.reasons())
        resume = Source(([], None))
        self.assertTrue(self.collect(0, 4, resume, now=5).complete)
        self.assertEqual(["next"], resume.cursors)
        self.assertEqual({}, self.reasons())
        self.seed(mode="mobile")
        self.collect(0, 10, Source(([], None)), mode="mobile")
        self.assertIn(PERSISTENT, self.reasons(mode="mobile"))

    def test_duplicate_and_wrong_scope_window_do_not_add_independent_evidence(self):
        sample = reading(-1, temp=-50)
        self.collect(-5, 0, Source(([sample, sample, reading(-2, temp=-50, sensor="sensor 02"),
                                   reading(-3, temp=-50, mode="mobile"), reading(-10, temp=-50)], None)))
        first = self.snapshots()[(SENSOR, "direct")].report
        self.assertEqual(1, len(first.snapshots[QualityScope(SENSOR, "direct", "TEMP")].latest))
        self.collect(-4, 1, Source(([sample, reading(-1, temp=-50, packet="duplicate")], None)))
        self.assertNotIn(PERSISTENT, self.reasons())
        self.assertEqual(1, len(self.events()))
        # The raw row was rejected by its first query; it may enter through its valid query later.
        self.collect(-5, 1, Source(([reading(-2, temp=-50, sensor="sensor 02")], None)), sensor="sensor 02")
        other = self.snapshots()[("sensor 02", "direct")].report
        self.assertEqual(1, len(other.snapshots[QualityScope("sensor 02", "direct", "TEMP")].latest))

    def test_old_raw_deletion_does_not_erase_active_reason_or_duplicate_retransmissions(self):
        self.seed()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM history_sync_pages")
            db.execute("DELETE FROM direct_history_assessments")
        self.collect(10, 20, Source(([], None)))
        self.assertIn(PERSISTENT, self.reasons())
        self.collect(-5, 30, Source(([reading(-1, temp=-50)], None)))
        self.assertIn(PERSISTENT, self.reasons())
        self.assertEqual(1, len([e for e in self.events() if e.code == PERSISTENT]))
        self.collect(30, 34, Source(([reading(n) for n in (31, 32, 33)], None)))
        self.assertEqual({}, self.reasons())

    def test_old_completed_db_bootstraps_once_without_network(self):
        self.seed()
        self.collect(0, 3, Source(([reading(1), reading(2)], None)))
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("measurement_quality_checkpoints", "measurement_quality_seen",
                          "measurement_quality_transitions"):
                db.execute(f"DROP TABLE {table}")
        empty = Source()
        result = self.collect(0, 3, empty, now=10)
        self.assertTrue(result.complete)
        self.assertEqual([], empty.cursors)
        self.assertIn(PERSISTENT, self.reasons())
        self.assertEqual(time(3), self.snapshots()[(SENSOR, "direct")].report.evaluated_at)
        before = self.events()
        self.collect(0, 3, Source(), now=11)
        self.assertEqual(before, self.events())

    def test_missing_legacy_pages_are_marked_incomplete(self):
        self.seed()
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("measurement_quality_checkpoints", "measurement_quality_seen",
                          "measurement_quality_transitions"):
                db.execute(f"DROP TABLE {table}")
            db.execute("DELETE FROM history_sync_pages")
        self.collect(-10, 0, Source(), now=10)
        checkpoints = self.snapshots()
        self.assertTrue(checkpoints[(SENSOR, "direct")].bootstrap_incomplete)
        self.assertIn("Direct 기존 품질 이력 일부 확보 불가", quality_missing_inputs(checkpoints, SENSOR))

    def test_completion_and_quality_rollback_together_then_resume(self):
        self.seed()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER fail_quality BEFORE INSERT ON measurement_quality_transitions
                       WHEN NEW.action='CLEARED' BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect(0, 4, Source(([reading(n) for n in (1, 2, 3)], None)))
        self.assertIn(PERSISTENT, self.reasons())
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(1, db.execute("SELECT count(*) FROM direct_history_windows WHERE checked_at IS NULL").fetchone()[0])
            self.assertEqual(3, db.execute("SELECT count(*) FROM measurement_quality_seen").fetchone()[0])
            db.execute("DROP TRIGGER fail_quality")
        resume = Source()
        self.assertTrue(self.collect(0, 4, resume, now=5).complete)
        self.assertEqual([], resume.cursors)  # Final page was already saved.
        self.assertEqual({}, self.reasons())

    def test_admin_list_and_detail_use_saved_quality_without_writing(self):
        self.seed()
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = time(1)
            response = endpoint(sensor=SENSOR, need="HIGH", _=None)
        self.assertEqual(200, response.status_code)
        html = response.body.decode()
        self.assertIn("점검 후보", html)
        self.assertIn("Direct · 온도 · 지속 측정 오류", html)
        self.assertIn("측정 품질 판정 및 이력", html)
        self.assertIn("최근 품질 상태 변경 이력", html)
        self.assertIn("현장 BLE 측정값 품질 평가 미연동", html)
        self.assertIn("센서 1대", html)
        self.assertIn("센서 읽기 실패", html)
        self.assertEqual(2, len(self.events()))  # Admin view did not append events.
        self.collect(0, 4, Source(([reading(n) for n in (1, 2, 3)], None)))
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = time(5)
            recovered = endpoint(sensor=SENSOR, need="ALL", _=None).body.decode()
        self.assertIn("확인된 활성 품질 사유 없음", recovered)
        self.assertIn("해제", recovered)
        self.assertNotIn('class="state inspection_candidate"', recovered)

    def test_late_backfill_never_reopens_recovered_measurement(self):
        self.seed()
        self.collect(0, 4, Source(([reading(n) for n in (1, 2, 3)], None)))
        self.collect(-8, -2, Source(([reading(-4,temp=-50), reading(-3,temp=-50)], None)), now=12)
        self.assertEqual({}, self.reasons())
        self.assertEqual(2, len([e for e in self.events() if e.code == PERSISTENT]))

    def test_future_timestamp_remains_quarantined_on_retransmission(self):
        future = reading(2)
        self.collect(-5, 0, Source(([future], None)))
        self.assertIn("TIMESTAMP_ERROR", self.reasons(metric="TIMESTAMP"))
        self.collect(0, 4, Source(([future], None)))
        self.assertIn("TIMESTAMP_ERROR", self.reasons(metric="TIMESTAMP"))
        self.assertEqual({}, self.reasons())
        self.collect(4, 5, Source(([reading(4)], None)))
        self.assertEqual({}, self.reasons(metric="TIMESTAMP"))

    def test_mobile_partial_failure_and_resume_preserve_direct_checkpoint(self):
        self.seed()
        self.seed(mode="mobile")
        previous = self.snapshots()[(SENSOR, "direct")]
        normal = [reading(n, mode="mobile") for n in (1, 2, 3)]
        failed = self.collect(0, 4, Source((normal, "cursor"), TimeoutError()), mode="mobile")
        self.assertFalse(failed.complete)
        self.assertIn(PERSISTENT, self.reasons(mode="mobile"))
        resume = Source(([], None))
        self.collect(0, 4, resume, mode="mobile", now=6)
        self.assertEqual(["cursor"], resume.cursors)
        self.assertEqual({}, self.reasons(mode="mobile"))
        self.assertEqual(previous, self.snapshots()[(SENSOR, "direct")])

    def test_multiple_pages_count_only_latest_independent_timestamps(self):
        a, b, c = [reading(n, temp=-50) for n in (-3, -2, -1)]
        self.collect(-10, 0, Source(([c, b], "last"), ([a, c], None)))
        reason = self.reasons()[PERSISTENT]
        self.assertEqual([time(n) for n in (-3, -2, -1)],
                         [e.measured_at for e in reason.evidence])
        self.assertEqual(3, len(reason.evidence))

    def test_unknown_initial_database_is_not_normal_and_admin_does_not_create_it(self):
        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = time(1)
            html = endpoint(sensor=SENSOR, need="ALL", _=None).body.decode()
        self.assertFalse(self.path.exists())
        self.assertIn("판정 보류", html)
        self.assertIn("Direct 품질 근거 부족", html)
        self.assertIn("Mobile 품질 근거 부족", html)
        self.assertIn("품질 판정 이력 미확인", html)

    def test_legacy_replay_restores_cleared_state_and_history_once_for_both_paths(self):
        # Simulate a legacy DB: only completed source windows, raw pages and
        # original preprocessing results survive (no quality tables yet).
        for mode in ("direct", "mobile"):
            self.seed(mode=mode)
            self.collect(0, 3, Source(([reading(n, mode=mode) for n in (1, 2)], None)),
                         mode=mode)
            self.collect(3, 5, Source(([reading(4, mode=mode)], None)), mode=mode)
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("measurement_quality_checkpoints", "measurement_quality_seen",
                          "measurement_quality_transitions"):
                db.execute(f"DROP TABLE {table}")

        # Opening existing completed windows triggers the one-time bootstrap.
        for mode in ("direct", "mobile"):
            source = Source()
            self.assertTrue(self.collect(3, 5, source, mode=mode, now=6).complete)
            self.assertEqual([], source.cursors)
            self.assertEqual({}, self.reasons(mode=mode))
            checkpoint = self.snapshots()[(SENSOR, mode)]
            self.assertFalse(checkpoint.bootstrap_incomplete)
            self.assertEqual(time(5), checkpoint.report.evaluated_at)
            persistent = [event for event in self.events()
                          if event.scope.mode == mode and event.scope.metric == "TEMP"
                          and event.code == PERSISTENT]
            self.assertEqual(["CLEARED", "ACTIVATED"], [event.action for event in persistent])
            self.assertEqual([time(5), time(0)], [event.at for event in persistent])
            self.assertEqual([time(n) for n in (1, 2, 4)],
                             [item.measured_at for item in persistent[0].evidence])

        def saved_tables():
            with closing(sqlite3.connect(self.path)) as db:
                return {
                    "checkpoints": db.execute(
                        "SELECT * FROM measurement_quality_checkpoints ORDER BY sensor,mode").fetchall(),
                    "seen": db.execute(
                        "SELECT * FROM measurement_quality_seen ORDER BY fingerprint").fetchall(),
                    "transitions": db.execute(
                        "SELECT * FROM measurement_quality_transitions ORDER BY id").fetchall(),
                }

        saved = saved_tables()
        self.assertEqual(2, len(saved["checkpoints"]))
        self.assertEqual(12, len(saved["seen"]))
        # Each path has one activation/clear pair for both transient and
        # persistent temperature errors; the eight audit rows remain distinct.
        self.assertEqual(8, len(saved["transitions"]))
        for mode in ("direct", "mobile"):
            source = Source()
            self.collect(3, 5, source, mode=mode, now=7)
            self.assertEqual([], source.cursors)
        self.assertEqual(saved, saved_tables())

        endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = time(8)
            html = endpoint(sensor=SENSOR, need="ALL", _=None).body.decode()
        self.assertIn("확인된 활성 품질 사유 없음 · 정보 부족과 구분", html)
        for path in ("Direct", "Mobile"):
            label = f"<td>{path} · 온도 · 지속 측정 오류</td>"
            self.assertIn(label + "<td>활성</td>", html)
            self.assertIn(label + "<td>해제</td>", html)
        self.assertIn('class="state pending">판정 보류', html)
        self.assertNotIn('class="state inspection_candidate"', html)
        self.assertEqual(saved, saved_tables())
