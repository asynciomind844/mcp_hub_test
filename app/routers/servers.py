import asyncio
import os

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app import database as db
from app.gateway import upstream
from app.gateway.tools import DEMOS, STDIO, discover, manager
from app.routers.views import templates

router = APIRouter()


@router.get("/")
async def dashboard(request: Request, error: str = ""):
    rows = db.list_servers()
    groups = await asyncio.gather(*(discover(url, key) for _, url, enabled, key in rows if enabled))
    active = iter(groups)
    servers = [
        (name, url, enabled, next(active) if enabled else [], bool(key))
        for name, url, enabled, key in rows
    ]
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "servers": servers,
            "endpoint": str(request.base_url) + "mcp",
            "error": error,
            "available": os.getenv("HUB_URLS", "").split(),
            "restricted": "HUB_URLS" in os.environ,
            "demos": DEMOS,
            "profiles": sorted(STDIO),
        },
    )


@router.post("/add")
async def add(
    name: str = Form(pattern="^[a-z][a-z0-9-]{0,23}$"),
    url: str = Form(""),
    transport: str = Form("http"),
    profile: str = Form(""),
    mode: str = Form("none"),
    api_key: str = Form(""),
    edit: bool = Form(False),
):
    url = url.strip()
    if name in DEMOS:
        return RedirectResponse("/?error=address", 303)
    if transport == "stdio":
        if profile not in STDIO or mode != "none" or api_key or url:
            return RedirectResponse("/?error=profile", 303)
        url = "stdio://" + profile
    elif transport != "http" or not upstream.allowed(url):
        return RedirectResponse("/?error=address", 303)
    if edit:
        previous = db.server(name)
        if not previous:
            return RedirectResponse("/?error=address", 303)
    if mode == "keep":
        if not edit or previous[0][0] != url or api_key:
            return RedirectResponse("/?error=key", 303)
        credential = previous[0][1]
    else:
        try:
            credential = upstream.seal(url, mode, api_key.strip())
        except (OSError, ValueError):
            return RedirectResponse("/?error=key", 303)
    if await discover(url, credential) is None:
        error = "launch" if transport == "stdio" else "connection"
        return RedirectResponse("/?error=" + error, 303)
    try:
        if edit:
            updated = db.update_server(name, url, credential, previous[0])
            if not updated:
                return RedirectResponse("/?error=conflict", 303)
            await manager.disconnect(name=name)
        else:
            db.add_server(name, url, credential)
    except db.IntegrityError:
        return RedirectResponse("/?error=duplicate", 303)
    return RedirectResponse("/", 303)


@router.post("/servers/{name}/{enabled}")
async def switch(name: str, enabled: bool):
    db.set_enabled(name, enabled)
    if not enabled:
        await manager.disconnect(name=name)
    return RedirectResponse("/", 303)
