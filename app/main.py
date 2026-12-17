import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

from app import database, security
from app.demos.demo import catalog, payments
from app.gateway.tools import DEMOS, manager
from app.routers import analytics, keys, login, servers


@asynccontextmanager
async def lifespan(app):
    database.initialize(DEMOS)
    async with manager.run(), catalog.session_manager.run(), payments.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
app.middleware("http")(security.guard)
for router in (login.router, keys.router, servers.router, analytics.router):
    app.include_router(router)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=os.getenv("HUB_HOSTS", "localhost,127.0.0.1").split(",")
)
app.mount("/catalog", catalog.streamable_http_app())
app.mount("/payments", payments.streamable_http_app())


class Endpoint:
    async def __call__(self, scope, receive, send):
        await manager.handle_request(scope, receive, send)


app.router.routes.append(Route("/mcp", Endpoint()))
