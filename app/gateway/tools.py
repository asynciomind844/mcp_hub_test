import asyncio
import os
import time
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server

from app import database as db
from app import journal, security
from app.gateway import upstream
from app.gateway.connections import HubSessions

BASE = "http://127.0.0.1:" + os.getenv("HUB_PORT", "8000")
DEMOS = {"catalog": BASE + "/catalog/mcp", "payments": BASE + "/payments/mcp"}

STDIO = upstream.stdio_profiles()
server = Server("mcp-hub")
manager = HubSessions(server)


@asynccontextmanager
async def connect(url, credential=None):
    if url.startswith("stdio://"):
        profile = STDIO.get(url.removeprefix("stdio://"))
        if profile is None or credential is not None:
            raise ValueError("Недоступный профиль STDIO")
        async with (
            stdio_client(profile) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session
        return
    if url not in DEMOS.values() and not upstream.allowed(url):
        raise ValueError("Запрещённый адрес")
    internal = url.partition("?")[0] in DEMOS.values()
    if internal and credential:
        raise ValueError("Демосервер использует внутренний ключ")
    headers = (
        {"Authorization": security.INTERNAL} if internal else upstream.headers(url, credential)
    )
    async with (
        httpx.AsyncClient(
            follow_redirects=False, headers=headers, trust_env=not internal
        ) as client,
        streamable_http_client(url, http_client=client) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


async def discover(url, credential=None, *, sid=None, name=None):
    transport = (
        manager.connection(sid, name, lambda: connect(url, credential))
        if sid
        else connect(url, credential)
    )
    try:
        async with asyncio.timeout(30 if url.startswith("stdio://") else 6), transport as session:
            page = await session.list_tools()
            tools = page.tools
            while page.nextCursor:
                page = await session.list_tools(cursor=page.nextCursor)
                tools.extend(page.tools)
            return tools
    except Exception:  # noqa: BLE001 - isolate failures from independent MCP transports
        return None


async def inventory(allowed=None, sid=None):
    rows = db.enabled_servers()
    if allowed is not None:
        prefixes = {tool.partition("__")[0] for tool in allowed}
        rows = [row for row in rows if row[0] in prefixes]
    groups = await asyncio.gather(
        *(discover(url, key, sid=sid, name=name) for name, url, key in rows)
    )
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


@server.call_tool(validate_input=False)
async def call_tool(name, arguments):
    started = time.time_ns() // 1_000_000
    start = time.perf_counter()
    connected = received = None
    prefix, _, tool = name.partition("__")
    rows = db.server(prefix, enabled_only=True)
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
            async with (
                asyncio.timeout(30),
                manager.connection(sid, prefix, lambda: connect(*rows[0])) as session,
            ):
                connected = journal.elapsed(start)
                result = await session.call_tool(tool, arguments)
                received = journal.elapsed(start)
            status = "tool_error" if result.isError else "ok"
        except Exception:  # noqa: BLE001 - isolate failures from independent MCP transports
            status = "connection_error"
            message = "Ошибка соединения с MCP-сервером"
    if status in ("disabled", "connection_error", "forbidden"):
        result = types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text=message)]
        )
    session_id = request.headers.get("mcp-session-id")
    session_tag = security.digest(session_id)[:16] if session_id else None
    await asyncio.to_thread(
        journal.record,
        name,
        arguments,
        result,
        started,
        journal.elapsed(start),
        connected,
        received,
        status,
        request.state.agent,
        session_tag,
    )
    return result
