"""Harnais : application en processus + client MCP officiel du SDK (httpx2 ASGITransport)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from kura.app import create_app
from kura.tokens import TokenSpec

BASE = "https://kura.test:8443"
ADMIN_BASE = "https://kura.test:8444"


def on_port(app, port: int):
    """Simule le port d'ÉCOUTE réel (scope["server"]), indépendant de l'URL vue par le client (RP)."""

    async def wrapped(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", port))
        await app(scope, receive, send)

    return wrapped


@contextlib.asynccontextmanager
async def running_app(settings) -> AsyncIterator[Any]:
    app = create_app(settings, background=False)
    async with app.router.lifespan_context(app):
        yield app


def http(
    app,
    token: str | None = None,
    *,
    ip: str = "127.0.0.1",
    headers: dict | None = None,
    base: str = BASE,
    listen: int | None = None,
) -> httpx2.AsyncClient:
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    port = listen or httpx2.URL(base).port or 443
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=on_port(app, port), client=(ip, 40000)), base_url=base, headers=h, timeout=30
    )


@contextlib.asynccontextmanager
async def mcp_client(app, token: str, mode: str = "auto", ip: str = "127.0.0.1") -> AsyncIterator[Client]:
    async with http(app, token, ip=ip) as hc:
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=hc), mode=mode) as c:
            yield c


def legacy_grants(
    sensitivities=("technical",), can_read=True, can_write=False, can_create=False, unclassified_create=True
) -> set[tuple[str, str]]:
    """Droits 0.4 (catégories cochées + lecture/écriture/création) → droits d'un rôle 0.5, comme la
    migration 0004 : la création garde l'Inbox (création « non classée »)."""
    g: set[tuple[str, str]] = set()
    for s in sensitivities:
        k = s.lower()
        if can_read:
            g.add((k, "read"))
            if can_write:
                g.add((k, "write"))
                g.add((k, "meta"))  # 0.6 (E70) : la migration 0005 donne Métadonnées à qui écrivait
        if can_create:
            g.add((k, "create"))
    if can_create and unclassified_create:
        g.add(("_unclassified", "create"))
    return g


def legacy_scope(
    sensitivities=frozenset({"technical"}),
    *args,
    can_read=True,
    can_write=False,
    can_create=False,
    caps=frozenset(),
    **kw,
):
    """Scope 0.5 construit avec la forme 0.4 (tests de la politique)."""
    from kura.policy import SENSITIVITIES, Scope

    names = ("path_allow", "path_deny", "projects_allow", "can_read", "can_write", "can_create", "exclude")
    pos = dict(zip(names, args, strict=False))
    can_read = pos.pop("can_read", can_read)
    can_write = pos.pop("can_write", can_write)
    can_create = pos.pop("can_create", can_create)
    kw = pos | kw
    grants = legacy_grants(sensitivities, can_read, can_write, can_create, unclassified_create=False)
    kw.setdefault("catalog", frozenset(SENSITIVITIES))
    return Scope(grants=frozenset(grants), caps=frozenset(caps), **kw)


def make_token(app, name: str = "agent@test", **kw) -> tuple[str, str]:
    """Jeton de test. Forme 0.4 acceptée (``sensitivities``, ``can_read``, ``can_write``, ``can_create``) :
    un rôle dédié est créé avec ces droits. Forme 0.5 : ``grants`` (ensemble (catégorie, droit)), ``caps``,
    ou ``roles`` (identifiants)."""
    svc = app.state.services
    legacy = {k: kw.pop(k) for k in ("sensitivities", "can_read", "can_write", "can_create") if k in kw}
    grants = kw.pop("grants", None)
    caps = set(kw.pop("caps", ()))
    if "roles" not in kw:
        if grants is None:
            grants = legacy_grants(
                legacy.get("sensitivities", ("technical",)),
                legacy.get("can_read", True),
                legacy.get("can_write", False),
                legacy.get("can_create", False),
            )
        rid = svc.roles.create(f"r-{name}", "", caps, set(grants))
        kw["roles"] = [rid]
    spec = TokenSpec(name=name, agent=kw.pop("agent", name.split("@")[0]), llm=kw.pop("llm", "test-llm"), **kw)
    return svc.tokens.create(spec)


def payload(result) -> dict:
    return json.loads(result.content[0].text)


async def call(client: Client, tool: str, **args) -> tuple[bool, dict]:
    r = await client.call_tool(tool, args)
    return bool(r.is_error), payload(r)


async def rpc(
    app,
    token: str | None,
    method: str,
    params: dict | None = None,
    *,
    headers: dict | None = None,
    ip: str = "127.0.0.1",
    query: str = "",
) -> httpx2.Response:
    """Requête JSON-RPC brute (client 2026-07-28 minimal) pour tester le transport."""
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    h.update(headers or {})
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": meta}}
    async with http(app, token, ip=ip, headers=h) as c:
        return await c.post("/mcp" + query, json=body)
