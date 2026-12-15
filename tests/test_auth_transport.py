"""Auth / transport (docs/specs/07 « Auth / transport »)."""

from __future__ import annotations

import datetime as dt

import pytest

from kura import auth
from kura.util import iso
from tests.conftest import make_settings
from tests.helpers import BASE, call, http, make_token, mcp_client, rpc, running_app


def test_token_format_and_hash():
    plain, h, prefix = auth.generate_token()
    assert auth.TOKEN_RE.match(plain) and len(plain) == 5 + 43
    assert h == auth.hash_token(plain) and len(h) == 64
    assert prefix == plain[5:13]
    assert auth.generate_token()[0] != plain
    assert auth.parse_authorization(f"Bearer {plain}") == plain
    assert auth.parse_authorization(f"bearer {plain}") == plain
    for bad in (None, "", plain, f"Basic {plain}", f"Bearer {plain} x", "Bearer kura_short", f"Bearer  {plain}"):
        assert auth.parse_authorization(bad) is None


@pytest.mark.parametrize("qs", ["token=abc", "access_token=x", "x=kura_abc", "a=1&Authorization=x", "kura_x"])
def test_query_detection(qs):
    assert auth.query_has_token(qs.encode())


def test_query_detection_negative():
    assert not auth.query_has_token(b"")
    assert not auth.query_has_token(b"page=2&q=hello")


async def _status(app, token, **kw):
    r = await rpc(app, token, "tools/list", **kw)
    return r


async def test_401_identical_for_all_failures(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, ok = make_token(app, "ok@x")
        rid, revoked = make_token(app, "revoked@x")
        svc.tokens.revoke(rid)
        sid, suspended = make_token(app, "susp@x")
        svc.tokens.suspend(sid)
        _, expired = make_token(app, "exp@x", expires_at=iso(dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)))
        unknown = auth.generate_token()[0]
        assert (await _status(app, ok)).status_code == 200
        bodies = set()
        for tok, hdrs in [
            (None, {}),
            (None, {"Authorization": f"Basic {ok}"}),
            (None, {"Authorization": "Bearer"}),
            (unknown, {}),
            (revoked, {}),
            (expired, {}),
            (suspended, {}),
        ]:
            r = await _status(app, tok, headers=hdrs)
            assert r.status_code == 401
            assert r.headers["www-authenticate"] == 'Bearer realm="Kura"'
            bodies.add(r.content)
        assert len(bodies) == 1
        reasons = [
            r["args_json"]
            for r in svc.db.fetchall("SELECT args_json FROM audit_log WHERE tool_or_action='auth_failed'")
        ]
        joined = " ".join(reasons)
        for reason in ("missing", "malformed", "unknown_token", "revoked", "expired", "suspended"):
            assert reason in joined


async def test_token_in_query_400_and_audited(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        r = await rpc(app, None, "tools/list", query=f"?access_token={tok}")
        assert r.status_code == 400 and r.json()["error"] == "token_in_query"
        svc = app.state.services
        assert svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE status='token_in_query'") == 1
        assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='token_in_query'") == 1
        # le jeton n'apparaît nulle part dans la base
        assert tok not in str([dict(x) for x in svc.db.fetchall("SELECT * FROM audit_log")])


async def test_token_cidr_only_when_trusted(env):
    async with running_app(make_settings(env, server={"trust_source_ip": True})) as app:
        _, tok = make_token(app, allowed_cidrs=["10.0.0.0/8"])
        assert (await _status(app, tok, ip="127.0.0.1")).status_code == 401
        # IP dans le CIDR du jeton mais hors CIDR global agents → 403
        assert (await _status(app, tok, ip="10.1.2.3")).status_code == 403
    async with running_app(
        make_settings(env, server={"trust_source_ip": True, "agent_allowed_cidrs": ["10.0.0.0/8"]})
    ) as app:
        _, tok = make_token(app, "second@x", allowed_cidrs=["10.0.0.0/8"])
        assert (await _status(app, tok, ip="10.1.2.3")).status_code == 200
    async with running_app(make_settings(env, server={"trust_source_ip": False})) as app:
        _, tok = make_token(app, "third@x", allowed_cidrs=["10.0.0.0/8"])
        # trust_source_ip=false : aucun contrôle CIDR applicatif
        assert (await _status(app, tok, ip="203.0.113.9")).status_code == 200


async def test_origin_and_host(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        r = await _status(app, tok, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        r = await _status(app, tok, headers={"Origin": "https://kura.test:8443"})
        assert r.status_code == 200
        async with http(
            app,
            tok,
            base="https://evil.example:8443",
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        ) as c:
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert r.status_code == 421
        # Origin vérifié avant l'auth : pas d'oracle d'authentification pour une page web
        r = await _status(app, None, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403


async def test_revocation_effective_next_request(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "whoami")
            assert not err
            app.state.services.tokens.revoke(tid)
            with pytest.raises(Exception):
                await c.call_tool("whoami", {})
        assert (await _status(app, tok)).status_code == 401


async def test_rotation_invalidates_old(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app)
        new = app.state.services.tokens.rotate(tid)
        assert (await _status(app, tok)).status_code == 401
        assert (await _status(app, new)).status_code == 200


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_both_client_generations(env, mode):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, can_write=True)
        async with mcp_client(app, tok, mode) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert "edit_note" in names
            err, d = await call(c, "whoami")
            assert not err and d["token"] == "agent@test"
            err, d = await call(c, "read_note", path=env.files["genki"])
            assert not err and d["etag"]


async def test_readonly_token_tools(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            # E50/E53 : list_categories et list_folders sont toujours offerts (leur contenu dépend du jeton) ;
            # E64/E65/E66 : get_coherence_rules toujours, list_changes / backlinks / broken_links avec la lecture.
            assert names == {
                "whoami",
                "get_guide",
                "get_coherence_rules",
                "list_categories",
                "list_folders",
                "search_notes",
                "list_notes",
                "read_note",
                "flag_conflict",
                "list_changes",
                "backlinks",
                "broken_links",
                "get_template",  # E84
                "list_projects",  # E88
                "git_status",  # E87
                "search_archives",  # E89
            }
            for tool, args in [
                ("edit_note", {"path": "a.md", "old_text": "a", "new_text": "b", "expected_etag": "0" * 64}),
                ("create_note", {"title": "x", "content": "y", "sensitivity": "technical"}),
                ("delete_note", {"path": "a.md"}),
            ]:
                err, d = await call(c, tool, **args)
                assert err and d["error"] == "forbidden"
        _, tok2 = make_token(app, "creator@x", can_read=False, can_create=True)
        async with mcp_client(app, tok2) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == {
                "whoami",
                "get_guide",
                "get_coherence_rules",
                "list_categories",
                "list_folders",
                "create_note",
            }


async def test_admin_session_not_accepted_on_mcp(env):
    async with running_app(make_settings(env)) as app:
        async with http(app, None, headers={"Cookie": "kura_session=abc"}) as c:
            r = await c.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Accept": "application/json, text/event-stream"},
            )
        assert r.status_code == 401


async def test_healthz_minimal_and_headers(env):
    async with running_app(make_settings(env)) as app:
        async with http(app) as c:
            r = await c.get("/healthz")
        assert r.json() == {"status": "ok"}
        assert r.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert "server" not in r.headers


async def test_body_size_limit(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok, headers={"Content-Type": "application/json"}) as c:
            r = await c.post("/mcp", content=b"x" * 1_100_000)
        assert r.status_code == 413


def test_base_is_https():
    assert BASE.startswith("https://")
