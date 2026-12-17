import asyncio
import json
import os
import sqlite3
import time

from contextlib import asynccontextmanager, closing

import httpx
from fastapi import FastAPI, Form, Request, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from mcp import ClientSession, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from connections import HubSessions
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

import auth
import journal
import upstream
from auth import DB, sql
from demo import catalog, payments

BASE = "http://127.0.0.1:" + os.getenv("HUB_PORT", "8000")
DEMOS = {"catalog": BASE + "/catalog/mcp", "payments": BASE + "/payments/mcp"}

STDIO = upstream.stdio_profiles()
server = Server("mcp-hub")
manager = HubSessions(server)
templates = Jinja2Templates(directory="templates")


@asynccontextmanager
async def lifespan(app):
    sql("CREATE TABLE IF NOT EXISTS servers(name TEXT PRIMARY KEY, url TEXT UNIQUE, enabled INTEGER)")
    upstream.setup()
    auth.setup()
    journal.setup(sql)
    for name, url in DEMOS.items():
        sql("INSERT OR IGNORE INTO servers(name,url,enabled) VALUES (?, ?, ?)", (name, url, name == "catalog"))
    async with manager.run(), catalog.session_manager.run(), payments.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
auth.install(app, templates, manager)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.getenv("HUB_HOSTS", "localhost,127.0.0.1").split(","))
app.mount("/catalog", catalog.streamable_http_app())
app.mount("/payments", payments.streamable_http_app())


class Endpoint:
    async def __call__(self, scope, receive, send):
        await manager.handle_request(scope, receive, send)


app.router.routes.append(Route("/mcp", Endpoint()))


@asynccontextmanager
async def connect(url, credential=None):
    if url.startswith("stdio://"):
        profile = STDIO.get(url.removeprefix("stdio://"))
        if profile is None or credential is not None:
            raise ValueError("Недоступный профиль STDIO")
        async with stdio_client(profile) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return
    if url not in DEMOS.values() and not upstream.allowed(url):
        raise ValueError("Запрещённый адрес")
    internal = url.partition("?")[0] in DEMOS.values()
    if internal and credential:
        raise ValueError("Демосервер использует внутренний ключ")
    headers = {"Authorization": auth.INTERNAL} if internal else upstream.headers(url, credential)
    async with httpx.AsyncClient(
        follow_redirects=False, headers=headers, trust_env=not internal
    ) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def discover(url, credential=None, *, sid=None, name=None):
    transport = (manager.connection(sid, name, lambda: connect(url, credential))
                 if sid else connect(url, credential))
    try:
        async with asyncio.timeout(30 if url.startswith("stdio://") else 6), transport as session:
            page = await session.list_tools()
            tools = page.tools
            while page.nextCursor:
                page = await session.list_tools(cursor=page.nextCursor)
                tools.extend(page.tools)
            return tools
    except Exception:
        return None


async def inventory(allowed=None, sid=None):
    rows = sql("SELECT name, url, credential FROM servers WHERE enabled")
    if allowed is not None:
        prefixes = {tool.partition("__")[0] for tool in allowed}
        rows = [row for row in rows if row[0] in prefixes]
    groups = await asyncio.gather(*(discover(url, key, sid=sid, name=name) for name, url, key in rows))
    return [
        tool.model_copy(update={"name": f"{name}__{tool.name}"})
        for (name, _, _), group in zip(rows, groups)
        for tool in group or []
        if allowed is None or f"{name}__{tool.name}" in allowed
    ]


@server.list_tools()
async def list_tools():
    request = server.request_context.request
    return await inventory(request.state.tools, request.headers.get("mcp-session-id"))


@app.get("/keys/{key_id}/access")
async def access(request: Request, key_id: int):
    rows = sql("SELECT name, tools FROM api_keys WHERE id=? AND revoked IS NULL", (key_id,))
    if not rows:
        raise HTTPException(404)
    name, saved = rows[0]
    selected = set(json.loads(saved)) if saved is not None else set()
    tools = {tool.name: tool.description for tool in await inventory()}
    for missing in selected.difference(tools):
        tools[missing] = "Сейчас недоступен"
    return templates.TemplateResponse(request, "access.html", {
        "editing": True, "name": name, "key_id": key_id, "tools": tools,
        "full": saved is None, "selected": selected,
    })


