import asyncio
import os
import socket
import subprocess
import sys
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def test_hub(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    base = "http://127.0.0.1:" + port
    env = dict(os.environ, HUB_PORT=port, HUB_DB=str(tmp_path / "test.sqlite"),
               HUB_URLS=base + "/catalog/mcp?copy=1")
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "hub:app", "--port", port], env=env)
    try:
        for _ in range(100):
            try:
                page = httpx.get(base)
                break
            except httpx.ConnectError:
                time.sleep(.1)
        else:
            raise AssertionError("Startup failed")
        assert "catalog__search" in page.text
        asyncio.run(exercise(base))
    finally:
        process.terminate()
        process.wait(timeout=10)


async def exercise(base):
    async with httpx.AsyncClient(base_url=base) as web, streamable_http_client(base + "/mcp") as (read, write, _):
        async with ClientSession(read, write) as agent:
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
            assert "error=connection" in blocked.headers["location"]
            await web.post("/add", data={"name": "copy", "url": base + "/catalog/mcp?copy=1"})
            assert await names() == {"catalog__search", "copy__search"}

            log = (await web.get("/api/calls")).json()
            assert not log["limited"]
            denied, payment, search = log["calls"]
            assert denied["status"] == "disabled"
            assert payment["tool"] == "payments__create_invoice"
            assert payment["status"] == search["status"] == "ok"
            assert 0 <= search["connected"] <= search["received"] <= search["duration"]
            assert search["request_tokens"] > 0 and search["response_tokens"] > 0
            assert search["model_input"] is None
            assert "mug" not in str(log)
            assert (await web.get("/analytics")).status_code == 200


def test_usage_metadata():
    import journal
    from mcp.types import CallToolResult

    writes = []
    result = CallToolResult(content=[], _meta={"hub/usage": {"input_tokens": 40, "output_tokens": 8}})
    journal.record(lambda sql, values: writes.append(values), "demo__test",
                   {"text": "приватный текст"}, result, 0, 3, 1, 2, "ok")
    assert writes[0][-3:-1] == (40, 8)
    assert "приватный" not in str(writes)
