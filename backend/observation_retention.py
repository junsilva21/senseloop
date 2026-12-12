"""Identify compacted observation payloads and compare their original replay keys."""

from hashlib import sha256


def prepare_observation_retention(db):
    db.execute("""CREATE TABLE IF NOT EXISTS observation_raw_retention (
        session_id TEXT NOT NULL, event_id TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL, compacted_at TEXT NOT NULL,
        PRIMARY KEY (session_id,event_id)
    )""")


def retention_table_exists(db):
    return db.execute("""SELECT 1 FROM sqlite_master
                         WHERE type='table' AND name='observation_raw_retention'""").fetchone() is not None


def payload_fingerprint(payload):
    return sha256(payload.encode("utf-8")).hexdigest()


def matches_observation_payload(stored, incoming, original_fingerprint):
    if original_fingerprint is None:
        return stored == incoming
    return payload_fingerprint(incoming) == original_fingerprint
