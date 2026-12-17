import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def test_hub(tmp_path, monkeypatch):
    from app import database as db
    from app import security

    monkeypatch.setattr(db, "DB", str(tmp_path / "test.sqlite"))
    password = secrets.token_urlsafe(24)
    security.set_password(password)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    base = "http://127.0.0.1:" + port
    script = tmp_path / "process server.py"
    script.write_text("""import os
from mcp.server.fastmcp import FastMCP

app = FastMCP("process")

@app.tool()
def identify() -> str:
    return str(os.getpid())

app.run(transport="stdio")
""")
    env = dict(
        os.environ,
        HUB_PORT=port,
        HUB_STDIO=json.dumps({"process": [sys.executable, str(script)]}),
        HUB_DB=str(tmp_path / "test.sqlite"),
        HUB_URLS=base + "/catalog/mcp?copy=1",
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "hub:app", "--port", port], env=env
    )
    try:
        for _ in range(100):
            try:
                page = httpx.get(base)
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            raise AssertionError("Startup failed")
        assert page.status_code == 303
        asyncio.run(exercise(base, password))
    finally:
        process.terminate()
        process.wait(timeout=10)


async def exercise(base, password):
    async with httpx.AsyncClient(base_url=base, headers={"Origin": base}) as web:
        assert (await web.get("/api/calls")).status_code == 401
        assert (await web.post("/keys", data={"name": "agent"})).status_code == 401
        assert (await web.post("/catalog/mcp")).status_code == 403
        assert (await web.post("/login", data={"password": "wrong"})).status_code == 401
        assert (await web.post("/login", data={"password": password})).status_code == 303
        assert "catalog__search" in (await web.get("/")).text
        assert (await web.post("/mcp")).status_code == 401
        assert (
            await web.post("/keys", headers={"Origin": "https://example.com"})
        ).status_code == 403
        created = await web.post("/keys", data={"name": "shop", "full": "true"})
        key = re.search(r'id="token">([^<]+)', created.text)[1]
        assert key not in (await web.get("/keys")).text
        async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key}) as client:
            assert (await client.get(base + "/api/calls")).status_code == 401
            await exercise_agent(base, web, client)
            await two_agents(base, web, client)
            assert (await web.post("/keys/1/revoke")).status_code == 303
            assert (await client.post(base + "/mcp")).status_code == 401
        old_cookie = web.cookies["hub_session"]
        assert (await web.post("/logout")).status_code == 303
        web.cookies.set("hub_session", old_cookie)
        assert (await web.get("/api/calls")).status_code == 401


async def exercise_agent(base, web, client):
    async with (
        streamable_http_client(base + "/mcp", http_client=client) as (read, write, _),
        ClientSession(read, write) as agent,
    ):
        await agent.initialize()

        async def names():
            return {tool.name for tool in (await agent.list_tools()).tools}

        assert await names() == {"catalog__search"}
        result = await agent.call_tool("catalog__search", {"max_rub": 900})
        assert not result.isError and "mug" in str(result) and "lamp" not in str(result)
        assert (await web.post("/servers/payments/1")).status_code == 303
        assert "payments__create_invoice" in await names()
        invoice = await agent.call_tool("payments__create_invoice", {"product_id": "mug"})
        assert invoice.structuredContent["demo"] is True
        await web.post("/servers/payments/0")
        assert (await agent.call_tool("payments__create_invoice", {"product_id": "mug"})).isError
        blocked = await web.post("/add", data={"name": "bad", "url": base + "/private"})
        assert "error=address" in blocked.headers["location"]
        await web.post("/add", data={"name": "copy", "url": base + "/catalog/mcp?copy=1"})
        assert await names() == {"catalog__search", "copy__search"}
        log = (await web.get("/api/calls")).json()
        assert not log["limited"]
        denied, payment, search = log["calls"]
        assert search["agent"] == "shop (#1)"
        assert denied["status"] == "disabled"
        assert payment["tool"] == "payments__create_invoice"
        assert payment["status"] == search["status"] == "ok"
        assert 0 <= search["connected"] <= search["received"] <= search["duration"]
        assert search["request_tokens"] > 0 and search["response_tokens"] > 0
        assert search["model_input"] is None
        assert "mug" not in str(log)
        assert (await web.get("/analytics")).status_code == 200
        form = {"name": "local", "transport": "stdio", "profile": "unknown"}
        assert "error=profile" in (await web.post("/add", data=form)).headers["location"]
        form["profile"] = "process"
        assert (await web.post("/add", data=form)).headers["location"] == "/"
        assert "local__identify" in await names()
        result = await agent.call_tool("local__identify", {})
        assert not result.isError
        pid = int(result.content[0].text)
        again = await agent.call_tool("local__identify", {})
        assert int(again.content[0].text) == pid
        latest = (await web.get("/api/calls")).json()["calls"][0]
        assert latest["tool"] == "local__identify" and latest["status"] == "ok"
        await web.post("/servers/local/0")
        if sys.platform == "linux":
            assert not os.path.exists(f"/proc/{pid}")
        assert "local__identify" not in await names()
        assert (await agent.call_tool("local__identify", {})).isError


def test_usage_metadata(monkeypatch):
    from mcp.types import CallToolResult

    from app import journal

    writes = []
    result = CallToolResult(
        content=[], _meta={"hub/usage": {"input_tokens": 40, "output_tokens": 8}}
    )
    monkeypatch.setattr(journal.db, "insert_call", writes.append)
    journal.record("demo__test", {"text": "приватный текст"}, result, 0, 3, 1, 2, "ok")
    assert writes[0][9:11] == (40, 8)
    assert "приватный" not in str(writes)


