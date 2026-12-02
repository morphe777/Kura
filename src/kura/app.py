"""Application ASGI : FastAPI (/healthz, /admin) + montage du SDK MCP sur /mcp."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from kura import __version__
from kura.config import Settings
from kura.db import Database

log = logging.getLogger("kura.app")


def create_app(settings: Settings) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.storage.db_path)
        db.migrate()
        app.state.db = db
        log.info("kura_started", extra={"version": __version__})
        try:
            yield
        finally:
            db.close()

    app = FastAPI(
        title="Kura", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return app
