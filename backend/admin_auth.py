"""Server-side administrator sessions and CSRF for the documented login flow."""

import hashlib
import os
import secrets
import sqlite3
from contextlib import closing
from html import escape
from time import time
from urllib.parse import parse_qs

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

PREAUTH_COOKIE = "sl_admin_preauth"
SESSION_COOKIE = "sl_admin_session"
COOKIE_ATTRIBUTES = {"path": "/admin", "secure": True, "httponly": True, "samesite": "lax"}
PREAUTH_SECONDS = 300
HASH_ITERATIONS = 600_000
PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
}


def failure(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message, "details": None}},
                        status_code=status, headers=PRIVATE_HEADERS)


class AdminError(Exception):
    def __init__(self, status, code, message):
        self.response = failure(status, code, message)


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, HASH_ITERATIONS).hex()


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def tokens_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS admin_auth_tokens (
        token_hash TEXT PRIMARY KEY, purpose TEXT NOT NULL,
        csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL, actor TEXT
    )""")


def create_token(db, purpose, seconds, actor=None):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.execute("DELETE FROM admin_auth_tokens WHERE expires_at<=?", (int(time()),))
    db.execute("INSERT INTO admin_auth_tokens VALUES (?, ?, ?, ?, ?)",
               (token_digest(token), purpose, csrf, int(time()) + seconds, actor))
    return token, csrf


def get_token(db, request, cookie, purpose):
    token = request.cookies.get(cookie)
    if not token:
        return None
    tokens_table(db)
    return db.execute("""SELECT csrf_token, actor, token_hash FROM admin_auth_tokens
        WHERE token_hash=? AND expires_at>? AND purpose=?""",
        (token_digest(token), int(time()), purpose)).fetchone()


def same_token(candidate, expected):
    return isinstance(candidate, str) and secrets.compare_digest(candidate.encode(), expected.encode())


def session_watermark(config_hash, username):
    # Rotating the configured credentials also revokes existing login sessions.
    return token_digest(username + "\x00" + config_hash)


def login_configuration():
    username = os.environ.get("ADMIN_ID")
    encoded = os.environ.get("SENSELOOP_ADMIN_PASSWORD_HASH", "")
    try:
        salt_hex, expected = encoded.split("$")
        salt = bytes.fromhex(salt_hex)
        expires = int(os.environ.get("SENSELOOP_ADMIN_SESSION_SECONDS", "28800"))
        if not username or len(salt) < 16 or len(bytes.fromhex(expected)) != 32 or not 1 <= expires <= 86_400:
            raise ValueError
    except ValueError:
        raise AdminError(503, "SERVER_NOT_CONFIGURED", "관리자 인증 설정을 확인하세요.") from None
    return username, salt, expected.lower(), expires, session_watermark(encoded, username)


async def form_fields(request: Request):
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/x-www-form-urlencoded":
        raise AdminError(422, "VALIDATION_ERROR", "요청 양식 형식을 확인하세요.")
    data = bytearray()
    try:
        async for part in request.stream():
            data.extend(part)
            if len(data) > 8192:
                raise ValueError
        fields = parse_qs(data.decode(), keep_blank_values=True, max_num_fields=8, errors="strict")
        if any(len(values) != 1 for values in fields.values()):
            raise ValueError
    except (ValueError, UnicodeError):
        raise AdminError(422, "VALIDATION_ERROR", "요청 양식 형식을 확인하세요.") from None
    return {name: values[0] for name, values in fields.items()}


def render_login(csrf, invalid=False):
    message = '<p role="alert">아이디 또는 비밀번호를 확인하세요.</p>' if invalid else ""
    return HTMLResponse(
        f"""<!doctype html><html lang="ko"><meta charset="utf-8"><title>SenseLoop 관리자 로그인</title>
        <h1>SenseLoop 관리자 로그인</h1>{message}
        <form action="/admin/login" method="post">
        <label>아이디 <input name="username" autocomplete="username" required></label>
        <label>비밀번호 <input type="password" name="password" autocomplete="current-password" required></label>
        <input type="hidden" name="csrfToken" value="{escape(csrf, quote=True)}">
        <button type="submit">로그인</button></form></html>""",
        status_code=401 if invalid else 200,
        headers=PRIVATE_HEADERS,
    )


def authenticated_session(database_path, request):
    if not request.cookies.get(SESSION_COOKIE) or not database_path().is_file():
        raise AdminError(401, "AUTH_REQUIRED", "관리자 로그인이 필요합니다.")
    with closing(sqlite3.connect(database_path())) as db:
        admin = get_token(db, request, SESSION_COOKIE, "session")
    if admin is None:
        raise AdminError(401, "AUTH_REQUIRED", "관리자 로그인이 필요합니다.")
    if not same_token(admin[1], login_configuration()[-1]):
        raise AdminError(403, "FORBIDDEN", "관리자 자격을 확인하세요.")
    return admin


def wants_html(request):
    accept = request.headers.get("Accept", "")
    return "text/html" in accept and "application/json" not in accept


def register_auth_routes(router, database_path):
    def connect():
        return sqlite3.connect(database_path())

    def require_session(request: Request):
        try:
            return authenticated_session(database_path, request)
        except AdminError as exc:
            if exc.response.status_code == 401 and wants_html(request):
                exc.response = RedirectResponse("/admin/login", status_code=303, headers=PRIVATE_HEADERS)
            raise

    def require_csrf(request: Request, admin=Depends(require_session)):
        if not same_token(request.headers.get("X-CSRF-Token"), admin[0]):
            raise AdminError(403, "CSRF_INVALID", "요청 확인 토큰이 올바르지 않습니다.")
        return admin

    @router.get("/admin/login", response_class=HTMLResponse)
    def login_form(request: Request):
        _, _, _, _, actor = login_configuration()
        with closing(connect()) as db, db:
            tokens_table(db)
            admin = get_token(db, request, SESSION_COOKIE, "session")
            if admin and same_token(admin[1], actor):
                return RedirectResponse("/admin/sensors", status_code=303, headers=PRIVATE_HEADERS)
            token, csrf = create_token(db, "login", PREAUTH_SECONDS)
        response = render_login(csrf)
        response.set_cookie(PREAUTH_COOKIE, token, max_age=PREAUTH_SECONDS, **COOKIE_ATTRIBUTES)
        return response

    @router.post("/admin/login")
    def login(request: Request, fields=Depends(form_fields)):
        if any(not fields.get(field) for field in ("username", "password", "csrfToken")):
            raise AdminError(422, "VALIDATION_ERROR", "필수 로그인 항목을 입력하세요.")
        username, salt, expected, expires, actor = login_configuration()
        if not request.cookies.get(PREAUTH_COOKIE) or not database_path().is_file():
            raise AdminError(403, "CSRF_INVALID", "로그인 화면을 다시 열어 주세요.")
        with closing(connect()) as db, db:
            preauth = get_token(db, request, PREAUTH_COOKIE, "login")
            if not preauth or not same_token(fields["csrfToken"], preauth[0]):
                raise AdminError(403, "CSRF_INVALID", "로그인 화면을 다시 열어 주세요.")
            password_valid = same_token(hash_password(fields["password"], salt), expected)
            if not (same_token(fields["username"], username) and password_valid):
                return render_login(preauth[0], invalid=True)
            consumed = db.execute(
                "DELETE FROM admin_auth_tokens WHERE token_hash=? AND expires_at>?",
                (preauth[2], int(time())),
            ).rowcount
            if not consumed:
                raise AdminError(403, "CSRF_INVALID", "로그인 화면을 다시 열어 주세요.")
            old = request.cookies.get(SESSION_COOKIE)
            if old:
                db.execute("DELETE FROM admin_auth_tokens WHERE token_hash=? AND purpose='session'",
                           (token_digest(old),))
            token, _ = create_token(db, "session", expires, actor)
        response = RedirectResponse("/admin/sensors", status_code=303, headers=PRIVATE_HEADERS)
        response.set_cookie(SESSION_COOKIE, token, max_age=expires, **COOKIE_ATTRIBUTES)
        response.delete_cookie(PREAUTH_COOKIE, **COOKIE_ATTRIBUTES)
        return response

    @router.post("/admin/logout")
    def logout(fields=Depends(form_fields), admin=Depends(require_session)):
        if not same_token(fields.get("csrfToken"), admin[0]):
            raise AdminError(403, "CSRF_INVALID", "요청 확인 토큰이 올바르지 않습니다.")
        with closing(connect()) as db, db:
            db.execute("DELETE FROM admin_auth_tokens WHERE token_hash=?", (admin[2],))
        response = RedirectResponse("/admin/login", status_code=303, headers=PRIVATE_HEADERS)
        response.delete_cookie(SESSION_COOKIE, **COOKIE_ATTRIBUTES)
        return response

    return require_session, require_csrf
