import hashlib
import json
import secrets

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from app import database as db

COOKIE = "hub_session"
SESSION_SECONDS = 12 * 3600
INTERNAL = "Bearer " + secrets.token_urlsafe(32)


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=67108864)


def set_password(password):
    if not 12 <= len(password) <= 256:
        raise ValueError("Пароль должен содержать от 12 до 256 символов")
    db.setup_auth()
    salt = secrets.token_bytes(16)
    db.replace_admin(salt, password_hash(password, salt))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def authenticated(request):
    token = request.cookies.get(COOKIE)
    return token and db.session_valid(digest(token))


def authorize_mcp(request):
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and key.startswith("hub_"):
        rows = db.find_key(digest(key))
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
        if not secrets.compare_digest(
            request.headers.get("authorization", "").encode(), INTERNAL.encode()
        ):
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
