"""List permitted tools and optionally run the demo catalog search."""
import asyncio
import os

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    url = os.getenv("MCP_HUB_URL", "http://127.0.0.1:8000/mcp")
    headers = {"Authorization": "Bearer " + os.environ["MCP_HUB_KEY"]}
    async with httpx.AsyncClient(headers=headers) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [tool.name for tool in (await session.list_tools()).tools]
                print("Доступные инструменты", tools)
                if "catalog__search" in tools:
                    result = await session.call_tool("catalog__search", {"max_rub": 900})
                    if result.isError:
                        raise RuntimeError("Ошибка поиска в каталоге")
                    print(result.content)


if __name__ == "__main__":
    asyncio.run(main())
