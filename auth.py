import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from getpass import getpass

from fastapi import Form, Request, HTTPException
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from fastapi.responses import RedirectResponse, Response

DB = os.getenv("HUB_DB", "hub.sqlite")
COOKIE = "hub_session"
SESSION_SECONDS = 12 * 3600
INTERNAL = "Bearer " + secrets.token_urlsafe(32)


def sql(statement, args=()):
    with closing(sqlite3.connect(DB)) as db, db:
        return db.execute(statement, args).fetchall()


def setup():
    sql("CREATE TABLE IF NOT EXISTS admin(id INTEGER PRIMARY KEY, salt BLOB, verifier BLOB)")
    sql("CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, expires INTEGER, verifier BLOB)")
    sql("""CREATE TABLE IF NOT EXISTS api_keys(
        id INTEGER PRIMARY KEY, name TEXT, digest TEXT UNIQUE, suffix TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP, revoked TEXT
    )""")
    if "tools" not in {row[1] for row in sql("PRAGMA table_info(api_keys)")}:
        sql("ALTER TABLE api_keys ADD COLUMN tools TEXT")


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=67108864)


def set_password(password):
    if not 12 <= len(password) <= 256:
        raise ValueError("Пароль должен содержать от 12 до 256 символов")
    setup()
    salt = secrets.token_bytes(16)
    sql("INSERT OR REPLACE INTO admin VALUES (1, ?, ?)", (salt, password_hash(password, salt)))
    sql("DELETE FROM sessions")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def authenticated(request):
    token = request.cookies.get(COOKIE)
    return token and sql("""SELECT 1 FROM sessions JOIN admin USING(verifier)
                            WHERE digest=? AND expires>?""", (digest(token), time.time()))


def authorize_mcp(request):
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and key.startswith("hub_"):
        rows = sql("SELECT id, name, tools FROM api_keys WHERE digest=? AND revoked IS NULL", (digest(key),))
        if rows:
            key_id, name, tools = rows[0]
            request.state.agent = f"{name} (#{key_id})"
            request.state.tools = None if tools is None else set(json.loads(tools))
            request.scope["user"] = AuthenticatedUser(
                AccessToken(token=key, client_id=str(key_id), scopes=[])
            )
            return True
    return False


async def guard(request: Request, call_next):
    path = request.scope["path"]
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        return Response(status_code=403)
    if path == "/mcp":
        if not authorize_mcp(request):
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    elif path.startswith(("/catalog/", "/payments/")):
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), INTERNAL.encode()):
            return Response(status_code=403)
    else:
        if request.method != "GET" and not origin:
            return Response(status_code=403)
        if path != "/login" and not authenticated(request):
            if request.method == "GET" and not path.startswith("/api/"):
                return RedirectResponse("/login", 303)
            return Response(status_code=401)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def install(app, templates, manager):
    app.middleware("http")(guard)
    attempts = deque()

    def login_page(request, error="", status=200):
        return templates.TemplateResponse(request, "access.html", {
            "login": True, "configured": bool(sql("SELECT 1 FROM admin")), "error": error
        }, status_code=status)

    @app.get("/login")
    def login_form(request: Request):
        return login_page(request)

    @app.post("/login")
    async def login(request: Request, password: str = Form()):
        now = time.monotonic()
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 5:
            return login_page(request, "Повторите попытку через минуту", 429)
        attempts.append(now)
        rows = sql("SELECT salt, verifier FROM admin WHERE id=1")
        if not rows or len(password) > 256:
            return login_page(request, "Вход отклонён", 401)
        salt, verifier = rows[0]
        candidate = await asyncio.to_thread(password_hash, password, salt)
        if not secrets.compare_digest(candidate, verifier):
            return login_page(request, "Неверный пароль", 401)
        attempts.clear()
        token = secrets.token_urlsafe(32)
        sql("DELETE FROM sessions WHERE expires<=?", (time.time(),))
        sql("INSERT INTO sessions VALUES (?,?,?)", (digest(token), int(time.time()) + SESSION_SECONDS, verifier))
        response = RedirectResponse("/", 303)
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.post("/logout")
    def logout(request: Request):
        sql("DELETE FROM sessions WHERE digest=?", (digest(request.cookies[COOKIE]),))
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response

    def key_page(request, token=None, error=""):
        rows = sql("SELECT id,name,suffix,created,revoked,json_array_length(tools) FROM api_keys ORDER BY id DESC")
        return templates.TemplateResponse(request, "access.html", {
            "sessions": [(owner, tag) for _, owner, tag in manager.active()],
            "entries": rows, "token": token, "error": error
        })

    @app.get("/keys")
    async def keys(request: Request):
        return key_page(request)

    @app.post("/keys")
    async def create(request: Request, name: str = Form(""), full: bool = Form(False)):
        name = name.strip()
        if not 1 <= len(name) <= 60:
            return key_page(request, error="Укажите имя длиной до 60 символов")
        token = "hub_" + secrets.token_urlsafe(32)
        sql("INSERT INTO api_keys(name,digest,suffix,tools) VALUES (?,?,?,?)",
            (name, digest(token), token[-6:], None if full else "[]"))
        return key_page(request, token)

    @app.post("/keys/{key_id}/access")
    def update_access(key_id: int, full: bool = Form(False), tools: list[str] = Form(default=[])):
        permissions = None if full else json.dumps(sorted(set(tools)))
        updated = sql("UPDATE api_keys SET tools=? WHERE id=? AND revoked IS NULL RETURNING id",
                      (permissions, key_id))
        if not updated:
            raise HTTPException(404)
        return RedirectResponse("/keys", 303)

    @app.post("/sessions/{tag}/close")
    async def close_session(tag: str):
        await manager.end(tag=tag)
        return RedirectResponse("/keys", 303)

    @app.post("/keys/{key_id}/revoke")
    async def revoke(key_id: int):
        sql("UPDATE api_keys SET revoked=CURRENT_TIMESTAMP WHERE id=? AND revoked IS NULL", (key_id,))
        await manager.end(key_id=key_id)
        return RedirectResponse("/keys", 303)


if __name__ == "__main__":
    password = getpass("Новый пароль администратора (12–256 символов): ")
    if password != getpass("Повторите пароль: "):
        raise SystemExit("Пароли не совпадают")
    try:
        set_password(password)
    except ValueError as exc:
        raise SystemExit(str(exc))
    print("Пароль сохранён. Предыдущие сессии завершены.")
