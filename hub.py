import asyncio
import os
import sqlite3
import time
import journal
from contextlib import asynccontextmanager, closing

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

from demo import catalog, payments

BASE = "http://127.0.0.1:" + os.getenv("HUB_PORT", "8000")
DB = os.getenv("HUB_DB", "hub.sqlite")
DEMOS = {"catalog": BASE + "/catalog/mcp", "payments": BASE + "/payments/mcp"}
ALLOWED = set(DEMOS.values()) | set(os.getenv("HUB_URLS", "").split())
server = Server("mcp-hub")
manager = StreamableHTTPSessionManager(server, stateless=True, json_response=True)
templates = Jinja2Templates(directory="templates")


def sql(statement, args=()):
    with closing(sqlite3.connect(DB)) as db, db:
        return db.execute(statement, args).fetchall()


@asynccontextmanager
async def lifespan(app):
    sql("CREATE TABLE IF NOT EXISTS servers(name TEXT PRIMARY KEY, url TEXT UNIQUE, enabled INTEGER)")
    journal.setup(sql)
    for name, url in DEMOS.items():
        sql("INSERT OR IGNORE INTO servers VALUES (?, ?, ?)", (name, url, name == "catalog"))
    async with manager.run(), catalog.session_manager.run(), payments.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/catalog", catalog.streamable_http_app())
app.mount("/payments", payments.streamable_http_app())


class Endpoint:
    async def __call__(self, scope, receive, send):
        await manager.handle_request(scope, receive, send)


app.router.routes.append(Route("/mcp", Endpoint()))


@app.middleware("http")
async def check_origin(request: Request, call_next):
    from fastapi.responses import Response

    if request.headers.get("origin") not in (None, str(request.base_url).rstrip("/")):
        return Response(status_code=403)
    return await call_next(request)


@asynccontextmanager
async def connect(url):
    if url not in ALLOWED:
        raise ValueError("Запрещённый адрес")
    async with asyncio.timeout(6), httpx.AsyncClient(follow_redirects=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def discover(url):
    try:
        async with connect(url) as session:
            page = await session.list_tools()
            tools = page.tools
            while page.nextCursor:
                page = await session.list_tools(cursor=page.nextCursor)
                tools.extend(page.tools)
            return tools
    except Exception:
        return None


@server.list_tools()
async def list_tools():
    rows = sql("SELECT name, url FROM servers WHERE enabled")
    groups = await asyncio.gather(*(discover(url) for _, url in rows))
    return [
        tool.model_copy(update={"name": f"{name}__{tool.name}"})
        for (name, _), group in zip(rows, groups)
        for tool in group or []
    ]


@server.call_tool(validate_input=False)
async def call_tool(name, arguments):
    started = time.time_ns() // 1_000_000
    start = time.perf_counter()
    connected = received = None
    prefix, _, tool = name.partition("__")
    rows = sql("SELECT url FROM servers WHERE enabled AND name=?", (prefix,))
    status = "disabled"
    message = "Инструмент недоступен"
    if rows and tool:
        try:
            async with connect(rows[0][0]) as session:
                connected = journal.elapsed(start)
                result = await session.call_tool(tool, arguments)
                received = journal.elapsed(start)
            status = "tool_error" if result.isError else "ok"
        except Exception:
            status = "connection_error"
            message = "Ошибка соединения с MCP-сервером"
    if status in ("disabled", "connection_error"):
        result = types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])
    await asyncio.to_thread(journal.record, sql, name, arguments, result, started,
                            journal.elapsed(start), connected, received, status)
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
    rows = sql("SELECT * FROM servers ORDER BY name")
    groups = await asyncio.gather(*(discover(url) for _, url, enabled in rows if enabled))
    active = iter(groups)
    servers = [(name, url, enabled, next(active) if enabled else []) for name, url, enabled in rows]
    return templates.TemplateResponse(request, "index.html", {
        "servers": servers, "endpoint": BASE + "/mcp", "error": error,
        "available": sorted(ALLOWED.difference(row[1] for row in rows)),
    })


@app.post("/add")
async def add(name: str = Form(pattern="^[a-z][a-z0-9-]{0,23}$"), url: str = Form()):
    if url not in ALLOWED or await discover(url) is None:
        return RedirectResponse("/?error=connection", 303)
    try:
        sql("INSERT INTO servers VALUES (?, ?, 1)", (name, url))
    except sqlite3.IntegrityError:
        return RedirectResponse("/?error=duplicate", 303)
    return RedirectResponse("/", 303)


@app.post("/servers/{name}/{enabled}")
async def switch(name: str, enabled: bool):
    sql("UPDATE servers SET enabled=? WHERE name=?", (enabled, name))
    return RedirectResponse("/", 303)
