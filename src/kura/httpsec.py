"""Sécurité HTTP : portail d'authentification ASGI devant ``/mcp`` et en-têtes de sécurité.

Ordre des contrôles du portail ``/mcp`` :
1. ``Host`` dans la liste blanche (sinon 421) et ``Origin`` absent ou autorisé (sinon 403) ;
2. jeton dans la query string → 400 + audit/alerte ``token_in_query`` ;
3. CIDR globaux agents (seulement si contrôles IP actifs, E76) → 403 ;
4. ``Authorization: Bearer`` → jeton vérifié EN BASE à chaque requête (révocation immédiate) ;
   tout échec → 401 identique + ``WWW-Authenticate: Bearer realm="Kura"`` (détail en audit) ;
5. garde-fou de débit HTTP global (5× le débit outil) → 429 ;
6. principal posé dans un ``contextvar`` pour les outils.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kura import auth
from kura.services import Services
from kura.util import utcnow

log = logging.getLogger("kura.http")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def peer_ip(scope: Scope) -> str | None:
    """Adresse de la connexion TCP (sous Docker Desktop : la passerelle, pour tout le monde)."""
    client = scope.get("client")
    return str(client[0]) if client else None


def forwarded_for(scope: Scope) -> str | None:
    """En-têtes ``X-Forwarded-For`` reçus, réunis dans l'ordre (plusieurs en-têtes = une liste)."""
    vals = [v.decode("latin-1") for k, v in scope.get("headers") or [] if k.lower() == b"x-forwarded-for"]
    return ", ".join(vals) or None


def client_ip(scope: Scope, trusted: Sequence[str] = ()) -> str | None:
    """IP client retenue (E76) : ``X-Forwarded-For`` seulement derrière un proxy de confiance."""
    return auth.forwarded_ip(peer_ip(scope), forwarded_for(scope), trusted)


def host_allowed(host: str | None, allowed: list[str]) -> bool:
    return bool(host) and host.lower() in {h.lower() for h in allowed}


def origin_allowed(origin: str | None, allowed: list[str]) -> bool:
    return not origin or origin.lower() in {o.lower() for o in allowed}


async def send_json(send: Send, status: int, body: dict[str, Any], headers: list[tuple[bytes, bytes]] | None = None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]
    hdrs += headers or []
    await send({"type": "http.response.start", "status": status, "headers": hdrs})
    await send({"type": "http.response.body", "body": data})


UNAUTHORIZED = {"error": "unauthorized", "message": "Authentification requise."}
WWW_AUTH = [(b"www-authenticate", b'Bearer realm="Kura"')]


