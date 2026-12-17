import asyncio
from contextlib import asynccontextmanager

import anyio
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from app.security import digest


class Connection:
    """One task must enter and exit the SDK's AnyIO transport scopes."""

    def __init__(self, transport):
        self.ready = asyncio.get_running_loop().create_future()
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(self.run(transport))

    async def run(self, transport):
        try:
            async with transport as session:
                self.ready.set_result(session)
                await self.stop.wait()
        except Exception as exc:  # noqa: BLE001 - relay transport errors to the waiting task
            if not self.ready.done():
                self.ready.set_exception(exc)

    async def close(self):
        self.stop.set()
        if not self.ready.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


class HubSessions(StreamableHTTPSessionManager):
    def __init__(self, server):
        super().__init__(server, stateless=False, json_response=True, session_idle_timeout=1800)
        self.links = {}

    def active(self):
        for sid, owner in self._session_owners.items():
            yield sid, int(owner["client_id"]), digest(sid)[:16]

    async def end(self, *, key_id=None, tag=None):
        for sid, owner, fingerprint in list(self.active()):
            if owner == key_id or fingerprint == tag:
                transport = self._server_instances.get(sid)
                if transport:
                    await self._discard_session(sid, transport)

    async def _discard_session(self, session_id, transport):
        with anyio.CancelScope(shield=True):
            await super()._discard_session(session_id, transport)
            await self.disconnect(sid=session_id)

    async def disconnect(self, *, sid=None, name=None):
        selected = [
            k for k in self.links if (sid is None or k[0] == sid) and (name is None or k[1] == name)
        ]
        await asyncio.gather(*(self.links.pop(k).close() for k in selected))

    @asynccontextmanager
    async def connection(self, sid, name, transport_factory):
        if sid not in self._server_instances:
            raise ConnectionError("MCP session closed")
        key = (sid, name)
        link = self.links.get(key)
        if link is None or link.task.done():
            link = self.links[key] = Connection(transport_factory())
        try:
            yield await asyncio.shield(link.ready)
        except BaseException:
            if self.links.get(key) is link:
                self.links.pop(key)
                with anyio.CancelScope(shield=True):
                    await link.close()
            raise
