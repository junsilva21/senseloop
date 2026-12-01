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