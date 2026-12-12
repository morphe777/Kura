"""Administration (E77) : API JSON sous /admin/api/v1 et front React servi sous /admin/.

Le front (construit par `pnpm build` dans web/, sortie dans `kura/admin/web/`) n'appelle que l'API.
Ce module ne contient aucune logique métier : elle est dans `core.py`.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles

from kura.admin.api import PREFIX, build_admin_api
from kura.admin.core import AdminCore

if TYPE_CHECKING:
    from kura.operations import Services

# Fichiers du dossier public/ de Vite, servis à la racine de /admin/.
PUBLIC_FILES = ("theme.js", "icon.svg", "favicon.ico", "apple-touch-icon.png")

# Front non construit (dev, tests Python) : page minimale, pas d'erreur.
PLACEHOLDER = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Kura</title></head>
<body><h1>Kura</h1><p>Interface d'administration non construite : <code>make web</code>.</p></body></html>
"""


def web_dir() -> Path:
    return Path(str(resources.files("kura.admin") / "web"))


def mount_admin(app: FastAPI, svc: Services) -> None:
    core = AdminCore(svc)
    app.state.admin_core = core
    app.state.notifier = core.notifier  # les tests y remplacent l'envoi réseau
    app.mount(PREFIX, build_admin_api(core))

    dist = web_dir()
    if (dist / "assets").is_dir():
        # Fichiers à nom haché : mis en cache longtemps (cf. SecurityHeaders).
        app.mount("/admin/assets", StaticFiles(directory=str(dist / "assets")), name="admin-assets")

    def refused(request: Request) -> Response | None:
        r = core.guard(request.scope, request.headers, request.method)
        return PlainTextResponse(r.message, status_code=r.status) if r else None

    @app.get("/admin", include_in_schema=False)
    async def admin_root(request: Request) -> Response:
        return refused(request) or RedirectResponse("/admin/", status_code=307)

    # Toujours en dernier : toute page de l'admin renvoie le front, qui gère la navigation (et sa page 404).
    @app.get("/admin/{rest:path}", include_in_schema=False)
    async def admin_page(request: Request, rest: str) -> Response:
        early = refused(request)
        if early:
            return early
        if rest in PUBLIC_FILES and (dist / rest).is_file():
            return FileResponse(dist / rest)
        if rest.startswith(("assets/", "api/")):
            return PlainTextResponse("Introuvable.", status_code=404)
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index, media_type="text/html; charset=utf-8")
        return Response(PLACEHOLDER, media_type="text/html; charset=utf-8")
