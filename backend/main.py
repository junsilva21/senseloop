import hashlib
import hmac
import json
import math
import secrets
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

import game_economy as economy
from admin_sensor_view import create_admin_router

app = FastAPI(title="SenseLoop Day 1")
bearer = HTTPBearer(auto_error=False)
View = Literal["recommended", "manual", "all"]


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


class MissionList(BaseModel):
    items: list[MissionItem]
    view: View


def error(http_status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"code": code, "message": message, "details": details}},
    )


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
        items = [apply_availability(db, item, account["user_id"], current, occupied)
                 for item in demo_missions()]
    recommended = sorted(
        (item for item in items if item.participationMode == "RECOMMENDED"),
        key=lambda item: (-(item.recommendationScore or 0), int(item.sensorId.split()[-1])),
    )
    manual = [item for item in items if item.participationMode == "MANUAL_ONLY"]
    unavailable = [item for item in items if item.participationMode == "UNAVAILABLE"]
    views = {"recommended": recommended, "manual": manual, "all": recommended + manual + unavailable}
    return MissionList(items=views[view], view=view)


class AttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensorId: str
    requestId: UUID
    coreRuleVersion: str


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
ACTIVE_MS = 300_000
GRACE_MS = 600_000
FIX_AGE_MS = 30_000


COLLECTION_SUCCESS_UNITS = 5_000_000
FIELD_GAP_POLICY_VERSION = "field-gap-v1"
FIELD_GAP_POLICIES = {
    "field-gap-v1": (timedelta(hours=48), (0, 25_000_000, 50_000_000, 80_000_000)),
}
MONSTER_CAPACITY = economy.MONSTER_CAPACITY
COMPLETION_COOLDOWN_MS = 6 * 60 * 60 * 1000
GHOST_SCAN_REQUIRED_MS = 70_000
OBSERVATION_RECONCILIATION_MS = 3_600_000


def prepare_attempts(db):
    db.execute("""CREATE TABLE IF NOT EXISTS attempt_cancellations (
        user_id TEXT NOT NULL, request_id TEXT NOT NULL,
        session_id TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY (user_id, request_id)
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
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_open_or_pending_attempt_per_user
        ON attempts(user_id)
        WHERE status IN ('GPS_PENDING','ACTIVE','SUBMISSION_GRACE','COMPLETION_PENDING')""")
    db.execute("""CREATE INDEX IF NOT EXISTS completed_attempts_by_sensor
        ON attempts(sensor_id) WHERE status='COMPLETED'""")
    economy.prepare_economy(db)
    db.execute("BEGIN IMMEDIATE")


def add_ms(stamp, ms):
    return (datetime.fromisoformat(stamp) + timedelta(milliseconds=ms)).isoformat(timespec="microseconds")


def advance_attempts(db, stamp):
    db.execute("""UPDATE attempts SET status='FAILED', reason='GPS_EXPIRED'
        WHERE status='GPS_PENDING' AND gps_deadline < ?""", (stamp,))
    db.execute("""UPDATE attempts SET status='SUBMISSION_GRACE'
        WHERE status='ACTIVE' AND active_deadline < ?""", (stamp,))
    db.execute("""UPDATE attempts SET status='EXPIRED'
        WHERE status='SUBMISSION_GRACE' AND submission_deadline < ?""", (stamp,))
    db.execute("""UPDATE attempts SET status='FAILED', reason='OBSERVATION_EVIDENCE_INCOMPLETE'
        WHERE status='COMPLETION_PENDING'
          AND json_extract(snapshot, '$.completion.reconciliationDeadlineAt') < ?""", (stamp,))


def occupied_attempt(db, user_id):
    return db.execute("""SELECT session_id FROM attempts WHERE user_id=?
        AND status IN ('GPS_PENDING','ACTIVE','SUBMISSION_GRACE','COMPLETION_PENDING','REWARD_PENDING')""",
        (user_id,)).fetchone()


def owned_monster_count(db, user_id):
    return len(economy.owned_monsters(db, user_id))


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
        remaining = max(0, math.ceil(delta.total_seconds() * 1_000))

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


