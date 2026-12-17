import asyncio
import secrets
import time
from collections import deque

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app import database as db
from app.routers.views import templates
from app.security import COOKIE, SESSION_SECONDS, digest, password_hash

router = APIRouter()

attempts = deque()


def login_page(request, error="", status=200):
    return templates.TemplateResponse(
        request,
        "access.html",
        {"login": True, "configured": bool(db.admin()), "error": error},
        status_code=status,
    )


@router.get("/login")
def login_form(request: Request):
    return login_page(request)


@router.post("/login")
async def login(request: Request, password: str = Form()):
    now = time.monotonic()
    while attempts and attempts[0] <= now - 60:
        attempts.popleft()
    if len(attempts) >= 5:
        return login_page(request, "Повторите попытку через минуту", 429)
    attempts.append(now)
    rows = db.admin()
    if not rows or len(password) > 256:
        return login_page(request, "Вход отклонён", 401)
    salt, verifier = rows[0]
    candidate = await asyncio.to_thread(password_hash, password, salt)
    if not secrets.compare_digest(candidate, verifier):
        return login_page(request, "Неверный пароль", 401)
    attempts.clear()
    token = secrets.token_urlsafe(32)
    db.create_session(digest(token), int(time.time()) + SESSION_SECONDS, verifier)
    response = RedirectResponse("/", 303)
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
    )
    return response


@router.post("/logout")
def logout(request: Request):
    db.delete_session(digest(request.cookies[COOKIE]))
    response = RedirectResponse("/login", 303)
    response.delete_cookie(COOKIE)
    return response