def test_upstream_credentials(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import hub
    from app import database as db
    from app import security
    from app.gateway import upstream

    monkeypatch.setattr(db, "DB", str(tmp_path / "hub.sqlite"))
    monkeypatch.setattr(upstream, "KEY_FILE", tmp_path / "test.key")
    monkeypatch.delenv("HUB_URLS", raising=False)
    password = secrets.token_urlsafe(24)
    security.set_password(password)
    token = secrets.token_urlsafe(32)
    url = "https://example.org/mcp"
    expected = {"Authorization": "Bearer " + token}

    async def verify(request):
        if request.url != url or any(request.headers.get(k) != v for k, v in expected.items()):
            return httpx.Response(401)
        import json

        body = json.loads(request.content)
        if "id" not in body:
            return httpx.Response(202)
        result = {
            "initialize": {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "test", "version": "1"},
                "capabilities": {"tools": {}},
            },
            "tools/list": {"tools": [{"name": "ping", "inputSchema": {"type": "object"}}]},
            "tools/call": {"content": [{"type": "text", "text": "pong"}]},
        }[body["method"]]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(verify), **kw)
    )
    with TestClient(
        hub.app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost"},
        follow_redirects=False,
    ) as web:
        web.post("/login", data={"password": password})
        db.sql("UPDATE servers SET enabled=0")
        form = {"name": "remote", "url": url, "mode": "bearer", "api_key": token}
        assert web.post("/add", data=form).headers["location"] == "/"
        page = web.get("/").text
        assert "remote__ping" in page and token not in page
        stored = db.sql("SELECT credential FROM servers WHERE name='remote'")[0][0]
        assert token.encode() not in stored
        assert (
            "error=key"
            in web.post(
                "/add", data={"name": "remote", "edit": True, "mode": "keep", "url": url + "/new"}
            ).headers["location"]
        )
        form.update(edit=True, mode="api_key")
        assert "error=connection" in web.post("/add", data=form).headers["location"]
        assert "remote__ping" in web.get("/").text
        expected = {"X-API-Key": token}
        assert web.post("/add", data=form).headers["location"] == "/"
        assert "remote__ping" in web.get("/").text
        created = web.post("/keys", data={"name": "bot", "full": "true"})
        agent_key = re.search(r'id="token">([^<]+)', created.text)[1]
        headers = {
            "Authorization": "Bearer " + agent_key,
            "Accept": "application/json, text/event-stream",
        }
        init = web.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        headers["Mcp-Session-Id"] = init.headers["Mcp-Session-Id"]
        web.post(
            "/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        response = web.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "remote__ping", "arguments": {}},
            },
        )
        assert "pong" in response.text
        assert token not in response.text
        assert token not in web.get("/api/calls").text


async def two_agents(base, web, first):
    created = await web.post("/keys", data={"name": "reader"})
    key = re.search(r'id="token">([^<]+)', created.text)[1]
    await web.post("/servers/payments/1")
    async with (
        httpx.AsyncClient(headers={"Authorization": "Bearer " + key}) as second,
        streamable_http_client(base + "/mcp", http_client=first) as (r1, w1, id1),
        streamable_http_client(base + "/mcp", http_client=second) as (r2, w2, id2),
        ClientSession(r1, w1) as shop,
        ClientSession(r2, w2) as reader,
    ):
        await asyncio.gather(shop.initialize(), reader.initialize())
        assert id1() and id2() and id1() != id2()
        assert (await reader.list_tools()).tools == []
        stolen = await second.delete(base + "/mcp", headers={"Mcp-Session-Id": id1()})
        assert stolen.status_code == 404
        path = "/keys/2/access"
        assert "catalog__search" in (await web.get(path)).text
        await web.post(path, data={"tools": "catalog__search"})
        assert [t.name for t in (await reader.list_tools()).tools] == ["catalog__search"]
        assert "payments__create_invoice" in {t.name for t in (await shop.list_tools()).tools}
        results = await asyncio.gather(
            shop.call_tool("catalog__search", {}), reader.call_tool("catalog__search", {})
        )
        assert all(not result.isError for result in results)
        calls = (await web.get("/api/calls")).json()["calls"][:2]
        assert len({c["session_tag"] for c in calls}) == 2
        assert {c["agent"] for c in calls} == {"shop (#1)", "reader (#2)"}
        assert (await reader.call_tool("payments__create_invoice", {"product_id": "mug"})).isError
        assert (await web.get("/api/calls")).json()["calls"][0]["status"] == "forbidden"
        await web.post(path, data={"tools": ["payments__create_invoice", "catalog__search"]})
        assert not (
            await reader.call_tool("payments__create_invoice", {"product_id": "mug"})
        ).isError
        await web.post(path)
        assert (await reader.call_tool("catalog__search", {})).isError
        assert not (await shop.call_tool("catalog__search", {})).isError

        await web.post("/servers/local/1")
        await web.post(path, data={"tools": "local__identify"})
        first_pid = (await shop.call_tool("local__identify", {})).content[0].text
        second_pid = (await reader.call_tool("local__identify", {})).content[0].text
        assert first_pid.isdigit() and second_pid.isdigit() and first_pid != second_pid
        tag = (await web.get("/api/calls")).json()["calls"][0]["session_tag"]
        assert tag in (await web.get("/keys")).text
        assert (await web.post(f"/sessions/{tag}/close")).status_code == 303
        assert tag not in (await web.get("/keys")).text
        assert (await shop.call_tool("local__identify", {})).content[0].text == first_pid