def session_view(row, stamp):
    snapshot = json.loads(row["snapshot"])
    completion = snapshot.get("completion", {})
    settings = snapshot["settings"]
    if "miningDamageUnitsPerMs" in settings:
        settings.setdefault("minBleAnimationIntervalMs", MIN_BLE_ANIMATION_INTERVAL_MS)
    return {
        "sessionId": row["session_id"], "sensorId": row["sensor_id"],
        "status": row["status"], "reasonCode": row["reason"],
        "startedAt": row["started_at"], "gpsDeadlineAt": row["gps_deadline"],
        "gpsReceivedAt": row["gps_at"], "activeAt": row["gps_at"],
        "activeDeadlineAt": row["active_deadline"], "submissionDeadlineAt": row["submission_deadline"],
        "receivedAt": completion.get("receivedAt"), "storedAt": completion.get("storedAt"),
        "verifiedAt": completion.get("verifiedAt"), "completedAt": completion.get("completedAt"),
        "reconciliationDeadlineAt": completion.get("reconciliationDeadlineAt"),
        "reward": completion.get("reward") if row["status"] == "COMPLETED" else None,
        "researchUploads": [], "coreRuleVersion": row["core_version"],
        "serverNow": stamp, "sensorBinding": snapshot["sensorBinding"],
        "settings": settings,
    }


def find_attempt(db, user_id, session_id):
    return db.execute("SELECT * FROM attempts WHERE user_id=? AND session_id=?",
                      (user_id, session_id)).fetchone()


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
        prior = db.execute("SELECT * FROM attempts WHERE user_id=? AND request_id=?",
                           (user_id, str(body.requestId))).fetchone()
        if prior:
            if (prior["sensor_id"], prior["core_version"]) != (body.sensorId, body.coreRuleVersion):
                return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
            return session_view(prior, stamp)
        if body.coreRuleVersion != os.environ.get("SENSELOOP_CORE_RULE_VERSION", CORE_VERSION):
            return error(409, "CONFIG_VERSION_MISMATCH", "Core 규칙 버전을 확인하세요.")
        sensor = next((s for s in demo_missions() if s.sensorId == body.sensorId), None)
        if not sensor or not sensor.eligible:
            return error(409, "MISSION_UNAVAILABLE", "미션을 시작할 수 없습니다.")
        occupied = occupied_attempt(db, user_id)
        sensor = apply_availability(db, sensor, user_id, stamp, occupied)
        if not sensor.eligible:
            details = (
                {"sessionId": occupied["session_id"]}
                if occupied is not None and sensor.unavailableReason == "SESSION_ALREADY_OCCUPIED"
                else None
            )
            return error(409, sensor.unavailableReason, "미션을 시작할 수 없습니다.", details)
        session_id = str(uuid4())
        score = sensor.recommendationScore or 0
        draw = secrets.randbelow(1000)
        grade = "NORMAL"
        if sensor.participationMode != "MANUAL_ONLY":
            if draw >= 990 - score:
                grade = "LEGEND"
            elif draw >= 850 - 2 * score:
                grade = "EPIC"
        opensrc = sensor.sensorId == "sensor 07"
        equipped_level, _ = economy.wallet_state(db, user_id)
        snapshot = {
            "grade": grade, "recommendationScore": score,
            "gapPolicyVersion": FIELD_GAP_POLICY_VERSION,
            "sensorBinding": {"labId": sensor.sensorId, "bleName": "opensrc1" if opensrc else sensor.sensorId,
                              "packetType": "OPENSRC" if opensrc else "GENERAL", "latitude": sensor.latitude,
                              "longitude": sensor.longitude},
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
            (session_id, user_id, body.sensorId, str(body.requestId), body.coreRuleVersion,
             stamp, add_ms(stamp, GPS_MS), json.dumps(snapshot)))
        return session_view(find_attempt(db, user_id, session_id), stamp)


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
        return session_view(row, stamp)


