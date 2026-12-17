"""Local MCP server for testing STDIO connections."""
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP

clock = FastMCP("Clock")


@clock.tool()
def now() -> str:
    """Текущие дата и время в UTC."""
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    clock.run(transport="stdio")
