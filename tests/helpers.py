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


def make_token(app, name: str = "agent@test", **kw) -> tuple[str, str]:
    svc = app.state.services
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
