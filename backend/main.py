import hashlib
import hmac
import json
import logging
import math
import secrets
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Condition
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

import completion_receipt_journal
import game_economy as economy
import game_temperature as temperature_basis
import mission_audit
import sensor_coordinates
import session_reporting as reporting
from admin_sensor_view import create_admin_router
from analysis_requests import enqueue_analysis_recheck
from admin_auth import AdminError
from admin_api import create_admin_api
from admin_read_model import HOUR_MS, analysis_views
from known_sensor_issues import read_registered_zero_rules
from map_read_model import coordinate_info
from observation_retention import matches_observation_payload, prepare_observation_retention
from research_map import read_map_snapshot
from sensor_operations import (
    effective_state, operation_version, prepare_operations, read_operation, reconcile_campaigns,
    record_recheck_completion,
)
from sensor_analysis.ble_quality import assess_ble_quality
from sensor_analysis.history import SENSORS, canonical_sensor
from sensor_read_model import ANALYSIS_RULE_VERSION

app = FastAPI(title="SenseLoop Day 1")
bearer = HTTPBearer(auto_error=False)
View = Literal["recommended", "manual", "all"]
logger = logging.getLogger(__name__)


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registrationRequestId: UUID


class Account(BaseModel):
    userId: str
    accessToken: str
    createdAt: str


class GameState(BaseModel):
    userId: str
    balanceUnits: int = 0
    pickaxeLevel: int = 1
    ownedCount: int = 0
    reservedCount: int = 0
    activeSessionId: str | None = None
    lastSettledAt: str
    serverNow: str


class MissionItem(BaseModel):
    sensorId: str
    locationName: str
    latitude: float | None
    longitude: float | None
    recommendationScore: int | None
    eligible: bool
    unavailableReason: str | None
    cooldownRemainingMs: int = 0
    participationMode: Literal["RECOMMENDED", "MANUAL_ONLY", "UNAVAILABLE"]
    coordinateSource: str = Field(default="DEMO", exclude=True)
    coordinateStatus: str | None = Field(default=None, exclude=True)


class MissionList(BaseModel):
    items: list[MissionItem]
    view: View
    listId: UUID


def error(http_status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"code": code, "message": message, "details": details}},
    )


@app.exception_handler(AdminError)
async def admin_error(request: Request, exc: AdminError):
    return exc.response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return error(422, "VALIDATION_ERROR", "요청 형식이 올바르지 않습니다.")


