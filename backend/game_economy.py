"""Durable collection and wallet state shared by the player APIs and mission rewards."""

import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta


MONSTER_CAPACITY = 20
PRODUCTION_RATE = {"NORMAL": 1, "EPIC": 3, "LEGEND": 7}
MINING_DAMAGE_UNITS_PER_MS = {1: 10, 2: 12, 3: 14}
UPGRADE_COST = {1: 300_000_000, 2: 1_200_000_000}
PRODUCTION_CAP = timedelta(hours=8)
MILLISECOND = timedelta(milliseconds=1)

# Match the existing Android artwork order and reward labels. Slot IDs do not
# encode any information about an undiscovered species.
CATALOG = {
    "ICE": ("서리콩", "빙화리", "설왕관"),
    "EARTH": ("돌콩이", "이끼돌", "숲의수호"),
    "FIRE": ("불씨콩", "용암팡", "화염왕"),
    "GHOST": ("안개콩", "밤유령", "별그림자"),
}


def prepare_economy(db):
    db.execute("""CREATE TABLE IF NOT EXISTS game_wallets (
        user_id TEXT PRIMARY KEY, last_settled_at TEXT NOT NULL,
        pickaxe_level INTEGER NOT NULL DEFAULT 1 CHECK (pickaxe_level BETWEEN 1 AND 3)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS game_wallet_transactions (
        transaction_id INTEGER PRIMARY KEY,
        user_id TEXT NOT NULL, kind TEXT NOT NULL, units INTEGER NOT NULL,
        occurred_at TEXT NOT NULL, source_id TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS game_wallet_transactions_user
        ON game_wallet_transactions(user_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS monster_releases (
        instance_id TEXT PRIMARY KEY, released_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS game_economy_requests (
        user_id TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT NULL,
        payload_hash TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL,
        PRIMARY KEY(user_id, operation, request_id)
    )""")


def wallet_state(db, user_id):
    row = db.execute("""SELECT COALESCE(w.pickaxe_level, 1),
            COALESCE(w.last_settled_at, a.created_at)
        FROM accounts a LEFT JOIN game_wallets w ON w.user_id=a.user_id
        WHERE a.user_id=?""", (user_id,)).fetchone()
    return row[0], row[1]


def balance_units(db, user_id):
    return db.execute("""SELECT
          COALESCE((SELECT SUM(amount_units) FROM mission_collection_grants WHERE user_id=?), 0)
        + COALESCE((SELECT SUM(amount_units) FROM mission_field_gap_grants WHERE user_id=?), 0)
        + COALESCE((SELECT SUM(units) FROM game_wallet_transactions WHERE user_id=?), 0)
        """, (user_id, user_id, user_id)).fetchone()[0]


def owned_monsters(db, user_id):
    return db.execute("""SELECT m.* FROM mission_monsters m
        LEFT JOIN monster_releases r ON r.instance_id=m.instance_id
        WHERE m.user_id=? AND r.instance_id IS NULL
        ORDER BY m.acquired_at, m.instance_id""", (user_id,)).fetchall()


