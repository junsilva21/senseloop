"""Exercise admin filters against real persisted analysis, not separate game scores."""
import json
import re
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from admin_sensor_view import SensorListRow, create_admin_router, sort_rows
from direct_history_pipeline import collect_direct_window
from field_ble_quality_store import refresh_field_ble_checkpoints
from test_ble_measurement_time import binding, event
from sensor_read_model import DirectSnapshot
from test_sensor_read_model import HistorySource

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def sensor(number):
    return f"sensor {number:02d}"


class AdminSensorFiltersTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sensors.sqlite3"
        self.endpoint = create_admin_router(lambda: self.path).routes[0].endpoint
        # Stale and delayed Direct evidence, including a newer failed sync.
        self.collect(1, [90])
        self.collect(2, [11], end=NOW - timedelta(minutes=5))
        self.collect(2, TimeoutError())
        self.collect(3, [6], end=NOW - timedelta(minutes=5))
        self.collect(3, [])
        self.collect(4, [])
        # 05 has never been checked. 06 has actual persistent measurement errors.
        self.collect(6, [3, 2, 1], temp=-5000)
        # Exercise the real field read model. Only finalized completion clears gap.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE attempts(session_id PRIMARY KEY, sensor_id,
                         user_id, status, snapshot, started_at, reason)""")
            for number, elapsed, status in (
                (7, timedelta(hours=48), "COMPLETED"),
                (8, timedelta(hours=48) - timedelta(milliseconds=1), "COMPLETED"),
                (9, timedelta(0), "COMPLETED"),
                (10, timedelta(hours=72), "COMPLETED"),
                (11, timedelta(hours=1), "COMPLETION_PENDING"),
                (12, timedelta(hours=48), "COMPLETED"),
            ):
                stamp = (NOW - elapsed).isoformat(timespec="microseconds")
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                           (f"s{number}", sensor(number), "user", status,
                            json.dumps({"completion": {"completedAt": stamp}}), stamp, None))
        self.before = self.path.read_bytes()

    def collect(self, number, ages, *, end=NOW, temp=21):
        rows = ages if isinstance(ages, Exception) else [
            {"sensor": sensor(number), "mode": "direct",
             "timestamp": (NOW - timedelta(minutes=age)).timestamp(),
             "temp": temp, "co2": 500} for age in ages
        ]
        collect_direct_window(self.path, HistorySource(rows), sensor=sensor(number),
                              start=end - timedelta(hours=2), end=end, clock=lambda: end)

    def page(self, **kwargs):
        with patch("admin_sensor_view.datetime", wraps=datetime) as clock, \
                patch.dict("os.environ", {"SENSELOOP_DIRECT_MAX_LAG_SECONDS": "600"}):
            clock.now.return_value = NOW
            response = self.endpoint(_=None, **kwargs)
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["cache-control"])
        self.assertEqual(self.before, self.path.read_bytes())
        return response.body.decode()

    @staticmethod
    def rows(page):
        # Limit to actual list rows rather than dropdown labels or detail tables.
        table = page.split('aria-label="센서 상태 목록"', 1)[1]
        return dict((name, row) for row, name in re.findall(
            r'(<tr><th scope="row"><a href="[^"]+">(sensor \d+)</a>.*?</tr>)', table
        ))

    def ids(self, **kwargs):
        return list(self.rows(self.page(**kwargs)))

    def test_default_and_combined_filters(self):
        self.assertEqual([sensor(n) for n in range(1, 35)], self.ids())
        self.assertEqual([sensor(1)], self.ids(state="CAUTION", need="HIGH",
                                              reason="DIRECT_STALE"))
        self.assertEqual([sensor(2)], self.ids(state="CAUTION", need="MEDIUM",
                                              reason="DIRECT_DELAYED", direct_sync="UNAVAILABLE"))
        self.assertEqual([], self.ids(state="PENDING", need="HIGH"))
        page = self.page(state="PENDING", need="HIGH")
        self.assertIn("센서 0대 / 전체 34대", page)
        self.assertIn("조건에 맞는 센서가 없습니다.", page)

    def test_quality_reason_matches_real_persisted_code(self):
        self.assertEqual([sensor(6)], self.ids(reason="PERSISTENT_MEASUREMENT_ERROR",
                                              state="INSPECTION_CANDIDATE", need="HIGH"))
        row = self.rows(self.page())[sensor(6)]
        self.assertIn("Direct · 온도 · 지속 측정 오류", row)

    def test_collecting_empty_and_failed_are_distinct(self):
        self.assertEqual([sensor(1), sensor(6)], self.ids(direct_sync="VALID"))
        self.assertEqual([sensor(3), sensor(4)], self.ids(direct_sync="EMPTY"))
        self.assertEqual([sensor(2)], self.ids(direct_sync="UNAVAILABLE"))
        self.assertIn(sensor(5), self.ids(direct_sync="NOT_CHECKED"))
        self.assertNotIn(sensor(4), self.ids(direct_sync="NOT_CHECKED"))
        rows = self.rows(self.page())
        self.assertIn("Direct 지연", rows[sensor(2)])
        self.assertIn("연구실 연결 실패", rows[sensor(2)])
        self.assertIn("조회 완료 · 해당 구간 유효 이력 없음", rows[sensor(3)])
        self.assertIn("20:54:00", rows[sensor(3)])  # Previous valid measurement retained.
        self.assertIn("미산출", rows[sensor(4)])

    def test_gap_boundary_and_no_history_do_not_change_analysis(self):
        self.assertEqual([sensor(7), sensor(10), sensor(12)], self.ids(gap="AT_LEAST_48H"))
        self.assertEqual([sensor(8), sensor(9)], self.ids(gap="UNDER_48H"))
        self.assertIn(sensor(11), self.ids(gap="NO_HISTORY"))
        rows = self.rows(self.page(gap="AT_LEAST_48H"))
        for row in rows.values():
            self.assertIn('class="state pending"', row)
            self.assertIn("<td>미산출</td>", row)
        self.assertIn("48시간 0분 0초 경과", rows[sensor(7)])
        self.assertIn("0시간 0분 0초 경과", self.rows(self.page())[sensor(9)])
        self.assertIn("현장 공백: 완료 이력 없음", self.rows(self.page())[sensor(11)])

    def test_sorts_unknown_last_and_numeric_ties(self):
        self.assertEqual([sensor(n) for n in (1, 6, 2, 3)], self.ids(sort="need")[:4])
        self.assertEqual([sensor(n) for n in (1, 2, 3, 6)], self.ids(sort="direct_oldest")[:4])
        self.assertEqual([sensor(n) for n in (6, 3, 2, 1)], self.ids(sort="direct_newest")[:4])
        self.assertEqual([sensor(n) for n in (10, 7, 12, 8, 9)], self.ids(sort="gap_longest")[:5])

    def test_ble_reason_filter_and_checkpoint_failure_are_independent_of_direct(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE observations(session_id, event_id, payload,
                         qualification, reason, PRIMARY KEY(session_id,event_id))""")
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       ("ble", sensor(1), "user", "ACTIVE",
                        json.dumps({"sensorBinding": binding()}), NOW.isoformat(), None))
            payload = event("stale", NOW, NOW - timedelta(hours=1))
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                       ("ble", "stale", json.dumps(payload), "ACTIVE_QUALIFIED", None))
        refresh_field_ble_checkpoints(self.path, as_of=NOW)
        self.before = self.path.read_bytes()
        self.assertEqual([sensor(1)], self.ids(reason="BLE_DATA_STALE", gap="NO_HISTORY"))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE field_ble_meta SET version='future-unsupported'")
        self.before = self.path.read_bytes()
        self.assertEqual([], self.ids(reason="BLE_DATA_STALE"))
        page = self.page(reason="DIRECT_STALE")
        self.assertEqual([sensor(1)], list(self.rows(page)))
        self.assertIn("현장 BLE 판정 보류", self.rows(page)[sensor(1)])

    def test_low_is_not_unknown_in_order(self):
        # NORMAL currently requires all input contracts, including known-problem
        # settings. Test ordering directly without pretending those inputs exist.
        rows = [
            SensorListRow(sensor(n), state, need, frozenset(), DirectSnapshot(sensor(n)), None, "")
            for n, state, need in ((3, "PENDING", None), (12, "NORMAL", "LOW"),
                                   (10, "NORMAL", "LOW"), (4, "CAUTION", "HIGH"))
        ]
        self.assertEqual([sensor(n) for n in (4, 10, 12, 3)],
                         [row.sensor for row in sort_rows(rows, "need")])

    def test_selection_links_keep_filters_and_detail_can_be_closed(self):
        query = dict(state="CAUTION", need="MEDIUM", reason="DIRECT_DELAYED",
                     direct_sync="UNAVAILABLE", gap="NO_HISTORY", sort="need")
        page = self.page(**query)
        self.assertEqual([sensor(2)], list(self.rows(page)))
        link = re.search(r'<a href="([^"]+)">sensor 02</a>', page)[1]
        params = parse_qs(urlsplit(unescape(link)).query)
        self.assertEqual({key: [value] for key, value in query.items()} | {"sensor": [sensor(2)]}, params)
        detail = self.page(sensor=sensor(1), **query)
        self.assertIn("sensor 01 판정 근거", detail)
        self.assertEqual([sensor(2)], list(self.rows(detail)))
        self.assertIn('name="sensor" value="sensor 01"', detail)
        self.assertIn('<option value="UNAVAILABLE" selected>', detail)
        close = re.search(r'<a href="([^"]+)">상세 닫기</a>', detail)[1]
        self.assertEqual({key: [value] for key, value in query.items()},
                         parse_qs(urlsplit(unescape(close)).query))


if __name__ == "__main__":
    unittest.main()