def distance_m(body, binding):
    lat1 = math.radians(body.latitude)
    lat2 = math.radians(binding["latitude"])
    dlon = math.radians(binding["longitude"] - body.longitude)
    a = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
    return 12_742_000 * math.asin(math.sqrt(min(1.0, a)))


@app.post("/api/v1/attempts/{sessionId}/gps")
def authenticate_gps(sessionId: str, body: GpsRequest, credentials=Depends(bearer)):
    received = now()
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    user_id = account["user_id"]
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, received)
        row = find_attempt(db, user_id, sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")
        canonical = body.model_dump_json()
        if row["gps_request"]:
            if row["gps_request"] == canonical:
                return session_view(row, now())
            if json.loads(row["gps_request"])["requestId"] == str(body.requestId):
                return error(409, "IDEMPOTENCY_CONFLICT", "요청 ID의 내용이 달라졌습니다.")
        if row["reason"] == "GPS_EXPIRED":
            return session_view(row, now())
        if row["status"] != "GPS_PENDING":
            return error(409, "SESSION_CLOSED", "GPS 인증 대기 상태가 아닙니다.")
        snapshot = json.loads(row["snapshot"])
        settings = snapshot["settings"]
        age_ms = (datetime.fromisoformat(received) - body.measuredAt).total_seconds() * 1000
        if (body.fixAgeMs > settings["maxFixAgeMs"] or not 0 <= age_ms <= settings["maxFixAgeMs"]
                or body.accuracyMeters > settings["startAccuracyMeters"]
                or distance_m(body, snapshot["sensorBinding"]) > settings["startRadiusMeters"]):
            return error(422, "GPS_FIX_INVALID", "위치 거리, 정확도 또는 측정 시각을 확인하세요.")
        active_deadline = add_ms(received, settings["activeLimitMs"])
        db.execute("""UPDATE attempts SET status='ACTIVE',gps_at=?,active_deadline=?,
            submission_deadline=?,gps_request=? WHERE session_id=?""",
            (received, active_deadline, add_ms(active_deadline, settings["submissionGraceMs"]),
             canonical, sessionId))
        return session_view(find_attempt(db, user_id, sessionId), now())


class ObservationFix(BaseModel):
    fixId: str
    sampledOffsetMs: int = Field(ge=0)
    sampledAt: AwareDatetime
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
def sensor_service_data(event: Observation) -> bytes | None:
    """Extract the unique 0x181A Service Data from the raw advertisement."""
    from base64 import b64decode
    from binascii import Error as Base64Error

    advertisement = event.advertisement
    raw_data = advertisement.get("rawData")
    if advertisement.get("rawEncoding") != "BASE64" or not isinstance(raw_data, str):
        return None

    try:
        raw = b64decode(raw_data, validate=True)
    except (Base64Error, ValueError):
        return None

    offset = 0
    service_data = None
    while offset < len(raw):
        length = raw[offset]
        end = offset + 1 + length
        if length == 0:
            if any(raw[offset + 1:]):
                return None
            break
        if end > len(raw):
            return None

        field = raw[offset + 1:end]
        # 0x16은 16비트 Service Data, 0x181A는 리틀엔디언으로 1A 18.
        if field.startswith(b"\x16\x1a\x18"):
            if service_data is not None:
                return None
            service_data = field[3:]
        offset = end

    return service_data


def has_valid_sensor_measurement(event: Observation, packet_type: str) -> bool:
    data = sensor_service_data(event)
    if data is None or event.measuredAt is None:
        return False
    if packet_type == "GENERAL" and len(data) == 8:
        co2 = int.from_bytes(data[0:2], "little")
        temperature = int.from_bytes(data[2:4], "little", signed=True)
        epoch = int.from_bytes(data[4:8], "little", signed=True)
    elif packet_type == "OPENSRC" and len(data) >= 13:
        temperature = int.from_bytes(data[0:2], "little", signed=True)
        co2 = int.from_bytes(data[7:9], "little")  # OPENSRC reports eCO2.
        epoch = int.from_bytes(data[9:13], "little")
    else:
        return False

    return (
        epoch >= 0
        and event.measuredAt.timestamp() == epoch
        and 400 <= co2 <= 64_999
        and -4_000 <= temperature <= 8_500
    )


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
        and fix.sampledAt <= event.observedAt
        and event.fixAgeMs == fix_age <= settings["maxFixAgeMs"]
        and event.distanceMeters == fix.distanceMeters <= settings["startRadiusMeters"]
        and event.accuracyMeters == fix.accuracyMeters <= settings["startAccuracyMeters"]
        and device.offsetMs == event.offsetMs
        and device.observedAt == event.observedAt
        and device.foreground and device.missionScreenActive and device.bluetoothEnabled
        and device.permissionsGranted and device.locationServiceEnabled and device.scanRunning
    )
    return ("ACTIVE_QUALIFIED" if valid else "SESSION_ONLY"), None


