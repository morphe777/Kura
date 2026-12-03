"""API REST des outils (docs/ECARTS.md E55), pour les processus externes.

Montée sous ``/api`` sur le port des agents, derrière le même portail que ``/mcp`` (:class:`kura.httpsec.McpGate` :
Host/Origin, jeton hors URL, CIDR, ``Authorization: Bearer``, débit HTTP). Même jeton, mêmes droits, même
audit que le MCP : tout passe par :meth:`kura.api.Api.call`.

- ``GET  /api/v1/tools``         → outils autorisés pour ce jeton + schéma JSON de leurs arguments ;
- ``POST /api/v1/tools/<outil>`` → corps JSON = arguments ; réponse = résultat de l'outil, ou
  ``{"error", "message", "retry_after"?}`` avec un statut HTTP (400, 403, 404, 409, 429, 500).
"""

from __future__ import annotations

import json

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from kura import __version__
from kura.api import Api
from kura.auth import current_principal


def build_rest(api: Api) -> Starlette:
    async def tools(request: Request) -> Response:
        p = current_principal.get()
        if p is None:
            return JSONResponse({"error": "internal", "message": "Contexte d'authentification absent."}, 500)
        return JSONResponse({"server": f"kura {__version__}", "tools": api.catalog(p)})

    async def call(request: Request) -> Response:
        name = str(request.path_params.get("name") or "")
        raw = await request.body()
        args: object
        try:
            args = json.loads(raw) if raw.strip() else {}
        except ValueError:
            args = None  # refusé (et audité) par Api.call : « arguments : objet JSON attendu »
        out = await api.call(current_principal.get(), name, args, channel="api")
        headers = {"x-request-id": out.request_id}
        if out.error is not None and out.error.retry_after is not None:
            headers["retry-after"] = str(int(out.error.retry_after))
        return JSONResponse(out.body, status_code=out.http_status, headers=headers)

    async def not_found(request: Request) -> Response:
        return JSONResponse({"error": "not_found", "message": "Route inconnue (voir GET /api/v1/tools)."}, 404)

    return Starlette(
        routes=[
            Route("/v1/tools", tools, methods=["GET"]),
            Route("/v1/tools/{name}", call, methods=["POST"]),
            Route("/{rest:path}", not_found, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]),
        ]
    )
