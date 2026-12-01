import hashlib
import hmac
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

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


def error(http_status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"code": code, "message": message, "details": None}},
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return error(422, "VALIDATION_ERROR", "요청 형식이 올바르지 않습니다.")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def open_database():
    default_path = Path(__file__).with_name("senseloop_dev.sqlite3")
    connection = sqlite3.connect(os.environ.get("SENSELOOP_DB", str(default_path)))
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
    return GameState(
        userId=account["user_id"], lastSettledAt=account["created_at"], serverNow=now()
    )


def demo_missions() -> list[MissionItem]:
    # Coordinates and eligibility below are synthetic local test fixtures.
    return [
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
    if get_account(credentials) is None:
        return error(401, "AUTH_REQUIRED", "인증이 필요합니다.")
    items = demo_missions()
    recommended = sorted(
        (item for item in items if item.participationMode == "RECOMMENDED"),
        key=lambda item: (-(item.recommendationScore or 0), int(item.sensorId.split()[-1])),
    )
    manual = [item for item in items if item.participationMode == "MANUAL_ONLY"]
    unavailable = [item for item in items if item.participationMode == "UNAVAILABLE"]
    views = {"recommended": recommended, "manual": manual, "all": recommended + manual + unavailable}
    return MissionList(items=views[view], view=view)
