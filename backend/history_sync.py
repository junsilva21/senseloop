import json
import sqlite3
from contextlib import closing
from typing import Callable

from history_database import HistoryDatabase, connect_history_database


def sync_next_page(
    db_path: HistoryDatabase,
    window_key: str,
    fetch_page: Callable[[str | None], dict],
    *,
    store_assessments: Callable[[sqlite3.Connection, int, list[dict]], None] | None = None,
) -> str | None:
    """한 페이지를 저장하고 다음 커서를 반환한다. None이면 수집 완료다."""
    with closing(connect_history_database(db_path)) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS history_sync_pages (
                window_key TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                rows_json TEXT NOT NULL,
                next_cursor TEXT,
                PRIMARY KEY (window_key, page_number)
            )
        """)

        last_page = db.execute(
            """
            SELECT page_number, next_cursor
            FROM history_sync_pages
            WHERE window_key = ?
            ORDER BY page_number DESC
            LIMIT 1
            """,
            (window_key,),
        ).fetchone()

        page_number, cursor = (0, None) if last_page is None else last_page
        if last_page is not None and cursor is None:
            return None

        # 요청 또는 응답 검증이 실패하면 저장된 커서는 그대로 남는다.
        page = fetch_page(cursor)
        if not isinstance(page, dict):
            raise ValueError("history 응답은 객체여야 합니다.")

        rows = page.get("rows")
        if not isinstance(rows, list) or len(rows) > 5000 or any(not isinstance(row, dict) for row in rows):
            raise ValueError("history 응답의 rows는 객체 배열이어야 합니다.")

        # The last page can omit the cursor or explicitly return null.
        next_cursor = page.get("next_cursor")
        if next_cursor is not None:
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                raise ValueError("next_cursor는 비어 있지 않은 문자열 또는 null이어야 합니다.")

            seen = db.execute(
                """
                SELECT 1 FROM history_sync_pages
                WHERE window_key = ? AND next_cursor = ?
                LIMIT 1
                """,
                (window_key, next_cursor),
            ).fetchone()
            if seen is not None:
                raise ValueError("이미 받은 커서가 반복되었습니다.")

        payload = json.dumps(rows, ensure_ascii=False, allow_nan=False)
        with db:
            db.execute(
                """
                INSERT INTO history_sync_pages
                    (window_key, page_number, rows_json, next_cursor)
                VALUES (?, ?, ?, ?)
                """,
                (window_key, page_number + 1, payload, next_cursor),
            )

            if store_assessments is not None:
                store_assessments(db, page_number + 1, rows)

        return next_cursor
