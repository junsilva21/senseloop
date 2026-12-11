import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from history_sync import sync_next_page


class HistorySyncTest(unittest.TestCase):
    def test_resumes_from_saved_cursor_after_timeout(self):
        calls = []
        window = "sensor 01|direct|2026-12-01T00:00Z|2026-12-02T00:00Z"

        def fetch_page(cursor):
            calls.append(cursor)
            if cursor is None:
                return {"rows": [{"temp": 20}], "next_cursor": "page-2"}
            self.assertEqual("page-2", cursor)
            if len(calls) == 2:
                raise TimeoutError("가짜 네트워크 오류")
            return {"rows": [{"temp": 21}], "next_cursor": None}

        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "history.sqlite3"

            self.assertEqual("page-2", sync_next_page(db_path, window, fetch_page))
            with self.assertRaises(TimeoutError):
                sync_next_page(db_path, window, fetch_page)

            self.assertIsNone(sync_next_page(db_path, window, fetch_page))
            self.assertIsNone(sync_next_page(db_path, window, fetch_page))
            self.assertEqual([None, "page-2", "page-2"], calls)

            with closing(sqlite3.connect(db_path)) as db:
                pages = db.execute("""
                    SELECT rows_json, next_cursor
                    FROM history_sync_pages
                    ORDER BY page_number
                """).fetchall()

            self.assertEqual(
                [([{"temp": 20}], "page-2"), ([{"temp": 21}], None)],
                [(json.loads(rows), cursor) for rows, cursor in pages],
            )

class HistoryClientTest(unittest.TestCase):
    def test_leaves_headroom_under_the_team_rate_limit(self):
        from io import BytesIO
        from unittest.mock import patch

        from history_client import HistoryClient

        elapsed = 0.0
        request_times = []

        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds

        def record_request(*args, **kwargs):
            request_times.append(elapsed)
            return BytesIO(b'{"rows": [], "next_cursor": null}')

        client = HistoryClient("https://research.example", "test-key")
        with (
            patch("history_client.monotonic", side_effect=lambda: elapsed),
            patch("history_client.sleep", side_effect=wait),
            patch("history_client.urlopen", side_effect=record_request),
        ):
            for sensor_number in range(1, 35):
                client.fetch_page(
                    sensor=f"sensor {sensor_number:02d}",
                    start="2026-12-01T00:00:00+09:00",
                    end="2026-12-01T00:05:00+09:00",
                    mode="direct",
                )

        self.assertEqual([index * 5 for index in range(34)], request_times)
        self.assertEqual(12, sum(at < 60 for at in request_times))

    def test_uses_saved_cursor_for_the_next_http_request(self):
        from functools import partial
        from io import BytesIO
        from unittest.mock import patch
        from urllib.parse import parse_qs, urlsplit

        from history_client import HistoryClient

        client = HistoryClient("https://research.example", "test-key")
        fetch_page = partial(
            lambda cursor, **query: client.fetch_page(cursor=cursor, **query),
            sensor="sensor 01",
            start="2026-12-01T00:00:00+09:00",
            end="2026-12-02T00:00:00+09:00",
            mode="direct",
        )

        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "history.sqlite3"
            with (
                patch("history_client.urlopen") as open_url,
                patch("history_client.sleep"),
            ):
                open_url.side_effect = [
                    BytesIO(b'{"rows": [{"temp": 20}], "next_cursor": "page-2"}'),
                    BytesIO(b'{"rows": [{"temp": 21}]}'),
                ]
                self.assertEqual("page-2", sync_next_page(db_path, "test-window", fetch_page))
                self.assertIsNone(sync_next_page(db_path, "test-window", fetch_page))

            first, second = [call.args[0] for call in open_url.call_args_list]
            first_query = parse_qs(urlsplit(first.full_url).query)
            second_query = parse_qs(urlsplit(second.full_url).query)

            self.assertEqual("/sensor/api/history", urlsplit(first.full_url).path)
            self.assertEqual(["sensor 01"], first_query["sensor"])
            self.assertEqual(["5000"], first_query["limit"])
            self.assertEqual({**first_query, "cursor": ["page-2"]}, second_query)
            self.assertNotIn("cursor", first_query)
            self.assertEqual(["page-2"], second_query["cursor"])
            self.assertEqual("test-key", second.get_header("X-api-key"))