def estimated_production(db, user_id, stamp, last_settled_at):
    current = datetime.fromisoformat(stamp)
    last_settled = datetime.fromisoformat(last_settled_at)
    window_start = max(last_settled, current - PRODUCTION_CAP)
    return sum(
        max(0, (current - max(window_start, datetime.fromisoformat(monster["acquired_at"]))) // MILLISECOND)
        * PRODUCTION_RATE[monster["grade"]]
        for monster in owned_monsters(db, user_id)
    )


def record_transaction(db, user_id, kind, units, stamp, source_id):
    db.execute("""INSERT INTO game_wallet_transactions
        (user_id, kind, units, occurred_at, source_id) VALUES (?, ?, ?, ?, ?)""",
        (user_id, kind, units, stamp, source_id))


def settle_production(db, user_id, stamp, source_id):
    _, last_settled = wallet_state(db, user_id)
    credited = estimated_production(db, user_id, stamp, last_settled)
    settled = max(datetime.fromisoformat(stamp), datetime.fromisoformat(last_settled))
    settled_at = settled.isoformat(timespec="microseconds")
    db.execute("""INSERT INTO game_wallets (user_id, last_settled_at) VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET last_settled_at=excluded.last_settled_at""",
        (user_id, settled_at))
    if credited:
        record_transaction(db, user_id, "PRODUCTION", credited, settled_at, source_id)
    return credited, settled_at


def display_name(grade, element):
    return CATALOG[element][tuple(PRODUCTION_RATE).index(grade)]


def inventory(db, user_id, reserved_count):
    rows = owned_monsters(db, user_id)
    counts = Counter(row["species_id"] for row in rows)
    return {
        "items": [{
            "instanceId": row["instance_id"], "speciesId": row["species_id"],
            "grade": row["grade"], "element": row["element"], "acquiredAt": row["acquired_at"],
            "displayName": display_name(row["grade"], row["element"]),
            "productionRateUnitsPerMs": PRODUCTION_RATE[row["grade"]],
            "ownedCountForSpecies": counts[row["species_id"]],
        } for row in rows],
        "ownedCount": len(rows), "reservedCount": reserved_count, "capacity": MONSTER_CAPACITY,
    }


def collection(db, user_id):
    found = {row[0] for row in db.execute(
        "SELECT DISTINCT species_id FROM mission_monsters WHERE user_id=?", (user_id,),
    )}
    counts = Counter(row["species_id"] for row in owned_monsters(db, user_id))
    slots = []
    for element, names in CATALOG.items():
        for grade, name in zip(PRODUCTION_RATE, names, strict=True):
            species = f"{grade.lower()}-{element.lower()}"
            discovered = species in found
            hidden = element == "GHOST"
            slots.append({
                "slotId": f"slot-{len(slots) + 1:02d}",
                "speciesId": species if discovered else None,
                "visibility": "REVEALED" if discovered else ("HIDDEN" if hidden else "SILHOUETTE"),
                "discovered": discovered, "ownedCount": counts[species],
                "displayName": name if discovered else None,
                "productionRateUnitsPerMs": PRODUCTION_RATE[grade] if discovered else None,
                "grade": grade if discovered else None,
                "element": element if discovered else None,
            })
    return {"slots": slots}


def wallet(db, user_id, stamp):
    _, last_settled = wallet_state(db, user_id)
    return {
        "balanceUnits": balance_units(db, user_id),
        "estimatedPendingUnits": estimated_production(db, user_id, stamp, last_settled),
        "lastSettledAt": last_settled,
    }


def pickaxe(db, user_id):
    level, _ = wallet_state(db, user_id)
    return {"level": level, "miningDamageUnitsPerMs": MINING_DAMAGE_UNITS_PER_MS[level],
            "nextUpgradeCostUnits": UPGRADE_COST.get(level)}


def rejection(status, code, message):
    return status, {"error": {"code": code, "message": message, "details": None}}


def release_monster(db, user_id, request_id, stamp, payload):
    instance_id = payload["instanceId"]
    item = db.execute("""SELECT r.released_at FROM mission_monsters m
        LEFT JOIN monster_releases r ON r.instance_id=m.instance_id
        WHERE m.instance_id=? AND m.user_id=?""", (instance_id, user_id)).fetchone()
    if item is None:
        return rejection(404, "MONSTER_NOT_FOUND", "보유 몬스터를 찾을 수 없습니다.")
    if item[0] is not None:
        return rejection(409, "MONSTER_ALREADY_RELEASED", "이미 방출한 몬스터입니다.")
    _, settled_at = settle_production(db, user_id, stamp, f"release:{request_id}")
    db.execute("INSERT INTO monster_releases VALUES (?, ?)", (instance_id, stamp))
    return 200, {
        "instanceId": instance_id, "releasedAt": stamp,
        "ownedCount": len(owned_monsters(db, user_id)), "balanceUnits": balance_units(db, user_id),
        "lastSettledAt": settled_at,
    }


def claim_production(db, user_id, request_id, stamp, payload):
    credited, settled_at = settle_production(db, user_id, stamp, f"claim:{request_id}")
    return 200, {"creditedUnits": credited, "balanceUnits": balance_units(db, user_id),
                 "settledAt": settled_at}


def upgrade_pickaxe(db, user_id, request_id, stamp, payload):
    level, _ = wallet_state(db, user_id)
    _, settled_at = settle_production(db, user_id, stamp, f"upgrade:{request_id}")
    balance = balance_units(db, user_id)
    if level not in UPGRADE_COST:
        return rejection(409, "MAX_LEVEL", "이미 최고 단계입니다.")
    next_level = level + 1
    if payload["expectedLevel"] != next_level:
        return rejection(409, "LEVEL_CONFLICT", "현재 단계의 다음 단계만 강화할 수 있습니다.")
    cost = UPGRADE_COST[level]
    if balance < cost:
        return rejection(409, "INSUFFICIENT_BALANCE", "강화 재화가 부족합니다.")
    db.execute("UPDATE game_wallets SET pickaxe_level=? WHERE user_id=?", (next_level, user_id))
    record_transaction(db, user_id, "PICKAXE_UPGRADE", -cost, stamp, request_id)
    return 200, {
        "level": next_level, "miningDamageUnitsPerMs": MINING_DAMAGE_UNITS_PER_MS[next_level],
        "chargedUnits": cost, "balanceUnits": balance - cost, "lastSettledAt": settled_at,
    }


def mutate(db, user_id, operation, request_id, stamp, payload, action):
    key = (user_id, operation, str(request_id))
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
    previous = db.execute("""SELECT payload_hash,status,response FROM game_economy_requests
        WHERE user_id=? AND operation=? AND request_id=?""", key).fetchone()
    if previous:
        if previous[0] != fingerprint:
            return rejection(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
        return previous[1], json.loads(previous[2])
    status, response = action(db, user_id, key[2], stamp, payload)
    db.execute("INSERT INTO game_economy_requests VALUES (?, ?, ?, ?, ?, ?)",
               (*key, fingerprint, status, json.dumps(response, ensure_ascii=False)))
    return status, response
