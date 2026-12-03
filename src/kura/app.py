"""Application ASGI : FastAPI (/healthz, /admin), SDK MCP v2 sur /mcp et API REST sur /api (portail d'auth)."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator

import anyio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Mount, Route

from kura import __version__
from kura.api import Api
from kura.config import Settings
from kura.httpsec import BodySizeLimit, McpGate, PortSplit, SecurityHeaders
from kura.mcp_server import build_mcp
from kura.rest import build_rest
from kura.scheduler import Scheduler
from kura.services import Services, build_services
from kura.tlsmanager import TlsManager

log = logging.getLogger("kura.app")


def create_app(
    settings: Settings, *, services: Services | None = None, background: bool = True, tls: TlsManager | None = None
) -> FastAPI:
    """Construit l'application. Une instance MCP par application (``session_manager.run()``
    ne peut être appelé qu'une fois par instance)."""
    svc = services or build_services(settings)
    api = Api(svc)
    mcp = build_mcp(svc, api)
    server = settings.server
    sdk_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=server.max_request_bytes,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=server.allowed_hosts(),
            allowed_origins=server.allowed_origins(),
        ),
    )
    gate = McpGate(sdk_app, svc)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from kura.backup import scheduled_backup

        scheduler = Scheduler(svc, backup=scheduled_backup, tls=tls)
        async with mcp.session_manager.run():
            await anyio.to_thread.run_sync(svc.indexer.scan)
            svc.warm_counters()
            if background:
                if settings.vault.watch:
                    svc.indexer.start_watcher()
                scheduler.start()
            log.info("kura_started", extra={"version": __version__})
            try:
                yield
            finally:
                await scheduler.stop()
                svc.indexer.stop_watcher()
        log.info("kura_stopped")

    app = FastAPI(
        title="Kura",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.services = svc
    app.state.mcp = mcp
    app.router.routes.append(Route("/mcp", endpoint=gate, methods=["GET", "POST", "DELETE"]))
    # API REST des outils (E55) : même portail, mêmes droits, même audit que /mcp.
    app.router.routes.append(Mount("/api", app=McpGate(build_rest(api), svc)))
    app.state.api = api

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    from kura.admin.routes import mount_admin

    mount_admin(app, svc)
    app.add_middleware(BodySizeLimit, max_bytes=server.max_request_bytes)
    app.add_middleware(PortSplit, mcp_port=server.port, admin_port=server.admin_port)
    app.add_middleware(SecurityHeaders)
    return app