def truncate_to_milliseconds(stamp: datetime) -> datetime:
    return stamp.replace(microsecond=stamp.microsecond // 1000 * 1000)


def now() -> str:
    # Keep the existing fixed-width SQLite format for timestamp ordering.
    return truncate_to_milliseconds(datetime.now(timezone.utc)).isoformat(timespec="microseconds")


def database_path() -> Path:
    default_path = Path(__file__).with_name("senseloop_dev.sqlite3")
    return Path(os.environ.get("SENSELOOP_DB", str(default_path)))


app.include_router(create_admin_router(database_path))


def open_database():
    connection = sqlite3.connect(database_path())
    connection.row_factory = sqlite3.Row
    connection.execute(
        """CREATE TABLE IF NOT EXISTS accounts (
            user_id TEXT PRIMARY KEY,
            registration_hash TEXT UNIQUE NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    return connection


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def get_account(credentials: HTTPAuthorizationCredentials | None) -> sqlite3.Row | None:
    if credentials is None:
        return None
    with closing(open_database()) as db:
        return db.execute(
            "SELECT user_id, created_at FROM accounts WHERE token_hash = ?",
            (digest(credentials.credentials),),
        ).fetchone()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/v1/users", status_code=status.HTTP_201_CREATED, response_model=Account)
def register(registration: Registration):
    key = os.environ.get("SENSELOOP_TOKEN_KEY", "")
    if len(key) < 32:
        return error(503, "SERVER_NOT_CONFIGURED", "서버 인증 설정이 필요합니다.")
    request_id = str(registration.registrationRequestId)
    token = hmac.new(key.encode(), request_id.encode(), hashlib.sha256).hexdigest()
    registration_hash = digest(request_id)
    with closing(open_database()) as db, db:
        db.execute(
            """INSERT INTO accounts VALUES (?, ?, ?, ?)
               ON CONFLICT (registration_hash) DO NOTHING""",
            (str(uuid4()), registration_hash, digest(token), now()),
        )
        account = db.execute(
            "SELECT * FROM accounts WHERE registration_hash = ?",
            (registration_hash,),
        ).fetchone()
    if not hmac.compare_digest(account["token_hash"], digest(token)):
        return error(503, "SERVER_NOT_CONFIGURED", "기존 서버 인증 설정을 확인하세요.")
    return Account(userId=account["user_id"], accessToken=token, createdAt=account["created_at"])


@app.get("/api/v1/me/game", response_model=GameState)
def game(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        current = now()
        advance_attempts(db, current)
        active = occupied_attempt(db, account["user_id"])
        owned = owned_monster_count(db, account["user_id"])
        _, settled_at = economy.settle_production(db, account["user_id"], current, "game")
        balance = economy.balance_units(db, account["user_id"])
        level, _ = economy.wallet_state(db, account["user_id"])
    return GameState(
        balanceUnits=balance, ownedCount=owned, pickaxeLevel=level,
        userId=account["user_id"], lastSettledAt=settled_at, serverNow=current,
        activeSessionId=active["session_id"] if active else None,
        reservedCount=int(active is not None),
    )


class EconomyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID


class PickaxeUpgrade(EconomyRequest):
    expectedLevel: int = Field(strict=True)


def economy_request(credentials, action):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        stamp = now()
        return action(db, account["user_id"], stamp)


def economy_mutation(credentials, operation, request_id, payload, action):
    def execute(db, user_id, stamp):
        code, body = economy.mutate(db, user_id, operation, request_id, stamp, payload, action)
        return JSONResponse(status_code=code, content=body)

    return economy_request(credentials, execute)


@app.get("/api/v1/me/monsters")
def monsters(credentials=Depends(bearer)):
    def read(db, user_id, stamp):
        advance_attempts(db, stamp)
        return economy.inventory(db, user_id, int(occupied_attempt(db, user_id) is not None))

    return economy_request(credentials, read)


@app.get("/api/v1/me/collection")
def collection(credentials=Depends(bearer)):
    return economy_request(credentials, lambda db, user_id, _: economy.collection(db, user_id))


@app.post("/api/v1/me/monsters/{instanceId}/release")
def release_monster(instanceId: str, body: EconomyRequest, credentials=Depends(bearer)):
    return economy_mutation(credentials, "release", body.requestId,
                            {"instanceId": instanceId}, economy.release_monster)


@app.get("/api/v1/me/wallet")
def wallet(credentials=Depends(bearer)):
    return economy_request(credentials, economy.wallet)


@app.post("/api/v1/me/wallet/settlements")
def settle_wallet(body: EconomyRequest, credentials=Depends(bearer)):
    return economy_mutation(credentials, "settlement", body.requestId, {}, economy.claim_production)


@app.get("/api/v1/me/pickaxe")
def pickaxe(credentials=Depends(bearer)):
    return economy_request(credentials, lambda db, user_id, _: economy.pickaxe(db, user_id))


@app.post("/api/v1/me/pickaxe/upgrades")
def upgrade_pickaxe(body: PickaxeUpgrade, credentials=Depends(bearer)):
    return economy_mutation(credentials, "upgrade", body.requestId,
                            {"expectedLevel": body.expectedLevel}, economy.upgrade_pickaxe)


def demo_missions() -> list[MissionItem]:
    # Coordinates and eligibility below are synthetic local test fixtures.
    try:
        demo_lat = float(os.environ.get("SENSELOOP_SENSOR07_LAT", "36.628895"))
        demo_lon = float(os.environ.get("SENSELOOP_SENSOR07_LON", "127.457839"))
    except ValueError:
        demo_lat = demo_lon = math.nan
    demo_available = -90 <= demo_lat <= 90 and -180 <= demo_lon <= 180

    return [
        MissionItem(
            sensorId="sensor 07", locationName="도서관 뒷편(진로창업본부 입구)",
            latitude=demo_lat if demo_available else None,
            longitude=demo_lon if demo_available else None,
            recommendationScore=None, eligible=demo_available,
            unavailableReason=None if demo_available else "MISSION_UNAVAILABLE",
            participationMode="MANUAL_ONLY" if demo_available else "UNAVAILABLE",
        ),
        MissionItem(sensorId="sensor 10", locationName="샘플 C", latitude=36.63,
                    longitude=127.45, recommendationScore=140, eligible=True,
                    unavailableReason=None, participationMode="RECOMMENDED"),
        MissionItem(sensorId="sensor 02", locationName="샘플 A", latitude=36.62,
                    longitude=127.45, recommendationScore=140, eligible=True,
                    unavailableReason=None, participationMode="RECOMMENDED"),
        MissionItem(sensorId="sensor 03", locationName="샘플 B", latitude=36.62,
                    longitude=127.46, recommendationScore=None, eligible=True,
                    unavailableReason=None, participationMode="MANUAL_ONLY"),
        MissionItem(sensorId="sensor 04", locationName="좌표 미확보 샘플", latitude=None,
                    longitude=None, recommendationScore=None, eligible=False,
                    unavailableReason="MISSION_UNAVAILABLE", participationMode="UNAVAILABLE"),
    ]


class SensorRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensorId: str
    locationName: str = Field(min_length=1)
    latitude: float | None = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(ge=-180, le=180, allow_inf_nan=False)
    useMapCoordinates: bool = Field(default=False, strict=True)
    accessAllowed: bool = Field(default=True, strict=True)


def mission_items(db, map_snapshot=None):
    configured = os.environ.get("SENSELOOP_SENSOR_REGISTRY")
    if not configured:
        return demo_missions()
    try:
        entries = TypeAdapter(list[SensorRegistration]).validate_json(Path(configured).read_bytes())
        sensors = {item.sensorId: item for item in entries}
        if not entries or len(sensors) != len(entries) or any(sensor != canonical_sensor(sensor) for sensor in sensors):
            raise ValueError
    except (OSError, ValidationError, ValueError):
        raise AdminError(503, "SERVER_NOT_CONFIGURED", "센서 위치 설정을 확인하세요.") from None
    if map_snapshot is None and any(item.useMapCoordinates for item in entries):
        map_snapshot = read_map_snapshot(db)
    items = []
    for sensor in SENSORS:
        entry = sensors.get(sensor)
        lat, lon = (entry.latitude, entry.longitude) if entry else (None, None)
        source = "REGISTRY"
        status = "AVAILABLE" if lat is not None and lon is not None else "MISSING"
        if entry and entry.useMapCoordinates and lat is None and lon is None:
            info = coordinate_info(map_snapshot, sensor)
            lat, lon = info["latitude"], info["longitude"]
            source, status = "RESEARCH_MAP", info["coordinateStatus"]
        eligible = bool(entry and entry.accessAllowed and lat is not None and lon is not None)
        items.append(MissionItem(
            sensorId=sensor, locationName=entry.locationName if entry else sensor,
            latitude=lat, longitude=lon,
            coordinateSource=source, coordinateStatus=status,
            recommendationScore=None, eligible=eligible,
            unavailableReason=None if eligible else "MISSION_UNAVAILABLE",
            participationMode="RECOMMENDED" if eligible else "UNAVAILABLE",
        ))
    return items


def record_mission_coordinates(db, item, stamp):
    available = item.latitude is not None and item.longitude is not None
    status = item.coordinateStatus or ("AVAILABLE" if available else "MISSING")
    return sensor_coordinates.record_coordinates(
        db, item.sensorId, "MISSION", item.coordinateSource, status,
        item.latitude if available else None, item.longitude if available else None, stamp,
    )


@app.get("/api/v1/missions", response_model=MissionList)
def missions(
    view: View = "recommended",
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        current = now()
        advance_attempts(db, current)
        occupied = occupied_attempt(db, account["user_id"]) is not None
        seeds = mission_items(db)
        views = analysis_views(db, datetime.fromisoformat(current), [item.sensorId for item in seeds])
        items = [apply_availability(db, apply_operation(db, item, views[item.sensorId]),
                                    account["user_id"], current, occupied) for item in seeds]
        recommended = sorted(
            (item for item in items if item.participationMode == "RECOMMENDED"),
            key=lambda item: (-(item.recommendationScore or 0), int(item.sensorId.split()[-1])),
        )
        manual = [item for item in items if item.participationMode == "MANUAL_ONLY"]
        unavailable = [item for item in items if item.participationMode == "UNAVAILABLE"]
        displayed = {"recommended": recommended, "manual": manual,
                     "all": recommended + manual + unavailable}[view]
        sensor_coordinates.prepare(db)
        for item in seeds:
            record_mission_coordinates(db, item, current)
        mission_audit.prepare(db)
        list_id = mission_audit.issue_list(db, mission_audit.actor_ref(account["user_id"]), current, view, displayed)
        return MissionList(items=displayed, view=view, listId=list_id)


class AttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensorId: str
    requestId: UUID
    coreRuleVersion: str
    listId: UUID | None = None


class GpsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracyMeters: float = Field(ge=0, allow_inf_nan=False)
    measuredAt: AwareDatetime
    fixAgeMs: int = Field(ge=0)


CORE_VERSION = "ghost-core-v2"
MIN_BLE_ANIMATION_INTERVAL_MS = 5_000
MINING_DAMAGE_UNITS_PER_MS = economy.MINING_DAMAGE_UNITS_PER_MS
GPS_MS = 180_000
EARTH_RADIUS_M = 6_371_000
ACTIVE_MS = 300_000
GRACE_MS = 600_000
FIX_AGE_MS = 30_000
# OUT_OF_RANGE only. Phone GPS time led the server-anchored event by 259 ms in field testing.
EXIT_SAMPLE_MAX_LEAD = timedelta(milliseconds=500)


COLLECTION_SUCCESS_UNITS = 5_000_000
FIELD_GAP_POLICY_VERSION = "field-gap-v1"
FIELD_GAP_POLICIES = {
    "field-gap-v1": (timedelta(hours=48), (0, 25_000_000, 50_000_000, 80_000_000)),
}
MONSTER_CAPACITY = economy.MONSTER_CAPACITY
# Per user and sensor, anchored to the final reward commit. BLE independence is separate.
COMPLETION_COOLDOWN_MS = 30 * 60 * 1000
GHOST_SCAN_REQUIRED_MS = reporting.GHOST_SCAN_REQUIRED_MS
OBSERVATION_RECONCILIATION_MS = 3_600_000


def prepare_attempts(db):
    db.execute("""CREATE TABLE IF NOT EXISTS attempt_request_outcomes (
        user_id TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT NULL,
        payload_hash TEXT NOT NULL, session_id TEXT, error_status INTEGER, error_response TEXT,
        PRIMARY KEY (user_id, operation, request_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS attempt_cancellations (
        user_id TEXT NOT NULL, request_id TEXT NOT NULL,
        session_id TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY (user_id, request_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS completion_receipt_journal_applied (
        receipt_id TEXT PRIMARY KEY
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_field_gap_grants (
        session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
        amount_units INTEGER NOT NULL CHECK (amount_units > 0)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS mission_field_gap_grants_user
        ON mission_field_gap_grants(user_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS observations (
        session_id TEXT NOT NULL, event_id TEXT NOT NULL, payload TEXT NOT NULL,
        qualification TEXT, reason TEXT,
        PRIMARY KEY (session_id, event_id)
    )""")
    prepare_observation_retention(db)
    db.execute("""CREATE TABLE IF NOT EXISTS observation_audit (
        session_id TEXT NOT NULL, event_id TEXT NOT NULL,
        received_at TEXT, stored_at TEXT, verified_at TEXT, ghost_conflict TEXT,
        PRIMARY KEY (session_id, event_id)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS audit_ghost_conflicts ON observation_audit(session_id)
                  WHERE ghost_conflict IN ('BEFORE_REWARD','AFTER_REWARD')""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_monsters (
        session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL, sensor_id TEXT NOT NULL,
        species_id TEXT NOT NULL, grade TEXT NOT NULL, element TEXT NOT NULL,
        acquired_at TEXT NOT NULL, cooldown_until TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS mission_monsters_user_sensor
        ON mission_monsters(user_id, sensor_id, cooldown_until)""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_collection_grants (
        session_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        amount_units INTEGER NOT NULL CHECK (amount_units > 0)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS mission_collection_grants_user
        ON mission_collection_grants(user_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS attempts (
        session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
        sensor_id TEXT NOT NULL, request_id TEXT NOT NULL, core_version TEXT NOT NULL,
        status TEXT NOT NULL, reason TEXT, started_at TEXT NOT NULL,
        gps_deadline TEXT NOT NULL, gps_at TEXT, active_deadline TEXT,
        submission_deadline TEXT, snapshot TEXT NOT NULL, gps_request TEXT,
        UNIQUE(user_id, request_id)
    )""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_reserved_attempt_per_user
        ON attempts(user_id) WHERE status IN
        ('GPS_PENDING','ACTIVE','SUBMISSION_GRACE','COMPLETION_PENDING','REWARD_PENDING')""")
    db.execute("""CREATE INDEX IF NOT EXISTS completed_attempts_by_sensor
        ON attempts(sensor_id) WHERE status='COMPLETED'""")
    reporting.prepare_reporting(db)
    prepare_operations(db)
    economy.prepare_economy(db)
    db.execute("BEGIN IMMEDIATE")
    discard_applied_completion_receipts(db)


def add_ms(stamp, ms):
    return (datetime.fromisoformat(stamp) + timedelta(milliseconds=ms)).isoformat(timespec="microseconds")


_attempt_arrivals_changed = Condition()
_gps_arrivals = {}
_completion_and_termination_arrivals = {}


@contextmanager
def attempt_arrival(arrivals, session_id, credentials, *, protects_deadline=True):
    """Order requests for the same owner and session through their first database decision."""
    key = object()
    owner = (session_id, digest(credentials.credentials))
    with _attempt_arrivals_changed:
        received = now()
        arrivals[key] = (*owner, received, protects_deadline)
    try:
        with _attempt_arrivals_changed:
            # Whichever request obtains SQLite's write lock first must still
            # honor the first arrival for this owner and session.
            _attempt_arrivals_changed.wait_for(lambda: next(
                queued for queued, arrival in arrivals.items() if arrival[:2] == owner
            ) is key)
        yield received
    finally:
        with _attempt_arrivals_changed:
            del arrivals[key]
            _attempt_arrivals_changed.notify_all()


def advance_attempts(db, stamp):
    with _attempt_arrivals_changed:
        gps_arrivals = json.dumps([arrival[:3] for arrival in _gps_arrivals.values()])
        protected = [(session, token, received) for session, token, received, protects_deadline
                     in _completion_and_termination_arrivals.values() if protects_deadline]
        submission_arrivals = json.dumps(protected)
    # A submission stays in the arrival queue until its fallback write finishes.
    # Capture arrivals first so a handoff during expiration cannot be missed.
    restore_deferred_completion_receipts(db)
    db.execute("""UPDATE attempts SET status='FAILED', reason='GPS_EXPIRED'
        WHERE status='GPS_PENDING' AND gps_deadline < ?
          AND NOT EXISTS (
              SELECT 1 FROM json_each(?) AS arrival JOIN accounts
                ON accounts.token_hash=json_extract(arrival.value, '$[1]')
              WHERE accounts.user_id=attempts.user_id
                AND attempts.session_id=json_extract(arrival.value, '$[0]')
                AND json_extract(arrival.value, '$[2]')<=attempts.gps_deadline
          )""", (stamp, gps_arrivals))
    db.execute("""UPDATE attempts SET status='SUBMISSION_GRACE'
        WHERE status='ACTIVE' AND active_deadline < ?""", (stamp,))
    db.execute("""UPDATE attempts SET status='EXPIRED', reason='SUBMISSION_EXPIRED'
        WHERE status='SUBMISSION_GRACE' AND submission_deadline < ?
          AND json_extract(snapshot, '$.completionReceipt.receivedAt') IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM json_each(?) AS arrival JOIN accounts
                ON accounts.token_hash=json_extract(arrival.value, '$[1]')
              WHERE accounts.user_id=attempts.user_id
                AND attempts.session_id=json_extract(arrival.value, '$[0]')
                AND json_extract(arrival.value, '$[2]')<=attempts.submission_deadline
          )""", (stamp, submission_arrivals))
    db.execute("""UPDATE attempts SET status='FAILED', reason='OBSERVATION_EVIDENCE_INCOMPLETE'
        WHERE status='COMPLETION_PENDING'
          AND json_extract(snapshot, '$.completion.reconciliationDeadlineAt') < ?""", (stamp,))


def occupied_attempt(db, user_id):
    return db.execute("""SELECT session_id FROM attempts WHERE user_id=?
        AND status IN ('GPS_PENDING','ACTIVE','SUBMISSION_GRACE','COMPLETION_PENDING','REWARD_PENDING')""",
        (user_id,)).fetchone()


def owned_monster_count(db, user_id):
    return len(economy.owned_monsters(db, user_id))


def apply_operation(db, item, view):
    state, safety, _, _, _ = read_operation(db, item.sensorId)
    state = effective_state(db, item.sensorId, state, view.high_reasons, view.field_recheck_codes)
    if safety or state == "UNAVAILABLE":
        return item.model_copy(update={
            "eligible": False, "unavailableReason": "MISSION_UNAVAILABLE",
            "participationMode": "UNAVAILABLE", "recommendationScore": None,
        })
    if item.eligible and state == "INSPECTION_PENDING":
        return item.model_copy(update={"participationMode": "MANUAL_ONLY", "recommendationScore": None})
    if item.eligible and (state == "RECHECK" or item.participationMode == "RECOMMENDED"):
        gap_score, need_score = recommendation_scores(view)
        return item.model_copy(update={"recommendationScore": gap_score + need_score,
                                       "participationMode": "RECOMMENDED"})
    return item


def recommendation_scores(view):
    gap = view.field.field_gap_ms
    if gap is None or gap >= 144 * HOUR_MS:
        gap_score = 100
    elif gap >= 96 * HOUR_MS:
        gap_score = 70
    elif gap >= 48 * HOUR_MS:
        gap_score = 40
    else:
        gap_score = 0
    return gap_score, {"MEDIUM": 70, "HIGH": 140}.get(view.need, 0)


def apply_availability(db, item, user_id, stamp, occupied):
    if not item.eligible:
        return item
    last = db.execute("""SELECT MAX(gps_deadline) FROM attempts
        WHERE user_id=? AND sensor_id=? AND reason='GPS_EXPIRED'""",
        (user_id, item.sensorId)).fetchone()[0]
    completed_until = db.execute(
        "SELECT MAX(cooldown_until) FROM mission_monsters WHERE user_id=? AND sensor_id=?",
        (user_id, item.sensorId),
    ).fetchone()[0]
    deadline = max(filter(None, (add_ms(last, 300_000) if last else None, completed_until)), default=None)
    remaining = 0
    if deadline:
        delta = datetime.fromisoformat(deadline) - datetime.fromisoformat(stamp)
        milliseconds, remainder = divmod(delta, timedelta(milliseconds=1))
        remaining = max(0, milliseconds + bool(remainder))

    reason = None
    if remaining:
        reason = "MISSION_COOLDOWN"
    elif occupied:
        reason = "SESSION_ALREADY_OCCUPIED"
    elif owned_monster_count(db, user_id) >= MONSTER_CAPACITY:
        reason = "MONSTER_CAPACITY_REACHED"
    return item.model_copy(update=dict(
        eligible=reason is None, unavailableReason=reason, cooldownRemainingMs=remaining,
    ))


def session_view(db, row, stamp):
    snapshot = json.loads(row["snapshot"])
    completion = snapshot.get("completion", {})
    receipt = snapshot.get("completionReceipt", {})
    settings = snapshot["settings"]
    if "miningDamageUnitsPerMs" in settings:
        settings.setdefault("minBleAnimationIntervalMs", MIN_BLE_ANIMATION_INTERVAL_MS)
    return {
        "sessionId": row["session_id"], "sensorId": row["sensor_id"],
        "status": row["status"], "reasonCode": row["reason"],
        "startedAt": row["started_at"], "gpsDeadlineAt": row["gps_deadline"],
        "gpsReceivedAt": row["gps_at"], "activeAt": row["gps_at"],
        "activeDeadlineAt": row["active_deadline"], "submissionDeadlineAt": row["submission_deadline"],
        "receivedAt": completion.get("receivedAt", receipt.get("receivedAt")), "storedAt": completion.get("storedAt"),
        "processingPhase": "RECEIVING" if receipt and row["status"] in ("ACTIVE", "SUBMISSION_GRACE") else None,
        "verifiedAt": completion.get("verifiedAt"), "completedAt": completion.get("completedAt"),
        "reconciliationDeadlineAt": completion.get("reconciliationDeadlineAt"),
        "reward": completion.get("reward") if row["status"] == "COMPLETED" else None,
        "researchUploads": reporting.read_uploads(db, row["session_id"]), "coreRuleVersion": row["core_version"],
        "serverNow": stamp, "sensorBinding": snapshot["sensorBinding"],
        "settings": settings,
    }


def find_attempt(db, user_id, session_id):
    return db.execute("SELECT * FROM attempts WHERE user_id=? AND session_id=?",
                      (user_id, session_id)).fetchone()


def decide_attempt_request(db, user_id, operation, request_id, payload, decide):
    """Remember the first decision in the same transaction as the session change."""
    key = (user_id, operation, str(request_id))
    fingerprint = digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    prior = db.execute("""SELECT * FROM attempt_request_outcomes
        WHERE user_id=? AND operation=? AND request_id=?""", key).fetchone()
    if prior:
        if prior["payload_hash"] != fingerprint:
            return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
        if prior["error_status"] is not None:
            return JSONResponse(status_code=prior["error_status"], content=json.loads(prior["error_response"]))
        # Match the existing resume protocol: the original session with its current state and server clock.
        row = find_attempt(db, user_id, prior["session_id"])
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        return session_view(db, row, now())

    result = decide()
    if isinstance(result, JSONResponse):
        # Prior releases recorded successful requests in the attempt row itself.
        if result.status_code >= 500 or json.loads(result.body)["error"]["code"] == "IDEMPOTENCY_CONFLICT":
            return result
        outcome = (None, result.status_code, result.body.decode("utf-8"))
    else:
        outcome = (result["sessionId"], None, None)
    db.execute("""INSERT INTO attempt_request_outcomes
        (user_id, operation, request_id, payload_hash, session_id, error_status, error_response)
        VALUES (?, ?, ?, ?, ?, ?, ?)""", (*key, fingerprint, *outcome))
    return result


@app.post("/api/v1/attempts", status_code=201)
def start_attempt(body: AttemptRequest, credentials=Depends(bearer)):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    user_id = account["user_id"]
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        stamp = now()
        advance_attempts(db, stamp)
        return decide_attempt_request(
            db, user_id, "START", body.requestId, body.model_dump(mode="json"),
            lambda: decide_start_request(db, user_id, body, stamp),
        )


def decide_start_request(db, user_id, body, stamp):
    mission_audit.prepare(db)
    request_id = str(body.requestId)
    actor = mission_audit.actor_ref(user_id)
    sensor_id = body.sensorId if body.sensorId in SENSORS else None
    list_id = str(body.listId) if body.listId else None
    selection = mission_audit.selected_list(db, actor, sensor_id, stamp, list_id)

    def deny(code, message="미션을 시작할 수 없습니다.", details=None):
        mission_audit.record_start(db, actor, request_id, sensor_id, stamp, code, selection)
        return error(409, code, message, details)

    prior = db.execute("SELECT * FROM attempts WHERE user_id=? AND request_id=?",
                       (user_id, request_id)).fetchone()
    if prior:
        prior_list = json.loads(prior["snapshot"]).get("requestedListId")
        if (prior["sensor_id"], prior["core_version"], prior_list) != (body.sensorId, body.coreRuleVersion, list_id):
            return deny("IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
        return session_view(db, prior, stamp)
    if body.coreRuleVersion != os.environ.get("SENSELOOP_CORE_RULE_VERSION", CORE_VERSION):
        return deny("CONFIG_VERSION_MISMATCH", "Core 규칙 버전을 확인하세요.")
    sensor = next((s for s in mission_items(db) if s.sensorId == body.sensorId), None)
    coordinate_version = None
    if sensor is not None:
        sensor_coordinates.prepare(db)
        coordinate_version = record_mission_coordinates(db, sensor, stamp)
    if not sensor or not sensor.eligible:
        return deny("MISSION_UNAVAILABLE")
    view = analysis_views(db, datetime.fromisoformat(stamp), [sensor.sensorId])[sensor.sensorId]
    state = read_operation(db, sensor.sensorId)[0]
    eligible_rechecks = view.high_reasons & view.field_recheck_codes if state not in ("INSPECTION_PENDING", "UNAVAILABLE") else set()
    campaigns = reconcile_campaigns(db, sensor.sensorId, eligible_rechecks, ANALYSIS_RULE_VERSION, stamp)
    sensor = apply_operation(db, sensor, view)
    occupied = occupied_attempt(db, user_id)
    sensor = apply_availability(db, sensor, user_id, stamp, occupied)
    if not sensor.eligible:
        details = (
            {"sessionId": occupied["session_id"]}
            if occupied is not None and sensor.unavailableReason == "SESSION_ALREADY_OCCUPIED"
            else None
        )
        return deny(sensor.unavailableReason, details=details)
    session_id = str(uuid4())
    score = sensor.recommendationScore or 0
    fixed_normal = sensor.participationMode == "MANUAL_ONLY"
    grade = "NORMAL"
    if not fixed_normal:
        draw = secrets.randbelow(1000)
        if draw >= 990 - score:
            grade = "LEGEND"
        elif draw >= 850 - 2 * score:
            grade = "EPIC"
    normal, epic, legend = (100, 0, 0) if fixed_normal else (
        (850 - 2 * score) / 10, (140 + score) / 10, (10 + score) / 10,
    )
    state, _, _, version, _ = read_operation(db, sensor.sensorId)
    effective = effective_state(db, sensor.sensorId, state, view.high_reasons, view.field_recheck_codes)
    version = operation_version(db, sensor.sensorId, state, effective, version, view.high_reasons)
    gap_score, need_score = (None, None) if fixed_normal else recommendation_scores(view)
    basis = temperature_basis.current_basis(db, stamp)
    opensrc_id = {"sensor 07": "opensrc1", "sensor 15": "opensrc2", "sensor 31": "opensrc3",
                  "sensor 32": "opensrc4", "sensor 33": "opensrc5"}.get(sensor.sensorId)
    equipped_level, _ = economy.wallet_state(db, user_id)
    snapshot = {
        "grade": grade, "recommendationScore": score,
        "gapPolicyVersion": FIELD_GAP_POLICY_VERSION,
        "requestedListId": list_id,
        "startAudit": {
            "selection": selection,
            "recommendationScore": sensor.recommendationScore, "gapScore": gap_score,
            "needLevel": view.need, "needBonusScore": need_score,
            "operationState": effective,
            "analysisRuleVersion": ANALYSIS_RULE_VERSION, "operationVersion": version,
            "settingsVersion": "cfg-1", "ruleVersion": "rule-1", "coreRuleVersion": body.coreRuleVersion,
            "gapPolicyVersion": FIELD_GAP_POLICY_VERSION, "pickaxeLevel": equipped_level,
            "initialHp": 75, "miningDamageUnitsPerMs": MINING_DAMAGE_UNITS_PER_MS[equipped_level],
            "temperatureBasisMode": "BASIS" if basis is not None else "EARTH_FALLBACK",
        },
        "drawResult": {
            "grade": grade, "probabilities": {
                "normalPercent": normal, "epicPercent": epic, "legendPercent": legend,
            }, "drawMode": "NORMAL_FIXED" if fixed_normal else "SCORED", "drawnAt": stamp,
            "drawRuleVersion": "rule-1",
        },
        "ghostScanRequiredMs": GHOST_SCAN_REQUIRED_MS,
        "recheckCampaigns": campaigns if not fixed_normal else {},
        "temperatureBasis": basis,
        "temperatureBasisVersion": basis["version"] if basis else None,
        "sensorBinding": {"labId": sensor.sensorId, "bleName": opensrc_id or sensor.sensorId,
                          "packetType": "OPENSRC" if opensrc_id else "GENERAL", "latitude": sensor.latitude,
                          "longitude": sensor.longitude, "coordinateVersion": coordinate_version},
        "settings": {"version": "cfg-1", "ruleVersion": "rule-1", "gpsDeadlineMs": GPS_MS,
                     "activeLimitMs": ACTIVE_MS, "submissionGraceMs": GRACE_MS,
                     "startRadiusMeters": 50, "startAccuracyMeters": 30,
                     "maxFixAgeMs": FIX_AGE_MS, "minScanMs": 30_000, "initialHp": 75,
                     "pickaxeLevel": equipped_level,
                     "miningDamageUnitsPerMs": MINING_DAMAGE_UNITS_PER_MS[equipped_level],
                     "minBleAnimationIntervalMs": MIN_BLE_ANIMATION_INTERVAL_MS},
    }
    db.execute("""INSERT INTO attempts (
        session_id,user_id,sensor_id,request_id,core_version,status,started_at,
        gps_deadline,snapshot) VALUES (?,?,?,?,?,'GPS_PENDING',?,?,?)""",
        (session_id, user_id, body.sensorId, request_id, body.coreRuleVersion,
         stamp, add_ms(stamp, GPS_MS), json.dumps(snapshot)))
    mission_audit.record_start(db, actor, request_id, sensor_id, stamp, "APPROVED", selection, session_id)
    return session_view(db, find_attempt(db, user_id, session_id), stamp)


@app.get("/api/v1/attempts/{sessionId}")
def get_attempt(sessionId: str, credentials=Depends(bearer)):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        stamp = now()
        advance_attempts(db, stamp)
        row = find_attempt(db, account["user_id"], sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        response = session_view(db, row, stamp)
    return recover_reward(account["user_id"], response)


def distance_m(body, binding):
    lat1 = math.radians(body.latitude)
    lat2 = math.radians(binding["latitude"])
    dlon = math.radians(binding["longitude"] - body.longitude)
    a = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, a)))


@app.post("/api/v1/attempts/{sessionId}/gps")
def authenticate_gps(sessionId: str, body: GpsRequest, credentials=Depends(bearer)):
    if credentials is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with attempt_arrival(_gps_arrivals, sessionId, credentials) as received:
        account = get_account(credentials)
        if account is None:
            return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
        return accept_gps(sessionId, account["user_id"], body, received)


def accept_gps(session_id, user_id, body, received):
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, received)
        return decide_attempt_request(
            db, user_id, "GPS", body.requestId, {"sessionId": session_id, **body.model_dump(mode="json")},
            lambda: decide_gps_request(db, session_id, user_id, body, received),
        )


def decide_gps_request(db, session_id, user_id, body, received):
    canonical = body.model_dump_json()
    legacy = db.execute("""SELECT * FROM attempts
        WHERE user_id=? AND json_extract(gps_request,'$.requestId')=?
        ORDER BY (session_id=?) DESC, started_at, session_id LIMIT 1""",
        (user_id, str(body.requestId), session_id)).fetchone()
    if legacy:
        if legacy["session_id"] == session_id and legacy["gps_request"] == canonical:
            return session_view(db, legacy, now())
        return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
    row = find_attempt(db, user_id, session_id)
    if row is None:
        return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
    if row["reason"] == "GPS_EXPIRED":
        return session_view(db, row, now())
    if row["status"] != "GPS_PENDING":
        return error(409, "SESSION_CLOSED", "GPS 인증 대기 상태가 아닙니다.")
    snapshot = json.loads(row["snapshot"])
    settings = snapshot["settings"]
    age_ms = (datetime.fromisoformat(received) - body.measuredAt).total_seconds() * 1000
    distance = distance_m(body, snapshot["sensorBinding"])
    if (body.fixAgeMs > settings["maxFixAgeMs"] or not 0 <= age_ms <= settings["maxFixAgeMs"]
            or body.accuracyMeters > settings["startAccuracyMeters"]
            or distance > settings["startRadiusMeters"]):
        return error(422, "GPS_FIX_INVALID", "위치 거리, 정확도 또는 측정 시각을 확인하세요.")
    snapshot["gpsCoordinateProof"] = {
        "coordinateVersion": snapshot["sensorBinding"].get("coordinateVersion"),
        "distanceMeters": distance, "method": "HAVERSINE", "earthRadiusMeters": EARTH_RADIUS_M,
    }
    active_deadline = add_ms(received, settings["activeLimitMs"])
    db.execute("""UPDATE attempts SET status='ACTIVE',gps_at=?,active_deadline=?,
        submission_deadline=?,gps_request=?,snapshot=? WHERE session_id=?""",
        (received, active_deadline, add_ms(active_deadline, settings["submissionGraceMs"]),
         canonical, json.dumps(snapshot), session_id))
    return session_view(db, find_attempt(db, user_id, session_id), now())


class ObservationFix(BaseModel):
    fixId: str
    sampledOffsetMs: int = Field(ge=0)
    # Core may only have monotonic sample time. Never invent an acquisition timestamp.
    sampledAt: AwareDatetime | None = None
    distanceMeters: float = Field(ge=0, allow_inf_nan=False)
    accuracyMeters: float = Field(ge=0, allow_inf_nan=False)
    fixAgeMs: int = Field(ge=0)


class ObservationDeviceEvent(BaseModel):
    offsetMs: int = Field(ge=0)
    observedAt: AwareDatetime
    foreground: bool
    missionScreenActive: bool
    bluetoothEnabled: bool
    permissionsGranted: bool
    locationServiceEnabled: bool
    scanRunning: bool


class Observation(BaseModel):
    model_config = ConfigDict(extra="allow")

    eventId: str = Field(min_length=1)
    sensorId: str
    ruleVersion: str
    observedAt: AwareDatetime
    measuredAt: AwareDatetime | None
    phase: Literal["ACTIVE", "GPS_PENDING"]
    phaseAnchorAt: AwareDatetime
    offsetMs: int = Field(ge=0)
    targetObserved: bool
    packetParsed: bool
    distanceMeters: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    accuracyMeters: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    fixAgeMs: int | None = Field(default=None, ge=0)
    advertisement: dict
    gpsFix: ObservationFix | None = None
    deviceEvent: ObservationDeviceEvent | None = None
class ObservationBatch(BaseModel):
    events: list[Observation] = Field(min_length=1)


def qualify_observation(event, row, snapshot, received):
    settings = snapshot["settings"]
    if event.sensorId != row["sensor_id"] or (
        event.targetObserved and
        event.advertisement.get("bleName") != snapshot["sensorBinding"]["bleName"]
    ):
        return None, "SENSOR_MISMATCH"
    if event.ruleVersion != settings["ruleVersion"]:
        return None, "RULE_VERSION_MISMATCH"

    active = event.phase == "ACTIVE"
    anchor = row["gps_at"] if active else row["started_at"]
    deadline = row["active_deadline"] if active else row["gps_at"] or row["gps_deadline"]
    termination = snapshot.get("termination")
    safety = snapshot.get("safetyCancellation")
    if deadline and termination:
        deadline = min(deadline, termination["occurredAt"])
    if deadline and safety:
        deadline = min(deadline, safety["appliedAt"])
    if deadline and snapshot.get("cancelledAt"):
        deadline = min(deadline, snapshot["cancelledAt"])
    sealed_ms = snapshot.get("completion", {}).get("submission", {}).get("conditionMetOffsetMs")
    if active and sealed_ms is not None and event.offsetMs > sealed_ms:
        return None, "OBSERVATION_TIME_INVALID"
    if not anchor or not deadline:
        return None, "OBSERVATION_TIME_INVALID"
    anchor_at = datetime.fromisoformat(anchor)
    if truncate_to_milliseconds(event.phaseAnchorAt) != truncate_to_milliseconds(anchor_at):
        return None, "OBSERVATION_TIME_INVALID"
    elapsed_ms = (event.observedAt - event.phaseAnchorAt).total_seconds() * 1000
    if (
        abs(elapsed_ms - event.offsetMs) > 1
        or event.observedAt > min(received, datetime.fromisoformat(deadline))
        or (event.measuredAt is not None and event.measuredAt > event.observedAt)
        or received - event.observedAt > timedelta(days=7)
    ):
        return None, "OBSERVATION_TIME_INVALID"
    if not event.targetObserved:
        return "UNQUALIFIED", None
    if not active:
        return "PRE_ACTIVE_GHOST_EXCLUSION", None

    fix = event.gpsFix
    device = event.deviceEvent
    if fix is None or device is None:
        return "SESSION_ONLY", None
    fix_age = fix.fixAgeMs + event.offsetMs - fix.sampledOffsetMs
    valid = (
        fix.sampledOffsetMs <= event.offsetMs
        and (fix.sampledAt is None or fix.sampledAt <= event.observedAt)
        and event.fixAgeMs == fix_age <= settings["maxFixAgeMs"]
        and event.distanceMeters == fix.distanceMeters <= settings["startRadiusMeters"]
        and event.accuracyMeters == fix.accuracyMeters <= settings["startAccuracyMeters"]
        and device.offsetMs == event.offsetMs
        and device.observedAt == event.observedAt
        and device.foreground and device.missionScreenActive and device.bluetoothEnabled
        and device.permissionsGranted and device.locationServiceEnabled and device.scanRunning
    )
    return ("ACTIVE_QUALIFIED" if valid else "SESSION_ONLY"), None


def target_by_seal(qualification, offset_ms, sealed_ms):
    # GPS_PENDING offsets have a different anchor and always precede ACTIVE.
    return qualification == "PRE_ACTIVE_GHOST_EXCLUSION" or (
        qualification in ("SESSION_ONLY", "ACTIVE_QUALIFIED") and offset_ms <= sealed_ms
    )


def retract_negative(db, row):
    # All contradictory observations revoke the same session evidence once.
    enqueue_analysis_recheck(db, sensor_id=row["sensor_id"], kind="NEGATIVE_RETRACTED",
                             event_key=row["session_id"], requested_at=datetime.fromisoformat(now()))


def block_ghost_reward(db, row, event_ids):
    session_id = row["session_id"]
    db.execute("""UPDATE attempts SET status='FAILED', reason='COMPLETION_EVIDENCE_INVALID'
                  WHERE session_id=? AND status='REWARD_PENDING'""", (session_id,))
    # Pre-migration observations have no recorded server timestamps.
    db.executemany("""INSERT INTO observation_audit (session_id,event_id,ghost_conflict)
                      VALUES (?,?,'BEFORE_REWARD')
                      ON CONFLICT(session_id,event_id) DO UPDATE SET ghost_conflict='BEFORE_REWARD'""",
                   ((session_id, event_id) for event_id in event_ids))
    retract_negative(db, row)


@app.post("/api/v1/attempts/{sessionId}/observations")
def submit_observations(sessionId: str, body: ObservationBatch, credentials=Depends(bearer)):
    received = datetime.fromisoformat(now())
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")

    results = []
    pending_reward = None
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, now())
        row = find_attempt(db, account["user_id"], sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")

        snapshot = json.loads(row["snapshot"])
        submission = snapshot.get("completion", {}).get("submission", {})
        pending_conflicts = []
        for event in body.events:
            key = (sessionId, event.eventId)
            payload = json.dumps(event.model_dump(mode="json"), sort_keys=True)
            prior = db.execute(
                """SELECT payload, qualification, reason, payload_sha256 FROM observations
                   LEFT JOIN observation_raw_retention USING(session_id,event_id)
                   WHERE session_id=? AND event_id=?""",
                key,
            ).fetchone()
            if prior is None:
                qualification, reason = qualify_observation(event, row, snapshot, received)
                verified = now()
                db.execute(
                    "INSERT INTO observations (session_id,event_id,payload,qualification,reason) VALUES (?,?,?,?,?)",
                    (*key, payload, qualification, reason),
                )
                stored = now()
                conflict = None
                if (reason is None and submission.get("outcomeClaim") == "NEGATIVE_COMPLETE"
                        and target_by_seal(qualification, event.offsetMs, submission["conditionMetOffsetMs"])):
                    if row["status"] == "REWARD_PENDING":
                        pending_conflicts.append(event.eventId)
                    elif row["status"] == "COMPLETED":
                        conflict = "AFTER_REWARD"
                db.execute("""INSERT INTO observation_audit
                    (session_id,event_id,received_at,stored_at,verified_at,ghost_conflict)
                    VALUES (?,?,?,?,?,?)""", (*key, received.isoformat(timespec="microseconds"),
                                               stored, verified, conflict))
                if conflict == "AFTER_REWARD":
                    retract_negative(db, row)
                result = "REJECTED" if reason else "STORED"
                if qualification == "ACTIVE_QUALIFIED" and reason is None:
                    # Event IDs are unique within the session and have no length limit.
                    identity = hashlib.sha256(json.dumps(key).encode()).hexdigest()
                    enqueue_analysis_recheck(db, sensor_id=row["sensor_id"], kind="OBSERVATION",
                                             event_key=identity, requested_at=received)
            elif not matches_observation_payload(prior["payload"], payload, prior["payload_sha256"]):
                result, qualification, reason = "CONFLICT", None, "IDEMPOTENCY_CONFLICT"
            else:
                qualification, reason = prior["qualification"], prior["reason"]
                result = "REJECTED" if reason else "REPLAYED"

            results.append({
                "eventId": event.eventId, "status": result,
                "reasonCode": reason, "qualification": qualification,
            })
        if pending_conflicts:
            block_ghost_reward(db, row, pending_conflicts)
        if row["status"] == "COMPLETION_PENDING":
            pending_reward = reconcile_pending_completion(db, row)
    if pending_reward is not None:
        recover_reward(account["user_id"], pending_reward)
    return {"results": results}


class ScanInterval(BaseModel):
    startOffsetMs: int = Field(ge=0)
    endOffsetMs: int = Field(gt=0)
    fixId: str


class SubmissionFix(BaseModel):
    fixId: str
    sampledOffsetMs: int = Field(ge=0)
    distanceMeters: float = Field(ge=0, allow_inf_nan=False)
    accuracyMeters: float = Field(ge=0, allow_inf_nan=False)
    fixAgeMs: int = Field(ge=0)


class ObservationManifest(BaseModel):
    complete: bool
    targetEventCount: int = Field(ge=0, strict=True)
    eventIds: list[str]
    sealedAtOffsetMs: int = Field(ge=0)


class BonusHit(BaseModel):
    eventId: str
    offsetMs: int = Field(ge=0)


class CompletionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settingsVersion: str
    ruleVersion: str
    coreRuleVersion: str
    outcomeClaim: Literal["OBSERVED_COMPLETE", "NEGATIVE_COMPLETE"]
    conditionMetOffsetMs: int = Field(ge=0)
    evidencePersistedOffsetMs: int = Field(ge=0)
    totalValidScanMs: int = Field(ge=0)
    qualifiedNegativeScanMs: int = Field(ge=0)
    miningActiveMs: int = Field(ge=0)
    finalHp: Literal[0]
    targetObserved: bool
    observedEventIds: list[str]
    gpsIntervals: list[ScanInterval] = Field(min_length=1)
    gpsFixes: list[SubmissionFix] = Field(min_length=1)
    deviceEvents: list[ObservationDeviceEvent] = Field(min_length=1)
    observationManifest: ObservationManifest
    bonusHits: list[BonusHit] = Field(default_factory=list)
    activeAnchorAt: AwareDatetime
    preActiveTargetObserved: bool
    activeQualifiedTargetObserved: bool
    researchUploads: list[dict] = Field(default_factory=list)


def valid_completion_scan(body, settings):
    fixes = {fix.fixId: fix for fix in body.gpsFixes}
    if len(fixes) != len(body.gpsFixes):
        return False
    end = 0
    total = 0
    for interval in body.gpsIntervals:
        fix = fixes.get(interval.fixId)
        if (
            fix is None
            or interval.startOffsetMs < end
            or not fix.sampledOffsetMs <= interval.startOffsetMs < interval.endOffsetMs
            or interval.endOffsetMs > body.conditionMetOffsetMs
            or fix.fixAgeMs + interval.endOffsetMs - fix.sampledOffsetMs > settings["maxFixAgeMs"]
            or fix.distanceMeters > settings["startRadiusMeters"]
            or fix.accuracyMeters > settings["startAccuracyMeters"]
        ):
            return False
        total += interval.endOffsetMs - interval.startOffsetMs
        end = interval.endOffsetMs

    offsets = [event.offsetMs for event in body.deviceEvents]
    return (
        total == body.totalValidScanMs
        and body.miningActiveMs <= total
        and total >= settings["minScanMs"]
        and offsets[0] == 0
        and offsets == sorted(set(offsets))
        and offsets[-1] <= body.conditionMetOffsetMs
        and all(
            abs((event.observedAt - body.activeAnchorAt).total_seconds() * 1000 - event.offsetMs) <= 1
            and event.foreground and event.missionScreenActive and event.bluetoothEnabled
            and event.permissionsGranted and event.locationServiceEnabled and event.scanRunning
            for event in body.deviceEvents
        )
    )


def sealed_targets(db, session_id, sealed_ms):
    targets = {}
    for item in db.execute(
        """SELECT event_id, qualification, payload FROM observations
           WHERE session_id=? AND reason IS NULL""", (session_id,),
    ):
        event = json.loads(item["payload"])
        if target_by_seal(item["qualification"], event["offsetMs"], sealed_ms):
            targets[item["event_id"]] = (item["qualification"], event)
    return targets


def strict_negative_ms(body, targets):
    # Negative time ends at the first real sighting, even without a usable packet.
    cutoff = min((0 if kind == "PRE_ACTIVE_GHOST_EXCLUSION" else event["offsetMs"]
                  for kind, event in targets.values()), default=body.conditionMetOffsetMs)
    fixes = {fix.fixId: fix for fix in body.gpsFixes}
    return sum(
        max(0, min(interval.endOffsetMs, cutoff) - interval.startOffsetMs)
        for interval in body.gpsIntervals
        if (fix := fixes[interval.fixId]).accuracyMeters <= 20
        and fix.distanceMeters + fix.accuracyMeters <= 40
    )


def completion_error(db, row, body, received, settings):
    anchor = datetime.fromisoformat(row["gps_at"])
    active_ms = settings["activeLimitMs"]
    elapsed_ms = (datetime.fromisoformat(received) - anchor).total_seconds() * 1000
    manifest = body.observationManifest
    if (
        truncate_to_milliseconds(body.activeAnchorAt) != truncate_to_milliseconds(anchor)
        or manifest.sealedAtOffsetMs != body.conditionMetOffsetMs
        or not body.conditionMetOffsetMs <= body.evidencePersistedOffsetMs <= active_ms
        or body.qualifiedNegativeScanMs > body.totalValidScanMs
        or body.evidencePersistedOffsetMs > elapsed_ms
        or not manifest.complete
        or manifest.eventIds != body.observedEventIds
        or manifest.targetEventCount != len(manifest.eventIds)
        or len(set(manifest.eventIds)) != len(manifest.eventIds)
        or not valid_completion_scan(body, settings)
    ):
        return "COMPLETION_EVIDENCE_INVALID"

    targets = sealed_targets(db, row["session_id"], body.conditionMetOffsetMs)
    eligible = {key: event for key, (kind, event) in targets.items() if kind == "ACTIVE_QUALIFIED"}
    if body.outcomeClaim == "NEGATIVE_COMPLETE":
        if ("miningDamageUnitsPerMs" not in settings or targets or manifest.eventIds
                or body.targetObserved or body.preActiveTargetObserved or body.activeQualifiedTargetObserved):
            return "COMPLETION_EVIDENCE_INVALID"
    else:
        ids = set(manifest.eventIds)
        if not body.targetObserved or not body.activeQualifiedTargetObserved or not ids:
            return "COMPLETION_EVIDENCE_INVALID"
        if targets.keys() - ids:
            return "COMPLETION_EVIDENCE_INVALID"
        if ids - targets.keys():
            return "OBSERVATION_EVIDENCE_INCOMPLETE"
        pre_active = any(kind == "PRE_ACTIVE_GHOST_EXCLUSION" for kind, _ in targets.values())
        if not eligible or body.preActiveTargetObserved != pre_active:
            return "COMPLETION_EVIDENCE_INVALID"

    if "miningDamageUnitsPerMs" in settings and body.qualifiedNegativeScanMs != strict_negative_ms(body, targets):
        return "COMPLETION_EVIDENCE_INVALID"
    if body.outcomeClaim == "NEGATIVE_COMPLETE":
        required_ms = json.loads(row["snapshot"]).get("ghostScanRequiredMs", GHOST_SCAN_REQUIRED_MS)
        if body.qualifiedNegativeScanMs < required_ms:
            return "CONDITIONS_NOT_MET"

    damage_per_ms = settings.get("miningDamageUnitsPerMs")
    if damage_per_ms is not None:
        if "bonusHits" in body.model_fields_set:
            return "COMPLETION_EVIDENCE_INVALID"
        initial_hp_units = settings["initialHp"] * 10_000
        required_mining_ms = (initial_hp_units + damage_per_ms - 1) // damage_per_ms
        if body.miningActiveMs < required_mining_ms:
            return "CONDITIONS_NOT_MET"
        if body.miningActiveMs > required_mining_ms:
            return "COMPLETION_EVIDENCE_INVALID"
        return None

    if "bonusHits" not in body.model_fields_set or body.miningActiveMs != body.totalValidScanMs:
        return "COMPLETION_EVIDENCE_INVALID"
    seen = set()
    last_offset = -settings["minBonusHitIntervalMs"]
    for hit in body.bonusHits:
        event = eligible.get(hit.eventId)
        if (
            event is None or hit.eventId in seen or not event["packetParsed"]
            or event["offsetMs"] != hit.offsetMs
            or hit.offsetMs - last_offset < settings["minBonusHitIntervalMs"]
        ):
            return "COMPLETION_EVIDENCE_INVALID"
        seen.add(hit.eventId)
        last_offset = hit.offsetMs
    damage = body.miningActiveMs * settings["baseDamagePerSecond"] // 1000
    damage += len(seen) * settings["bonusHitDamage"]
    if damage < settings["initialHp"]:
        return "CONDITIONS_NOT_MET"
    return None


def completion_measurements(db, row, body, snapshot):
    included_ids = set(body.observedEventIds)
    zero_rules = read_registered_zero_rules(db, "ble")
    observations = db.execute(
        """SELECT event_id, payload FROM observations
           WHERE session_id=? AND qualification='ACTIVE_QUALIFIED' AND reason IS NULL""",
        (row["session_id"],),
    )
    for observation in observations:
        if observation["event_id"] not in included_ids:
            continue
        event = json.loads(observation["payload"])
        if event["offsetMs"] > body.conditionMetOffsetMs:
            continue
        assessed = assess_ble_quality(event, snapshot["sensorBinding"], row["session_id"],
                                      zero_rules=zero_rules)
        if assessed is not None:
            yield event["offsetMs"], event["eventId"], assessed


@app.post("/api/v1/attempts/{sessionId}/submissions")
def submit_completion(sessionId: str, body: CompletionSubmission, credentials=Depends(bearer)):
    if credentials is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    try:
        with attempt_arrival(_completion_and_termination_arrivals, sessionId, credentials) as received:
            try:
                account = get_account(credentials)
                if account is None:
                    return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
                user_id = account["user_id"]
                rejected = record_completion_receipt(sessionId, user_id, body, received)
            except sqlite3.OperationalError as exc:
                if retryable_storage_failure(exc):
                    defer_completion_receipt(sessionId, body, received, credentials)
                raise
            if rejected is not None:
                return rejected
        response = accept_completion(sessionId, user_id, body)
    except sqlite3.OperationalError as exc:
        if not retryable_storage_failure(exc):
            raise
        return error(503, "SUBMISSION_UNCONFIRMED", "완료 접수를 확인할 수 없습니다.")
    if isinstance(response, JSONResponse):
        return response
    response = recover_reward(user_id, response)
    if response["status"] in ("COMPLETION_PENDING", "REWARD_PENDING"):
        return JSONResponse(status_code=202, content=response)
    return response


def completion_payload_hash(body):
    return digest(json.dumps([body.model_dump(mode="json"), "bonusHits" in body.model_fields_set], sort_keys=True))


def completion_versions_match(row, snapshot, body):
    settings = snapshot["settings"]
    return (body.coreRuleVersion == row["core_version"]
            and body.settingsVersion == settings["version"]
            and body.ruleVersion == settings["ruleVersion"])


def completion_receipt(body, received):
    return {"receivedAt": received, "payloadHash": completion_payload_hash(body)}


def completion_versions_hash(core_version, settings_version, rule_version):
    return digest(json.dumps([core_version, settings_version, rule_version]))


def defer_completion_receipt(session_id, body, received, credentials):
    """Stage receipt metadata even when the main DB cannot authenticate a read."""
    try:
        completion_receipt_journal.save(
            database_path(), session_id, digest(credentials.credentials),
            completion_versions_hash(body.coreRuleVersion, body.settingsVersion, body.ruleVersion),
            received, completion_payload_hash(body),
        )
    except (OSError, sqlite3.Error):
        logger.exception("Could not persist a deferred completion receipt")


def discard_applied_completion_receipts(db):
    # At BEGIN IMMEDIATE, these acknowledgements are from committed transactions.
    ids = db.execute("SELECT receipt_id FROM completion_receipt_journal_applied").fetchall()
    if ids:
        completion_receipt_journal.discard(database_path(), ids)
        db.executemany("DELETE FROM completion_receipt_journal_applied WHERE receipt_id=?", ids)


def restore_deferred_completion_receipts(db):
    for pending in completion_receipt_journal.pending(database_path()):
        applied = db.execute("""INSERT OR IGNORE INTO completion_receipt_journal_applied (receipt_id)
            VALUES (?)""", (pending["receipt_id"],))
        if not applied.rowcount:
            continue
        # Ownership, versions and the original deadline must be checked under the main DB lock.
        row = db.execute("""SELECT a.* FROM attempts AS a JOIN accounts AS u ON u.user_id=a.user_id
            WHERE a.session_id=? AND u.token_hash=?""", (pending["session_id"], pending["token_hash"])).fetchone()
        if (row is None or row["status"] not in ("ACTIVE", "SUBMISSION_GRACE")
                or pending["received_at"] > row["submission_deadline"]):
            continue
        snapshot = json.loads(row["snapshot"])
        settings = snapshot["settings"]
        versions = completion_versions_hash(row["core_version"], settings["version"], settings["ruleVersion"])
        if snapshot.get("completionReceipt") or snapshot.get("completion") or pending["versions_hash"] != versions:
            continue
        snapshot["completionReceipt"] = {"receivedAt": pending["received_at"], "payloadHash": pending["payload_hash"]}
        db.execute("UPDATE attempts SET snapshot=? WHERE session_id=?", (json.dumps(snapshot), row["session_id"]))


def completion_closed(row):
    if row["status"] == "EXPIRED":
        return error(409, "SUBMISSION_EXPIRED", "완료 근거 제출 기한이 지났습니다.")
    return error(409, "SESSION_CLOSED", "완료 근거를 제출할 수 없는 세션입니다.")


def record_completion_receipt(session_id, user_id, body, received):
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, now())
        row = find_attempt(db, user_id, session_id)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        snapshot = json.loads(row["snapshot"])
        if snapshot.get("completion"):
            return  # The existing completion handles idempotent replays.
        if row["status"] not in ("ACTIVE", "SUBMISSION_GRACE"):
            return completion_closed(row)
        if snapshot.get("completionReceipt"):
            return  # The storage transaction checks the original proof.
        if received > row["submission_deadline"]:
            return error(409, "SUBMISSION_EXPIRED", "완료 근거 제출 기한이 지났습니다.")
        if not completion_versions_match(row, snapshot, body):
            return error(409, "CONFIG_VERSION_MISMATCH", "세션의 설정 버전과 다릅니다.")
        snapshot["completionReceipt"] = completion_receipt(body, received)
        db.execute("UPDATE attempts SET snapshot=? WHERE session_id=?", (json.dumps(snapshot), session_id))


def accept_completion(sessionId, user_id, body):
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        row = find_attempt(db, user_id, sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")

        snapshot = json.loads(row["snapshot"])
        payload = body.model_dump(mode="json")
        existing = snapshot.get("completion")
        if existing:
            previous_manifest = existing["submission"]["observationManifest"]
            if (
                "targetEventCount" not in previous_manifest
                and body.observationManifest.targetEventCount == len(body.observationManifest.eventIds)
            ):
                payload["observationManifest"].pop("targetEventCount", None)
            if (
                existing["submission"] != payload
                or existing.get("bonusHitsProvided", "bonusHits" in body.model_fields_set)
                != ("bonusHits" in body.model_fields_set)
            ):
                return error(409, "IDEMPOTENCY_CONFLICT", "최초 완료 제출과 내용이 다릅니다.")
            return session_view(db, row, now())
        if row["status"] not in ("ACTIVE", "SUBMISSION_GRACE"):
            return completion_closed(row)

        receipt = snapshot.get("completionReceipt")
        if receipt is None or receipt["payloadHash"] != completion_payload_hash(body):
            return error(409, "IDEMPOTENCY_CONFLICT", "최초 완료 제출과 내용이 다릅니다.")
        received = receipt["receivedAt"]
        reason = completion_error(db, row, body, received, snapshot["settings"])
        if reason and reason != "OBSERVATION_EVIDENCE_INCOMPLETE":
            if now() > row["submission_deadline"]:
                db.execute("UPDATE attempts SET status='FAILED', reason=? WHERE session_id=?", (reason, sessionId))
            else:
                del snapshot["completionReceipt"]
                db.execute("UPDATE attempts SET snapshot=? WHERE session_id=?", (json.dumps(snapshot), sessionId))
            return error(422, reason, "완료 근거를 확인하세요.")
        stored = now()
        reporting.merge_frozen_uploads(db, sessionId, body.researchUploads, stored)
        del snapshot["completionReceipt"]
        snapshot["completion"] = {
            "submission": payload, "receivedAt": received, "storedAt": stored,
            "bonusHitsProvided": "bonusHits" in body.model_fields_set,
        }
        if reason:
            snapshot["completion"]["reconciliationDeadlineAt"] = add_ms(stored, OBSERVATION_RECONCILIATION_MS)
            db.execute(
                "UPDATE attempts SET status='COMPLETION_PENDING', reason=?, snapshot=? WHERE session_id=?",
                ("OBSERVATION_RECONCILIATION_PENDING", json.dumps(snapshot), sessionId),
            )
            return session_view(db, find_attempt(db, user_id, sessionId), stored)
        return queue_verified_reward(db, row, snapshot, stored)


def queue_verified_reward(db, row, snapshot, verified_at):
    snapshot["completion"]["verifiedAt"] = verified_at
    db.execute("UPDATE attempts SET status='REWARD_PENDING', reason=NULL, snapshot=? WHERE session_id=?",
               (json.dumps(snapshot), row["session_id"]))
    if snapshot["completion"]["submission"]["outcomeClaim"] == "NEGATIVE_COMPLETE":
        enqueue_analysis_recheck(db, sensor_id=row["sensor_id"], kind="VERIFIED_NEGATIVE",
                                 event_key=row["session_id"], requested_at=datetime.fromisoformat(verified_at))
    return session_view(db, find_attempt(db, row["user_id"], row["session_id"]), verified_at)


def frozen_submission(completion):
    submitted = completion["submission"].copy()
    # Only previously frozen payloads may predate the required count.
    manifest = submitted["observationManifest"]
    if "targetEventCount" not in manifest:
        submitted["observationManifest"] = {**manifest, "targetEventCount": len(manifest["eventIds"])}
    if not completion.get("bonusHitsProvided", "bonusHits" in submitted):
        submitted.pop("bonusHits", None)
    return CompletionSubmission.model_validate(submitted)


def retryable_storage_failure(exc):
    return (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (
        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY,
    )


def recover_reward(user_id, response):
    if response["status"] != "REWARD_PENDING":
        return response
    try:
        with closing(open_database()) as db, db:
            prepare_attempts(db)
            row = find_attempt(db, user_id, response["sessionId"])
            if row["status"] != "REWARD_PENDING":
                return session_view(db, row, now())
            snapshot = json.loads(row["snapshot"])
            body = frozen_submission(snapshot["completion"])
            return finalize_completion(db, row, body, snapshot)
    except sqlite3.OperationalError as exc:
        if not retryable_storage_failure(exc):
            raise
        return response


def reconcile_pending_completion(db, row):
    snapshot = json.loads(row["snapshot"])
    pending = snapshot["completion"]
    stamp = now()
    if stamp > pending["reconciliationDeadlineAt"]:
        advance_attempts(db, stamp)
        return

    body = frozen_submission(pending)
    reason = completion_error(db, row, body, pending["receivedAt"], snapshot["settings"])
    if reason == "OBSERVATION_EVIDENCE_INCOMPLETE":
        return
    if reason:
        db.execute(
            "UPDATE attempts SET status='FAILED', reason=? WHERE session_id=?",
            (reason, row["session_id"]),
        )
        return

    return queue_verified_reward(db, row, snapshot, stamp)


def field_gap_amount_units(db, sensor_id, completed, policy_version):
    threshold, amounts = FIELD_GAP_POLICIES[policy_version]
    prior = db.execute(
        """SELECT MAX(json_extract(snapshot, '$.completion.completedAt'))
           FROM attempts WHERE sensor_id=? AND status='COMPLETED'""",
        (sensor_id,),
    ).fetchone()[0]
    if prior is None:
        return amounts[-1]

    gap = datetime.fromisoformat(completed) - datetime.fromisoformat(prior)
    tier = max(0, min(len(amounts) - 1, gap // threshold))
    return amounts[tier]


def finalize_completion(db, row, body, snapshot):
    user_id = row["user_id"]
    sessionId = row["session_id"]
    # Re-read under the same write lock as settlement, including recovery after a crash.
    if body.outcomeClaim == "NEGATIVE_COMPLETE":
        conflicts = sealed_targets(db, sessionId, body.conditionMetOffsetMs)
        if conflicts:
            block_ghost_reward(db, row, conflicts)
            return session_view(db, find_attempt(db, user_id, sessionId), now())
    completed = now()
    economy.settle_production(db, user_id, completed, f"acquire:{sessionId}")
    grants = []
    measurements = list(completion_measurements(db, row, body, snapshot)) if (
        body.outcomeClaim == "OBSERVED_COMPLETE"
    ) else []
    if any(item.measured_at is not None and item.temperature.error is None and item.gas.error is None
           for _, _, item in measurements):
        db.execute(
            "INSERT INTO mission_collection_grants (session_id, user_id, amount_units) VALUES (?, ?, ?)",
            (sessionId, user_id, COLLECTION_SUCCESS_UNITS),
        )
        grants.append({"type": "COLLECTION_SUCCESS", "amountUnits": COLLECTION_SUCCESS_UNITS})

    amount = field_gap_amount_units(
        db, row["sensor_id"], completed, snapshot.get("gapPolicyVersion", "field-gap-v1")
    )
    if amount:
        db.execute(
            "INSERT INTO mission_field_gap_grants (session_id, user_id, amount_units) VALUES (?, ?, ?)",
            (sessionId, user_id, amount),
        )
        grants.append({"type": "FIELD_GAP", "amountUnits": amount})

    grade = snapshot["grade"]
    eligible_temperatures = (
        (offset, event_id, item.temperature.value)
        for offset, event_id, item in measurements
        if item.measured_at is not None and item.temperature.error is None
    )
    _, temperature_event, last_temperature = max(eligible_temperatures, default=(0, "", None))
    element = "GHOST" if body.outcomeClaim == "NEGATIVE_COMPLETE" else temperature_basis.element_for(
        snapshot.get("temperatureBasis"), last_temperature,
    )
    fallback = None
    if element != "GHOST":
        if not snapshot.get("temperatureBasis"):
            fallback = "NO_VALID_BASIS"
        elif last_temperature is None:
            fallback = "NO_VALID_MEASUREMENT"
    snapshot["temperatureDecision"] = {
        "element": element, "basisVersion": snapshot.get("temperatureBasisVersion"),
        "measuredTempC": str(last_temperature) if last_temperature is not None else None,
        "eventId": temperature_event or None, "fallbackReason": fallback,
    }
    species_id = f"{grade.lower()}-{element.lower()}"
    instance_id = str(uuid4())
    cooldown_until = add_ms(completed, COMPLETION_COOLDOWN_MS)
    is_new = db.execute(
        "SELECT 1 FROM mission_monsters WHERE user_id=? AND species_id=? LIMIT 1",
        (user_id, species_id),
    ).fetchone() is None
    db.execute(
        """INSERT INTO mission_monsters (
            session_id, instance_id, user_id, sensor_id, species_id, grade, element,
            acquired_at, cooldown_until
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (sessionId, instance_id, user_id, row["sensor_id"], species_id,
         grade, element, completed, cooldown_until),
    )
    snapshot["completion"].update({
        "reward": {
            "monster": {
                "instanceId": instance_id, "speciesId": species_id,
                "grade": grade, "element": element, "isNew": is_new,
            },
            "grants": grants,
            "cooldownUntil": cooldown_until,
        },
        "completedAt": completed,
    })
    db.execute(
        "UPDATE attempts SET status='COMPLETED', reason=NULL, snapshot=? WHERE session_id=?",
        (json.dumps(snapshot), sessionId),
    )
    enqueue_analysis_recheck(db, sensor_id=row["sensor_id"], kind="FINAL_COMPLETION",
                             event_key=sessionId, requested_at=datetime.fromisoformat(completed))
    reevaluable_metrics = set()
    for _, _, measurement in measurements:
        reevaluable_metrics.add("TIMESTAMP")
        if measurement.measured_at is not None:
            reevaluable_metrics.update(("TEMP", measurement.gas_kind))
    qualified_rechecks = {"BLE_NO_OBSERVATION_REPEATED"}
    qualified_rechecks.update(
        reason for reason in snapshot.get("recheckCampaigns", {})
        if reason.startswith("ble/") and reason.split("/", 2)[1] in reevaluable_metrics
    )
    record_recheck_completion(db, snapshot.get("recheckCampaigns", {}), qualified_rechecks, sessionId)
    return session_view(db, find_attempt(db, user_id, sessionId), now())


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requestId: UUID
    reasonCode: Literal["USER_CANCELLED"]


@app.post("/api/v1/attempts/{sessionId}/cancel")
def cancel_attempt(sessionId: str, body: CancelRequest, credentials=Depends(bearer)):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")

    user_id = account["user_id"]
    request_id = str(body.requestId)
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        stamp = now()
        advance_attempts(db, stamp)
        row = find_attempt(db, user_id, sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")

        previous = db.execute(
            "SELECT session_id, reason FROM attempt_cancellations WHERE user_id=? AND request_id=?",
            (user_id, request_id),
        ).fetchone()
        if previous:
            if (previous["session_id"], previous["reason"]) != (sessionId, body.reasonCode):
                return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
            return session_view(db, row, stamp)

        if json.loads(row["snapshot"]).get("completion"):
            return error(409, "COMPLETION_ALREADY_STORED", "이미 완료 근거가 저장됐습니다.")
        if row["status"] not in ("GPS_PENDING", "ACTIVE", "SUBMISSION_GRACE"):
            return error(409, "SESSION_CLOSED", "취소할 수 없는 세션입니다.")

        db.execute(
            "INSERT INTO attempt_cancellations (user_id, request_id, session_id, reason) VALUES (?, ?, ?, ?)",
            (user_id, request_id, sessionId, body.reasonCode),
        )
        snapshot = json.loads(row["snapshot"])
        snapshot["cancelledAt"] = stamp
        db.execute(
            "UPDATE attempts SET status='CANCELLED', reason=?, snapshot=? WHERE session_id=?",
            (body.reasonCode, json.dumps(snapshot), sessionId),
        )
        return session_view(db, find_attempt(db, user_id, sessionId), stamp)


class TerminationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requestId: UUID
    reasonCode: Literal[
        "OUT_OF_RANGE", "BLUETOOTH_OFF", "PERMISSION_REVOKED", "SCAN_INTERRUPTED",
        "FOREGROUND_EXIT", "LOCATION_SERVICE_OFF",
    ]
    occurredAt: AwareDatetime
    phase: Literal["GPS_PENDING", "ACTIVE"]
    phaseAnchorAt: AwareDatetime
    offsetMs: int = Field(ge=0, strict=True)
    deviceEvent: ObservationDeviceEvent
    gpsFix: ObservationFix | None


def valid_termination(row, body, snapshot, received):
    is_active = body.phase == "ACTIVE"
    anchor = row["gps_at"] if is_active else row["started_at"]
    deadline = row["active_deadline"] if is_active else row["gps_deadline"]
    if not anchor or not deadline or (not is_active and row["gps_at"]):
        return False

    device = body.deviceEvent
    elapsed_ms = (body.occurredAt - body.phaseAnchorAt).total_seconds() * 1000
    if (
        truncate_to_milliseconds(body.phaseAnchorAt) != truncate_to_milliseconds(datetime.fromisoformat(anchor))
        or abs(elapsed_ms - body.offsetMs) > 1
        or not datetime.fromisoformat(anchor) <= body.occurredAt <= min(received, datetime.fromisoformat(deadline))
        or device.offsetMs != body.offsetMs
        or device.observedAt != body.occurredAt
    ):
        return False

    signals = {
        "BLUETOOTH_OFF": not device.bluetoothEnabled,
        "PERMISSION_REVOKED": not device.permissionsGranted,
        "SCAN_INTERRUPTED": not device.scanRunning,
        "FOREGROUND_EXIT": not (device.foreground and device.missionScreenActive),
        "LOCATION_SERVICE_OFF": not device.locationServiceEnabled,
    }
    if body.reasonCode != "OUT_OF_RANGE":
        return signals[body.reasonCode]

    fix = body.gpsFix
    settings = snapshot["settings"]
    return is_active and fix is not None and (
        fix.sampledOffsetMs <= body.offsetMs
        # The monotonic offset and age determine ordering and freshness. Only the
        # optional phone wall clock may lead; the event itself must still be on time.
        and (fix.sampledAt is None or fix.sampledAt - body.occurredAt <= EXIT_SAMPLE_MAX_LEAD)
        and fix.fixAgeMs + body.offsetMs - fix.sampledOffsetMs <= settings["maxFixAgeMs"]
        and fix.accuracyMeters <= settings["startAccuracyMeters"]
        and fix.distanceMeters > settings["startRadiusMeters"]
    )


@app.post("/api/v1/attempts/{sessionId}/terminations")
def terminate_attempt(sessionId: str, body: TerminationRequest, credentials=Depends(bearer)):
    if credentials is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with attempt_arrival(_completion_and_termination_arrivals, sessionId, credentials,
                         protects_deadline=False) as received:
        account = get_account(credentials)
        if account is None:
            return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
        return apply_termination(sessionId, account["user_id"], body, received)


def apply_termination(session_id, user_id, body, received):
    key = (user_id, str(body.requestId))
    payload = json.dumps(body.model_dump(mode="json"), sort_keys=True)
    messages = {
        "SESSION_CLOSED": "종료할 수 없는 세션입니다.",
        "TERMINATION_EVIDENCE_INVALID": "종료 시각과 기기 상태 근거를 확인하세요.",
    }
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        row = find_attempt(db, user_id, session_id)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        previous = db.execute("""SELECT * FROM attempt_terminations
            WHERE user_id=? AND request_id=?""", key).fetchone()
        if previous is not None:
            if previous["session_id"] != session_id or previous["payload"] != payload:
                return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
            if previous["error_code"]:
                code = previous["error_code"]
                return error(previous["error_status"], code, messages[code])
            return json.loads(previous["response"])

        advance_attempts(db, received)
        row = find_attempt(db, user_id, session_id)
        snapshot = json.loads(row["snapshot"])
        response = None
        http_status, code = None, None
        if (row["status"] not in ("GPS_PENDING", "ACTIVE", "SUBMISSION_GRACE")
                or snapshot.get("completionReceipt") or snapshot.get("completion")):
            http_status, code = 409, "SESSION_CLOSED"
        elif not valid_termination(row, body, snapshot, datetime.fromisoformat(received)):
            http_status, code = 422, "TERMINATION_EVIDENCE_INVALID"
        else:
            snapshot["termination"] = {
                **body.model_dump(mode="json"),
                "occurredAt": body.occurredAt.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                "receivedAt": received,
            }
            db.execute("UPDATE attempts SET status='FAILED', reason=?, snapshot=? WHERE session_id=?",
                       (body.reasonCode, json.dumps(snapshot), session_id))
            response = session_view(db, find_attempt(db, user_id, session_id), received)

        db.execute("""INSERT INTO attempt_terminations
            (user_id, request_id, session_id, payload, response, error_status, error_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", (*key, session_id, payload, json.dumps(response), http_status, code))
        return error(http_status, code, messages[code]) if code else response


@app.post("/api/v1/attempts/{sessionId}/research-upload-status")
def report_research_upload(sessionId: str, body: reporting.ResearchReport, credentials=Depends(bearer)):
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        if find_attempt(db, account["user_id"], sessionId) is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        current, code = reporting.record_report(db, sessionId, body, now())
        if code:
            return error(409, code, "Research 보고 ID 또는 업로드 상태가 기존 기록과 충돌합니다.")
        return {"currentResearchUpload": current}


app.include_router(create_admin_api(
    database_path, open_database, prepare_attempts, advance_attempts, session_view, mission_items, lambda: now(),
))
