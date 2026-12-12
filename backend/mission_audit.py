"""Persist the server-issued list and each authenticated mission start decision."""

import hashlib
import hmac
import json
import os
from uuid import uuid4

from sensor_read_model import has_table


def actor_ref(user_id):
    key = os.environ.get("SENSELOOP_TOKEN_KEY", "")
    return hmac.new(key.encode(), user_id.encode(), hashlib.sha256).hexdigest()[:24]


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_recommendation_lists (
        list_id TEXT PRIMARY KEY, actor TEXT NOT NULL, issued_at TEXT NOT NULL,
        view TEXT NOT NULL, items_json TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS mission_lists_actor_time
        ON mission_recommendation_lists(actor, issued_at DESC)""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_start_history (
        decision_id INTEGER PRIMARY KEY, actor TEXT NOT NULL, request_id TEXT NOT NULL,
        sensor_id TEXT, decided_at TEXT NOT NULL, result TEXT NOT NULL, session_id TEXT,
        list_id TEXT, list_rank INTEGER, list_link TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS mission_start_sensor_time
        ON mission_start_history(sensor_id, decided_at DESC, decision_id DESC)""")


def issue_list(db, actor, stamp, view, items):
    list_id = str(uuid4())
    entries = [
        {"rank": rank, "sensorId": item.sensorId, "recommendationScore": item.recommendationScore,
         "participationMode": item.participationMode, "eligible": item.eligible,
         "unavailableReason": item.unavailableReason, "cooldownRemainingMs": item.cooldownRemainingMs}
        for rank, item in enumerate(items, start=1)
    ]
    db.execute("INSERT INTO mission_recommendation_lists VALUES (?,?,?,?,?)",
               (list_id, actor, stamp, view, json.dumps(entries)))
    return list_id


def selected_list(db, actor, sensor, stamp, list_id):
    # An explicit ID is checked against the account and the issued items. Old
    # clients can only be associated with the last matching server-issued list.
    entry = db.execute("""SELECT l.list_id, json_extract(item.value,'$.rank')
        FROM mission_recommendation_lists l, json_each(l.items_json) item
        WHERE l.actor=? AND l.issued_at<=? AND (? IS NULL OR l.list_id=?)
          AND json_extract(item.value,'$.sensorId')=?
        ORDER BY l.issued_at DESC,l.rowid DESC LIMIT 1""",
        (actor, stamp, list_id, list_id, sensor)).fetchone()
    if entry:
        return {"listId": entry[0], "rank": entry[1], "link": "EXPLICIT" if list_id else "LATEST_ISSUED"}
    return {"listId": None, "rank": None, "link": "UNMATCHED_LIST_ID" if list_id else "UNLINKED"}


def record_start(db, actor, request_id, sensor, stamp, result, selection, session_id=None):
    db.execute("""INSERT INTO mission_start_history
        (actor,request_id,sensor_id,decided_at,result,session_id,list_id,list_rank,list_link)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (actor, request_id, sensor, stamp, result, session_id,
         selection["listId"], selection["rank"], selection["link"]))


def read_list(db, list_id):
    if not has_table(db, "mission_recommendation_lists"):
        return None
    row = db.execute("""SELECT actor,issued_at,view,items_json
        FROM mission_recommendation_lists WHERE list_id=?""", (list_id,)).fetchone()
    if row is None:
        return None
    return {"listId": list_id, "userPseudonym": row[0], "issuedAt": row[1],
            "view": row[2], "items": json.loads(row[3])}


def start_history(db, sensor, limit):
    if not has_table(db, "mission_start_history"):
        return []
    rows = db.execute("""SELECT actor,request_id,decided_at,result,session_id,list_id,list_rank,list_link
        FROM mission_start_history WHERE sensor_id=?
        ORDER BY decided_at DESC,decision_id DESC LIMIT ?""", (sensor, limit))
    keys = ("userPseudonym", "requestId", "decidedAt", "result", "sessionId", "listId", "rank", "link")
    return [dict(zip(keys, row)) for row in rows]
