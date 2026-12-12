"""Keep deferred receipt metadata independent of the application database's writer lock."""

import sqlite3
from contextlib import closing
from uuid import uuid4


def journal_path(database):
    database = database.resolve()
    return database.with_name(database.name + ".receipts") / "pending.sqlite3"


def save(database, session_id, token_hash, versions_hash, received_at, payload_hash):
    path = journal_path(database)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS deferred_receipts (
            receipt_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, token_hash TEXT NOT NULL,
            versions_hash TEXT NOT NULL, received_at TEXT NOT NULL, payload_hash TEXT NOT NULL,
            UNIQUE (session_id, token_hash, versions_hash)
        )""")
        db.execute("""INSERT INTO deferred_receipts
            (receipt_id, session_id, token_hash, versions_hash, received_at, payload_hash)
            VALUES (?,?,?,?,?,?) ON CONFLICT (session_id, token_hash, versions_hash) DO NOTHING""",
            (str(uuid4()), session_id, token_hash, versions_hash, received_at, payload_hash))


def pending(database):
    path = journal_path(database)
    if not path.is_file():
        return []
    # SQLite may need to roll back an interrupted write before it can read committed rows.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # A concurrent writer can have created the file without creating the table yet.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='deferred_receipts'").fetchone():
            return []
        return db.execute("SELECT * FROM deferred_receipts ORDER BY received_at, rowid").fetchall()


def discard(database, ids):
    path = journal_path(database)
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.executemany("DELETE FROM deferred_receipts WHERE receipt_id=?", ids)