@server.call_tool(validate_input=False)
async def call_tool(name, arguments):
    started = time.time_ns() // 1_000_000
    start = time.perf_counter()
    connected = received = None
    prefix, _, tool = name.partition("__")
    rows = sql("SELECT url,credential FROM servers WHERE enabled AND name=?", (prefix,))
    status = "disabled"
    message = "Инструмент недоступен"
    request = server.request_context.request
    allowed = request.state.tools
    if allowed is not None and name not in allowed:
        status = "forbidden"
        message = "У агента нет доступа к инструменту"
    elif rows and tool:
        try:
            sid = request.headers.get("mcp-session-id")
            async with asyncio.timeout(30), manager.connection(
                sid, prefix, lambda: connect(*rows[0])
            ) as session:
                connected = journal.elapsed(start)
                result = await session.call_tool(tool, arguments)
                received = journal.elapsed(start)
            status = "tool_error" if result.isError else "ok"
        except Exception:
            status = "connection_error"
            message = "Ошибка соединения с MCP-сервером"
    if status in ("disabled", "connection_error", "forbidden"):
        result = types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])
    session_id = request.headers.get("mcp-session-id")
    session_tag = auth.digest(session_id)[:16] if session_id else None
    await asyncio.to_thread(journal.record, sql, name, arguments, result, started,
                            journal.elapsed(start), connected, received, status, request.state.agent, session_tag)
    return result


@app.get("/analytics")
async def analytics(request: Request):
    return templates.TemplateResponse(request, "analytics.html")


@app.get("/api/calls")
def calls():
    with closing(sqlite3.connect(DB)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM calls ORDER BY started DESC, rowid DESC LIMIT 5001").fetchall()
        return {"calls": [dict(row) for row in rows[:5000]], "limited": len(rows) > 5000}


@app.get("/")
async def dashboard(request: Request, error: str = ""):
    rows = sql("SELECT name,url,enabled,credential FROM servers ORDER BY name")
    groups = await asyncio.gather(*(discover(url, key) for _, url, enabled, key in rows if enabled))
    active = iter(groups)
    servers = [(name, url, enabled, next(active) if enabled else [], bool(key))
               for name, url, enabled, key in rows]
    return templates.TemplateResponse(request, "index.html", {
        "servers": servers, "endpoint": str(request.base_url) + "mcp", "error": error,
        "available": os.getenv("HUB_URLS", "").split(), "restricted": "HUB_URLS" in os.environ,
        "demos": DEMOS, "profiles": sorted(STDIO),
    })


@app.post("/add")
async def add(name: str = Form(pattern="^[a-z][a-z0-9-]{0,23}$"), url: str = Form(""),
              transport: str = Form("http"), profile: str = Form(""),
              mode: str = Form("none"), api_key: str = Form(""), edit: bool = Form(False)):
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
        previous = sql("SELECT url,credential FROM servers WHERE name=?", (name,))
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
            updated = sql("""UPDATE servers SET url=?,credential=?
                             WHERE name=? AND url=? AND credential IS ? RETURNING name""",
                          (url, credential, name, *previous[0]))
            if not updated:
                return RedirectResponse("/?error=conflict", 303)
            await manager.disconnect(name=name)
        else:
            sql("INSERT INTO servers(name,url,enabled,credential) VALUES (?, ?, 1, ?)",
                (name, url, credential))
    except sqlite3.IntegrityError:
        return RedirectResponse("/?error=duplicate", 303)
    return RedirectResponse("/", 303)


@app.post("/servers/{name}/{enabled}")
async def switch(name: str, enabled: bool):
    sql("UPDATE servers SET enabled=? WHERE name=?", (enabled, name))
    if not enabled:
        await manager.disconnect(name=name)
    return RedirectResponse("/", 303)