@app.post("/api/v1/attempts/{sessionId}/observations")
def submit_observations(sessionId: str, body: ObservationBatch, credentials=Depends(bearer)):
    received = datetime.fromisoformat(now())
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")

    results = []
    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, now())
        row = find_attempt(db, account["user_id"], sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")

        snapshot = json.loads(row["snapshot"])
        for event in body.events:
            key = (sessionId, event.eventId)
            payload = json.dumps(event.model_dump(mode="json"), sort_keys=True)
            prior = db.execute(
                "SELECT payload, qualification, reason FROM observations WHERE session_id=? AND event_id=?",
                key,
            ).fetchone()
            if prior is None:
                qualification, reason = qualify_observation(event, row, snapshot, received)
                db.execute(
                    "INSERT INTO observations (session_id,event_id,payload,qualification,reason) VALUES (?,?,?,?,?)",
                    (*key, payload, qualification, reason),
                )
                result = "REJECTED" if reason else "STORED"
            elif prior["payload"] != payload:
                result, qualification, reason = "CONFLICT", None, "IDEMPOTENCY_CONFLICT"
            else:
                qualification, reason = prior["qualification"], prior["reason"]
                result = "REJECTED" if reason else "REPLAYED"

            results.append({
                "eventId": event.eventId, "status": result,
                "reasonCode": reason, "qualification": qualification,
            })
        if row["status"] == "COMPLETION_PENDING":
            reconcile_pending_completion(db, row)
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


def ghost_completion_error(body, stored, settings):
    if (
        "miningDamageUnitsPerMs" not in settings
        or body.targetObserved
        or body.preActiveTargetObserved
        or body.activeQualifiedTargetObserved
    ):
        return "COMPLETION_EVIDENCE_INVALID"
    for item in stored.values():
        if item["qualification"] not in (
            "PRE_ACTIVE_GHOST_EXCLUSION", "SESSION_ONLY", "ACTIVE_QUALIFIED",
        ):
            continue
        event = json.loads(item["payload"])
        if event["phase"] == "GPS_PENDING" or event["offsetMs"] <= body.observationManifest.sealedAtOffsetMs:
            return "COMPLETION_EVIDENCE_INVALID"

    fixes = {fix.fixId: fix for fix in body.gpsFixes}
    strict_ms = sum(
        interval.endOffsetMs - interval.startOffsetMs
        for interval in body.gpsIntervals
        if (fix := fixes[interval.fixId]).accuracyMeters <= 20
        and fix.distanceMeters + fix.accuracyMeters <= 40
    )
    if body.qualifiedNegativeScanMs != strict_ms:
        return "COMPLETION_EVIDENCE_INVALID"
    if strict_ms < GHOST_SCAN_REQUIRED_MS:
        return "CONDITIONS_NOT_MET"
    return None


def completion_error(db, row, body, received, settings):
    anchor = datetime.fromisoformat(row["gps_at"])
    active_ms = settings["activeLimitMs"]
    elapsed_ms = (datetime.fromisoformat(received) - anchor).total_seconds() * 1000
    manifest = body.observationManifest
    if (
        truncate_to_milliseconds(body.activeAnchorAt) != truncate_to_milliseconds(anchor)
        or not body.conditionMetOffsetMs <= manifest.sealedAtOffsetMs <= body.evidencePersistedOffsetMs
        or body.conditionMetOffsetMs > active_ms
        or body.evidencePersistedOffsetMs > elapsed_ms
        or not manifest.complete
        or manifest.eventIds != body.observedEventIds
        or len(set(manifest.eventIds)) != len(manifest.eventIds)
        or not valid_completion_scan(body, settings)
    ):
        return "COMPLETION_EVIDENCE_INVALID"

    rows = db.execute(
        "SELECT event_id, qualification, payload FROM observations WHERE session_id=? AND reason IS NULL",
        (row["session_id"],),
    )
    stored = {item["event_id"]: item for item in rows}
    if any(event_id not in stored for event_id in manifest.eventIds):
        return "OBSERVATION_EVIDENCE_INCOMPLETE"
    eligible = {}
    for item in stored.values():
        if item["qualification"] == "ACTIVE_QUALIFIED":
            event = json.loads(item["payload"])
            if event["offsetMs"] <= body.conditionMetOffsetMs:
                eligible[item["event_id"]] = event
    ghost = body.outcomeClaim == "NEGATIVE_COMPLETE"
    if ghost:
        if body.evidencePersistedOffsetMs > active_ms:
            return "COMPLETION_EVIDENCE_INVALID"
        reason = ghost_completion_error(body, stored, settings)
        if reason:
            return reason
    elif (
        not body.targetObserved
        or not body.activeQualifiedTargetObserved
        or not eligible
        or not eligible.keys() <= set(manifest.eventIds)
    ):
        return "COMPLETION_EVIDENCE_INVALID"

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


def has_collection_success(db, row, body: CompletionSubmission, snapshot: dict) -> bool:
    packet_type = snapshot["sensorBinding"]["packetType"]

    included_ids = set(body.observedEventIds)
    observations = db.execute(
        """SELECT event_id, payload
           FROM observations
           WHERE session_id=? AND qualification='ACTIVE_QUALIFIED' AND reason IS NULL""",
        (row["session_id"],),
    )
    for observation in observations:
        if observation["event_id"] not in included_ids:
            continue
        event = Observation.model_validate_json(observation["payload"])
        if (
            event.phase == "ACTIVE"
            and event.targetObserved
            and event.packetParsed
            and event.offsetMs <= body.conditionMetOffsetMs
            and has_valid_sensor_measurement(event, packet_type)
        ):
            return True
    return False


@app.post("/api/v1/attempts/{sessionId}/submissions")
def submit_completion(sessionId: str, body: CompletionSubmission, credentials=Depends(bearer)):
    received = now()
    account = get_account(credentials)
    if account is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")

    with closing(open_database()) as db, db:
        prepare_attempts(db)
        advance_attempts(db, received)
        row = find_attempt(db, account["user_id"], sessionId)
        if row is None:
            return error(404, "SESSION_NOT_FOUND", "세션을 찾을 수 없습니다.")

        snapshot = json.loads(row["snapshot"])
        payload = body.model_dump(mode="json")
        existing = snapshot.get("completion")
        if existing:
            if (
                existing["submission"] != payload
                or existing.get("bonusHitsProvided", "bonusHits" in body.model_fields_set)
                != ("bonusHits" in body.model_fields_set)
            ):
                return error(409, "IDEMPOTENCY_CONFLICT", "최초 완료 제출과 내용이 다릅니다.")
            if row["status"] == "COMPLETION_PENDING":
                return JSONResponse(status_code=202, content=session_view(row, now()))
            return session_view(row, now())
        if row["status"] not in ("ACTIVE", "SUBMISSION_GRACE"):
            return error(409, "SESSION_CLOSED", "완료 근거를 제출할 수 없는 세션입니다.")

        settings = snapshot["settings"]
        if (
            body.coreRuleVersion != row["core_version"]
            or body.settingsVersion != settings["version"]
            or body.ruleVersion != settings["ruleVersion"]
        ):
            return error(409, "CONFIG_VERSION_MISMATCH", "세션의 설정 버전과 다릅니다.")
        reason = completion_error(db, row, body, received, settings)
        if reason == "OBSERVATION_EVIDENCE_INCOMPLETE":
            stored = now()
            snapshot["completion"] = {
                "submission": payload, "receivedAt": received, "storedAt": stored,
                "bonusHitsProvided": "bonusHits" in body.model_fields_set,
                "reconciliationDeadlineAt": add_ms(stored, OBSERVATION_RECONCILIATION_MS),
            }
            db.execute(
                "UPDATE attempts SET status='COMPLETION_PENDING', reason=?, snapshot=? WHERE session_id=?",
                ("OBSERVATION_RECONCILIATION_PENDING", json.dumps(snapshot), sessionId),
            )
            pending = find_attempt(db, account["user_id"], sessionId)
            return JSONResponse(status_code=202, content=session_view(pending, now()))
        if reason:
            return error(422, reason, "완료 근거를 확인하세요.")

        return finalize_completion(db, row, body, snapshot, payload, received, now())


def reconcile_pending_completion(db, row):
    snapshot = json.loads(row["snapshot"])
    pending = snapshot["completion"]
    stamp = now()
    if stamp > pending["reconciliationDeadlineAt"]:
        advance_attempts(db, stamp)
        return

    submitted = pending["submission"].copy()
    if not pending["bonusHitsProvided"]:
        submitted.pop("bonusHits", None)
    body = CompletionSubmission.model_validate(submitted)
    reason = completion_error(db, row, body, pending["receivedAt"], snapshot["settings"])
    if reason == "OBSERVATION_EVIDENCE_INCOMPLETE":
        return
    if reason:
        db.execute(
            "UPDATE attempts SET status='FAILED', reason=? WHERE session_id=?",
            (reason, row["session_id"]),
        )
        return

    finalize_completion(db, row, body, snapshot, pending["submission"],
                        pending["receivedAt"], pending["storedAt"])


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


def finalize_completion(db, row, body, snapshot, payload, received, stored):
    user_id = row["user_id"]
    sessionId = row["session_id"]
    completed = now()
    economy.settle_production(db, user_id, completed, f"acquire:{sessionId}")
    grants = []
    if body.outcomeClaim == "OBSERVED_COMPLETE" and has_collection_success(db, row, body, snapshot):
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

    # Demo missions have no temperature basis, so use the specified fallback.
    grade = snapshot["grade"]
    element = "GHOST" if body.outcomeClaim == "NEGATIVE_COMPLETE" else "EARTH"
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
    snapshot["completion"] = {
        "reward": {
            "monster": {
                "instanceId": instance_id, "speciesId": species_id,
                "grade": grade, "element": element, "isNew": is_new,
            },
            "grants": grants,
            "cooldownUntil": cooldown_until,
        },
        "submission": payload, "receivedAt": received, "storedAt": stored,
        "bonusHitsProvided": "bonusHits" in body.model_fields_set,
        "verifiedAt": completed, "completedAt": completed,
    }
    db.execute(
        "UPDATE attempts SET status='COMPLETED', reason=NULL, snapshot=? WHERE session_id=?",
        (json.dumps(snapshot), sessionId),
    )
    return session_view(find_attempt(db, user_id, sessionId), now())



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
            return session_view(row, stamp)

        if json.loads(row["snapshot"]).get("completion"):
            return error(409, "COMPLETION_ALREADY_STORED", "이미 완료 근거가 저장됐습니다.")
        if row["status"] not in ("GPS_PENDING", "ACTIVE", "SUBMISSION_GRACE"):
            return error(409, "SESSION_CLOSED", "취소할 수 없는 세션입니다.")

        db.execute(
            "INSERT INTO attempt_cancellations (user_id, request_id, session_id, reason) VALUES (?, ?, ?, ?)",
            (user_id, request_id, sessionId, body.reasonCode),
        )
        db.execute(
            "UPDATE attempts SET status='CANCELLED', reason=? WHERE session_id=?",
            (body.reasonCode, sessionId),
        )
        return session_view(find_attempt(db, user_id, sessionId), stamp)
