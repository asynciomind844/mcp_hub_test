import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app import database as db
from app.gateway.tools import inventory, manager
from app.routers.views import templates
from app.security import digest

router = APIRouter()


def key_page(request, token=None, error=""):
    rows = db.list_keys()
    return templates.TemplateResponse(
        request,
        "access.html",
        {
            "sessions": [(owner, tag) for _, owner, tag in manager.active()],
            "entries": rows,
            "token": token,
            "error": error,
        },
    )


@router.get("/keys")
async def keys(request: Request):
    return key_page(request)


@router.post("/keys")
async def create(request: Request, name: str = Form(""), full: bool = Form(False)):
    name = name.strip()
    if not 1 <= len(name) <= 60:
        return key_page(request, error="Укажите имя длиной до 60 символов")
    token = "hub_" + secrets.token_urlsafe(32)
    db.create_key(name, digest(token), token[-6:], None if full else "[]")
    return key_page(request, token)


@router.post("/keys/{key_id}/access")
def update_access(
    key_id: int, full: bool = Form(False), tools: Annotated[list[str] | None, Form()] = None
):
    permissions = None if full else json.dumps(sorted(set(tools or [])))
    updated = db.update_access(key_id, permissions)
    if not updated:
        raise HTTPException(404)
    return RedirectResponse("/keys", 303)


@router.post("/sessions/{tag}/close")
async def close_session(tag: str):
    await manager.end(tag=tag)
    return RedirectResponse("/keys", 303)


@router.post("/keys/{key_id}/revoke")
async def revoke(key_id: int):
    db.revoke(key_id)
    await manager.end(key_id=key_id)
    return RedirectResponse("/keys", 303)


@router.get("/keys/{key_id}/access")
async def access(request: Request, key_id: int):
    rows = db.key_access(key_id)
    if not rows:
        raise HTTPException(404)
    name, saved = rows[0]
    selected = set(json.loads(saved)) if saved is not None else set()
    tools = {tool.name: tool.description for tool in await inventory()}
    for missing in selected.difference(tools):
        tools[missing] = "Сейчас недоступен"
    return templates.TemplateResponse(
        request,
        "access.html",
        {
            "editing": True,
            "name": name,
            "key_id": key_id,
            "tools": tools,
            "full": saved is None,
            "selected": selected,
        },
    )