class McpGate:
    def __init__(self, app: ASGIApp, svc: Services) -> None:
        self.app = app
        self.svc = svc
        server = svc.settings.server
        self.allowed_hosts = server.allowed_hosts()
        self.allowed_origins = server.allowed_origins()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        svc = self.svc
        ip = client_ip(scope, svc.runtime.trusted_proxies())
        headers = Headers(scope=scope)
        if not host_allowed(headers.get("host"), self.allowed_hosts):
            svc.audit.security("mcp_host_rejected", "invalid_host", ip=ip)
            await send_json(send, 421, {"error": "invalid_host", "message": "Hôte non autorisé."})
            return
        if not origin_allowed(headers.get("origin"), self.allowed_origins):
            svc.audit.security("mcp_origin_rejected", "forbidden", ip=ip)
            await send_json(send, 403, {"error": "forbidden", "message": "Origine non autorisée."})
            return
        if auth.query_has_token(scope.get("query_string", b"")):
            svc.audit.security("token_in_query", "token_in_query", ip=ip)
            svc.alerts.raise_alert("token_in_query", f"jeton transmis en query string depuis {ip}", dedupe=False)
            await send_json(
                send, 400, {"error": "token_in_query", "message": "Jeton interdit dans l'URL : utiliser Authorization."}
            )
            return
        rt = svc.runtime
        if rt.trust_source_ip and not auth.ip_in_cidrs(ip, rt.agent_cidrs()):
            svc.audit.security("mcp_ip_rejected", "forbidden", ip=ip)
            await send_json(send, 403, {"error": "forbidden", "message": "Adresse source non autorisée."})
            return
        token = auth.parse_authorization(headers.get("authorization"))
        if token is None:
            reason = "missing" if not headers.get("authorization") else "malformed"
            svc.audit.security("auth_failed", "unauthorized", ip=ip, reason=reason)
            await send_json(send, 401, UNAUTHORIZED, WWW_AUTH)
            return
        h = auth.hash_token(token)
        row = svc.tokens.by_hash(h)
        outcome = auth.evaluate(
            row,
            h,
            now=utcnow(),
            ip=ip,
            trust_source_ip=rt.trust_source_ip,
            default_limits=rt.default_limits(),
            excludes=rt.excludes(),
            **(svc.access(row["id"]) if row else {}),
        )
        principal = outcome.principal
        if principal is None:
            svc.audit.security(
                "auth_failed",
                "unauthorized",
                ip=ip,
                token_id=row["id"] if row else None,
                token_name=row["name"] if row else None,
                reason=outcome.reason,
            )
            await send_json(send, 401, UNAUTHORIZED, WWW_AUTH)
            return
        lim = principal.limits
        ra = svc.http_limiter.check_request(principal.token_id, lim.rate_per_min * 5, lim.rate_per_day * 5)
        if ra is not None:
            svc.audit.security(
                "http_rate_limited", "rate_limited", ip=ip, token_id=principal.token_id, token_name=principal.name
            )
            await send_json(
                send,
                429,
                {"error": "rate_limited", "message": "Trop de requêtes.", "retry_after": int(ra)},
                [(b"retry-after", str(int(ra)).encode())],
            )
            return
        svc.tokens.touch(principal.token_id, ip)
        reset = auth.current_principal.set(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            auth.current_principal.reset(reset)


class SecurityHeaders:
    """En-têtes de sécurité sur toutes les réponses HTTP."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"server"]
                existing = {k.lower() for k, _ in headers}
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"same-origin"),
                    (b"strict-transport-security", b"max-age=63072000"),
                    (b"content-security-policy", CSP.encode()),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"cross-origin-resource-policy", b"same-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ]
                # Fichiers du front à nom haché (E77) : immuables. Tout le reste : jamais en cache.
                if str(scope.get("path", "")).startswith("/admin/assets/"):
                    extra.append((b"cache-control", b"public, max-age=31536000, immutable"))
                else:
                    extra.append((b"cache-control", b"no-store"))
                headers += [(k, v) for k, v in extra if k not in existing]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, wrapped)


class BodySizeLimit:
    """Refuse les corps > ``max_bytes`` (hors /mcp, déjà limité par le SDK)."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cl = Headers(scope=scope).get("content-length")
        if cl is not None and (not cl.isdigit() or int(cl) > self.max_bytes):
            await send_json(send, 413, {"error": "too_large", "message": "Requête trop volumineuse."})
            return
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > self.max_bytes:
                    raise ValueError("request body too large")
            return msg

        await self.app(scope, limited, send)


MCP_PATHS = ("/mcp", "/healthz")


class PortSplit:
    """Sépare les portes par PORT D'ÉCOUTE réel (``scope["server"]``, jamais un en-tête) :
    le port MCP ne sert que ``/mcp``, ``/api/…`` (E55) et ``/healthz`` ; le port admin que ``/admin…`` et ``/healthz``.
    Tout le reste → 404, sans indiquer que la route existe sur l'autre port."""

    def __init__(self, app: ASGIApp, mcp_port: int, admin_port: int) -> None:
        self.app = app
        self.mcp_port = mcp_port
        self.admin_port = admin_port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        server = scope.get("server")
        port = server[1] if server else None
        path: str = scope.get("path", "")
        if port == self.mcp_port:
            allowed = path in MCP_PATHS or path.startswith(("/mcp/", "/api/"))
        elif port == self.admin_port:
            allowed = path == "/healthz" or path == "/admin" or path.startswith("/admin/")
        else:
            allowed = False
        if not allowed:
            await send_json(send, 404, {"error": "not_found"})
            return
        await self.app(scope, receive, send)
