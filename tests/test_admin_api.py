"""API JSON de l'administration ``/admin/api/v1`` (E77) : chaque page, action et refus de l'admin.

Port des parcours des anciens tests HTML (test_admin, test_v04, test_v06, test_v07) sur l'API : même
comportement, mêmes refus. Cas normal + au moins un cas limite par règle.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import httpx2
import pyotp
import pytest

from kura import __version__, policy
from kura.admin import help as help_text
from kura.admin.security import AdminSecurity
from kura.util import iso, utcnow
from tests.conftest import make_settings
from tests.helpers import ADMIN_BASE, call, make_token, mcp_client, rpc, running_app
from tests.helpers import http as _http

P = "/admin/api/v1"
PASSWORD = "correct horse battery staple"
BOT = "123456789:" + "A" * 35
GW = "10.9.9.1"  # passerelle Docker vue par le conteneur (inventée)


def http(app, token=None, **kw) -> httpx2.AsyncClient:
    """Client du port ADMIN (8444) ; le port MCP n'expose pas /admin."""
    kw.setdefault("base", ADMIN_BASE)
    return _http(app, token, **kw)


def sec(app) -> AdminSecurity:
    return app.state.admin_core.sec


class Admin:
    """Client de l'API comme le front : JSON, cookie de session, en-tête X-CSRF-Token sur les écritures."""

    def __init__(self, client: httpx2.AsyncClient) -> None:
        self.c = client
        self.csrf = ""

    async def login(self, password: str = PASSWORD, headers: dict | None = None) -> httpx2.Response:
        r = await self.c.get(f"{P}/auth/session")
        lc = r.json()["login_csrf"]
        r = await self.c.post(
            f"{P}/auth/login", json={"password": password}, headers={"X-CSRF-Token": lc, **(headers or {})}
        )
        if r.status_code == 200:
            self.csrf = r.json()["csrf"]
        return r

    async def get(self, path: str, **kw: Any) -> httpx2.Response:
        return await self.c.get(P + path, **kw)

    async def send(self, method: str, path: str, body: Any = None, headers: dict | None = None) -> httpx2.Response:
        h = {"X-CSRF-Token": self.csrf, **(headers or {})}
        return await self.c.request(method, P + path, json={} if body is None else body, headers=h)

    async def post(self, path: str, body: Any = None, **kw: Any) -> httpx2.Response:
        return await self.send("POST", path, body, **kw)

    async def put(self, path: str, body: Any = None, **kw: Any) -> httpx2.Response:
        return await self.send("PUT", path, body, **kw)

    async def patch(self, path: str, body: Any = None, **kw: Any) -> httpx2.Response:
        return await self.send("PATCH", path, body, **kw)

    async def delete(self, path: str, **kw: Any) -> httpx2.Response:
        return await self.send("DELETE", path, None, **kw)

    async def aclose(self) -> None:
        await self.c.aclose()


async def logged_in(app, **kw: Any) -> Admin:
    sec(app).set_password(PASSWORD)
    a = Admin(http(app, **kw))
    r = await a.login()
    assert r.status_code == 200 and r.json()["stage"] == "ok", r.text
    return a


def settings_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "inbox_dir": "0. Inbox-Agents",
        "inbox_alert_threshold": "20",
        "extra_excludes": [],
        "agent_allowed_cidrs": ["198.51.100.0/24"],
        "admin_allowed_cidrs": ["198.51.100.0/24"],
        "auto_frontmatter": False,
        "archive_dirs": ["4. Archives/**"],
        "protected_fields": [],
        "rate_per_min": "100",
        "breaker_notes": "100",
        "rate_per_day": "10000",
        "bytes_per_hour": "50000000",
        "breaker_window_min": "10",
        "audit_retention_days": "365",
        "telegram": {"enabled": False, "chat_id": "", "alerts": False, "report": False, "report_weekday": 0,
                     "report_hour": 9},
    }  # fmt: skip
    return body | over


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail = False

    def __call__(self, token: str, chat_id: str, text: str) -> None:
        if self.fail:
            from kura.notify import NotifyError

            raise NotifyError("HTTP 502")
        self.sent.append((token, chat_id, text))


# -- session, garde ------------------------------------------------------------------------------


async def test_e77_no_session_is_401_everywhere(env):
    async with running_app(make_settings(env)) as app:
        async with http(app) as c:
            for url in ("/dashboard", "/tokens", "/audit", "/settings", "/unclassified", "/meta", "/status",
                        "/openapi.json"):  # fmt: skip
                r = await c.get(P + url)
                assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED", url
            r = await c.post(P + "/tokens", json={"name": "x"})
            assert r.status_code == 401
            r = await c.get(P + "/auth/session")
            d = r.json()
            assert r.status_code == 200 and d["authenticated"] is False and d["stage"] == "none"
            assert d["login_csrf"] and d["no_password"] is True
            assert "version" not in d and "commit" not in d  # E78 : rien sur la version avant connexion


async def test_e77_login_cookie_flags_and_headers(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        a = Admin(http(app))
        r = await a.login()
        cookie = [v for k, v in r.headers.multi_items() if k == "set-cookie" and "kura_session=" in v][0]
        for flag in ("secure", "httponly", "samesite=strict", "path=/admin"):
            assert flag in cookie.lower()
        r = await a.get("/dashboard")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
        h = r.headers
        assert h["x-frame-options"] == "DENY" and h["referrer-policy"] == "same-origin"
        assert "script-src 'self'" in h["content-security-policy"] and "unsafe" not in h["content-security-policy"]
        assert "max-age" in h["strict-transport-security"] and h["cache-control"] == "no-store"
        d = (await a.get("/auth/session")).json()
        assert d["authenticated"] is True and d["stage"] == "ok" and d["csrf"] == a.csrf
        await a.aclose()


async def test_e77_session_rotation_and_password_not_in_db(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        a = Admin(http(app))
        await a.login()
        s1 = a.c.cookies.get("kura_session")
        await a.login()
        assert a.c.cookies.get("kura_session") != s1
        await a.aclose()
        raw = (env.data / "kura.db").read_bytes() + (env.data / "kura.db-wal").read_bytes()
        assert PASSWORD.encode() not in raw and b"$argon2id$" in raw


async def test_e77_wrong_password_lockout_progressive(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        svc = app.state.services
        a = Admin(http(app))
        for _ in range(5):
            r = await a.login("mauvais mot de passe !!")
            assert r.status_code == 401 and r.json() == {"code": "INVALID_CREDENTIALS",
                                                         "message": "Identifiants invalides."}  # fmt: skip
        r = await a.login()  # bon mot de passe, mais verrouillé
        assert r.status_code == 429 and r.json()["code"] == "LOCKED"
        assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='login_lockout'") == 1
        svc.db.execute("UPDATE login_attempts SET ts = ?", (iso(utcnow() - dt.timedelta(minutes=16)),))
        assert sec(app).lockout_until("127.0.0.1") is None
        for _ in range(5):
            await a.login("mauvais mot de passe !!")
        until = sec(app).lockout_until("127.0.0.1")
        assert until is not None and until - utcnow() > dt.timedelta(minutes=29)
        await a.aclose()
        audit = [r[0] for r in svc.db.fetchall("SELECT status FROM audit_log WHERE tool_or_action='admin_login'")]
        assert audit.count("failed") == 10 and "locked" in audit


async def test_e77_totp_flow(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        r = await a.post("/account/totp/start")
        assert r.status_code == 200 and r.json()["svg"].startswith("<svg") and "<script" not in r.json()["svg"]
        assert (await a.get("/account")).json()["totp_pending"] is True
        r = await a.post("/account/totp/confirm", {"code": "000000"})
        assert r.status_code == 400 and "recommencer" in r.json()["message"]
        secret = (await a.post("/account/totp/start")).json()["secret"]
        r = await a.post("/account/totp/confirm", {"code": pyotp.TOTP(secret).now()})
        assert r.status_code == 200 and sec(app).totp_enabled()
        await a.aclose()
        app.state.services.db.execute("UPDATE admin SET totp_last_step = NULL")
        b = Admin(http(app))
        r = await b.login()
        assert r.status_code == 200 and r.json()["stage"] == "totp"
        assert (await b.get("/dashboard")).status_code == 401  # session « totp » ≠ session complète
        s = (await b.get("/auth/session")).json()
        assert s["stage"] == "totp" and s["authenticated"] is False
        r = await b.c.post(P + "/auth/totp", json={"code": "123456"}, headers={"X-CSRF-Token": s["csrf"]})
        assert r.status_code == 401 and r.json()["message"] == "Code invalide."
        r = await b.c.post(P + "/auth/totp", json={"code": "123456"}, headers={"X-CSRF-Token": "faux"})
        assert r.status_code == 403
        code = pyotp.TOTP(secret).now()
        r = await b.c.post(P + "/auth/totp", json={"code": code}, headers={"X-CSRF-Token": s["csrf"]})
        assert r.status_code == 200 and r.json()["stage"] == "ok"
        b.csrf = r.json()["csrf"]
        assert (await b.get("/dashboard")).status_code == 200
        # rejeu du même code refusé
        assert not sec(app).verify_totp(code)
        # désactivation : mot de passe + code
        r = await b.post("/account/totp/disable", {"password": "faux", "code": "000000"})
        assert r.status_code == 400 and sec(app).totp_enabled()
        app.state.services.db.execute("UPDATE admin SET totp_last_step = NULL")
        r = await b.post("/account/totp/disable", {"password": PASSWORD, "code": pyotp.TOTP(secret).now()})
        assert r.status_code == 200 and not sec(app).totp_enabled()
        await b.aclose()


async def test_e77_logout_from_totp_stage(env):
    """« Revenir à la connexion » depuis l'étape TOTP : session détruite, CSRF exigé."""
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        sec(app).enable_totp(pyotp.random_base32())
        b = Admin(http(app))
        assert (await b.login()).json()["stage"] == "totp"
        s = (await b.get("/auth/session")).json()
        r = await b.c.post(P + "/auth/logout", json={}, headers={"X-CSRF-Token": "faux"})
        assert r.status_code == 403
        r = await b.c.post(P + "/auth/logout", json={}, headers={"X-CSRF-Token": s["csrf"]})
        assert r.status_code == 200
        assert (await b.get("/auth/session")).json()["stage"] == "none"
        r = await b.c.post(P + "/auth/logout", json={}, headers={"X-CSRF-Token": s["csrf"]})
        assert r.status_code == 401
        await b.aclose()


async def test_e77_writes_need_csrf_json_and_origin(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        for path in ("/tokens", "/auth/logout", "/alerts/1/ack"):
            r = await a.c.post(P + path, json={"name": "x"})
            assert r.status_code == 403 and r.json()["code"] == "CSRF_REJECTED", path
            r = await a.c.post(P + path, json={"name": "x"}, headers={"X-CSRF-Token": "faux"})
            assert r.status_code == 403, path
        r = await a.c.put(P + "/settings", json={}, headers={"X-CSRF-Token": "faux"})
        assert r.status_code == 403
        # formulaire HTML (requête simple, sans prévol) : refusé avant tout
        r = await a.c.post(P + "/auth/logout", data={"x": "1"}, headers={"X-CSRF-Token": a.csrf})
        assert r.status_code == 415 and r.json()["code"] == "JSON_REQUIRED"
        # Origin étrangère refusée même avec le bon jeton ; « null » aussi
        for origin in ("https://evil.example", "null"):
            r = await a.post("/auth/logout", headers={"Origin": origin})
            assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
        r = await a.post("/auth/logout", headers={"Origin": ADMIN_BASE})
        assert r.status_code == 200
        assert (await a.get("/dashboard")).status_code == 401
        n = app.state.services.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='admin_csrf_rejected'")
        assert n >= 7
        await a.aclose()


async def test_e77_login_requires_login_csrf(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        async with http(app) as c:
            r = await c.post(P + "/auth/login", json={"password": PASSWORD})
            assert r.status_code == 403
            await c.get(P + "/auth/session")  # nonce posé, mais jeton absent ou faux
            r = await c.post(P + "/auth/login", json={"password": PASSWORD}, headers={"X-CSRF-Token": "x"})
            assert r.status_code == 403


async def test_e77_agent_token_never_opens_admin(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok) as c:
            for url in ("/auth/session", "/dashboard"):
                r = await c.get(P + url)
                assert r.status_code == 403 and r.json()["code"] == "BEARER_REJECTED"
        a = await logged_in(app)
        r = await a.get("/dashboard", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403
        await a.aclose()


async def test_e77_session_idle_and_absolute_timeout(env):
    async with running_app(make_settings(env)) as app:
        db = app.state.services.db
        a = await logged_in(app)
        db.execute("UPDATE admin_sessions SET last_seen_at = ?", (iso(utcnow() - dt.timedelta(minutes=31)),))
        assert (await a.get("/dashboard")).status_code == 401
        await a.aclose()
        a = await logged_in(app)
        db.execute("UPDATE admin_sessions SET created_at = ?", (iso(utcnow() - dt.timedelta(hours=9)),))
        assert (await a.get("/dashboard")).status_code == 401
        await a.aclose()


async def test_e77_admin_cidr_when_trusted(env):
    s = make_settings(env, server={"trust_source_ip": True, "admin_allowed_cidrs": ["10.9.0.0/16"]})
    async with running_app(s) as app:
        sec(app).set_password(PASSWORD)
        async with http(app, ip="127.0.0.1") as c:
            r = await c.get(P + "/auth/session")
            assert r.status_code == 403 and r.json()["code"] == "IP_REJECTED"
        async with http(app, ip="10.9.1.1") as c:
            assert (await c.get(P + "/auth/session")).status_code == 200


async def test_e77_admin_host_check(env):
    async with running_app(make_settings(env)) as app:
        async with http(app, base="https://evil.example:8444") as c:
            r = await c.get(P + "/auth/session")
            assert r.status_code == 421 and "evil.example" in r.json()["message"]


async def test_e77_unknown_api_route_is_json_404(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        r = await a.get("/nexistepas")
        assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"
        r = await a.post("/tokens/x/nimporte")
        assert r.status_code == 404
        await a.aclose()


async def test_e77_behind_reverse_proxy_public_port_443(env):
    s = make_settings(
        env,
        server={
            "public_hostnames": ["kura.example.tld"],
            "public_port": 443,
            "admin_hostnames": ["kura-admin.example.tld"],
            "admin_public_port": 443,
        },
    )
    async with running_app(s) as app:
        sec(app).set_password(PASSWORD)
        origin = {"Origin": "https://kura-admin.example.tld"}
        a = Admin(http(app, base="https://kura-admin.example.tld", listen=8444))
        r = await a.login(headers=origin)
        assert r.status_code == 200
        r = await a.post("/tokens", {"name": "rp@test", "agent": "rp"}, headers=origin)
        assert r.status_code == 200 and r.json()["url"] == "https://kura.example.tld/mcp"
        # l'origine publique MCP n'est pas une origine admin
        r = await a.post("/auth/logout", headers={"Origin": "https://kura.example.tld"})
        assert r.status_code == 403
        await a.aclose()
        async with http(app, base="https://kura.example.tld", listen=8444) as c:
            assert (await c.get(P + "/auth/session")).status_code == 421


async def test_e77_api_not_on_mcp_port(env):
    async with running_app(make_settings(env)) as app:
        async with _http(app) as c:  # port MCP
            assert (await c.get(P + "/auth/session")).status_code == 404


# -- référentiel, OpenAPI ------------------------------------------------------------------------


async def test_e77_meta_is_single_source_and_openapi_lists_routes(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        m = (await a.get("/meta")).json()

        assert m["version"] == __version__
        assert set(m["help"]) == set(help_text.HELP) and "<script" not in json.dumps(m["help"])
        assert m["help"]["inbox_dir"] == str(help_text.render("inbox_dir"))
        assert m["rights"] == list(policy.RIGHTS) and m["unclassified"] == policy.UNCLASSIFIED
        assert m["page_sizes"] == [25, 50, 100, 250, 500]
        doc = (await a.get("/openapi.json")).json()
        assert doc["openapi"].startswith("3.") and doc["info"]["version"] == __version__
        ops = {(m.upper(), p) for p, v in doc["paths"].items() for m in v}
        for want in (("POST", "/auth/login"), ("PUT", "/settings"), ("POST", "/tokens"), ("DELETE", "/tokens/{tid}"),
                     ("PATCH", "/conflicts/{cid}"), ("PUT", "/folders"), ("GET", "/audit/export.csv")):  # fmt: skip
            assert want in ops, want
        # chaque opération décrit ses erreurs avec le schéma commun
        assert all("400" in op["responses"] for v in doc["paths"].values() for op in v.values())
        await a.aclose()


# -- jetons --------------------------------------------------------------------------------------


async def test_e77_token_shown_once_and_only_hash_stored(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        rid = svc.roles.create(
            "Lecteur test", "", set(), {("technical", "read"), ("personal", "read"), ("technical", "create")}
        )
        a = await logged_in(app)
        form = (await a.get("/tokens/form")).json()
        assert "1. Projects" in form["folders"] and form["spec"]["sources"] == ["vault"]
        assert form["defaults"]["rate_per_min"] > 0
        r = await a.post("/tokens", {"name": "ava@claude", "agent": "ava", "llm": "claude", "roles": [rid],
                                     "allow_folders": ["1. Projects", "2. Perso"],
                                     "path_deny": "2. Perso/Santé/**"})  # fmt: skip
        assert r.status_code == 200, r.text
        d = r.json()
        plain = d["plain"]
        assert plain.startswith("kura_") and len(plain) == 48 and d["url"].endswith("/mcp")
        assert "token_hash" not in d["token"]
        lst = (await a.get("/tokens")).text
        assert plain not in lst and plain[5:13] in lst and "token_hash" not in lst
        row = svc.tokens.by_name("ava@claude")
        assert row["path_allow"] == '["1. Projects/**", "2. Perso/**"]'
        assert json.loads(row["path_deny"]) == ["2. Perso/Santé/**"]
        assert svc.roles.of_token(row["id"]) == [rid]
        await a.aclose()
        raw = b"".join(p.read_bytes() for p in env.data.glob("kura.db*"))
        assert plain.encode() not in raw and row["token_hash"].encode() in raw
        async with mcp_client(app, plain) as m:
            err, w = await call(m, "whoami")
            assert w["roles"] == ["Lecteur test"]
            assert w["rights"] == {"Technical": ["read", "create"], "Personal": ["read"]}


async def test_e77_token_defaults_are_safe_and_errors_shown(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        r = await a.post("/tokens", {"name": "min@x", "agent": "min"})
        assert r.status_code == 200
        row = svc.tokens.by_name("min@x")
        assert svc.roles.of_token(row["id"]) == []  # E61 : sans rôle, aucun droit
        assert svc.roles.access(row["id"]) == (frozenset(), frozenset())
        r = await a.post("/tokens", {"name": "bad name", "agent": "x"})
        assert r.status_code == 400 and r.json()["code"] == "TOKEN_INVALID" and "nom invalide" in r.json()["message"]
        r = await a.post("/tokens", {"name": "q@x", "agent": "x", "rate_per_min": "-3"})
        assert r.status_code == 400 and "entiers positifs" in r.json()["message"]
        r = await a.post("/tokens", {"name": "e@x", "agent": "x", "expires_at": "demain"})
        assert r.status_code == 400 and "expiration" in r.json()["message"]
        r = await a.post("/tokens", {"name": "z@x", "agent": "x", "inconnu": 1})
        assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"
        await a.aclose()


async def test_e77_token_actions_revoke_suspend_rotate(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(app)
        a = await logged_in(app)
        assert (await a.post(f"/tokens/{tid}/suspend")).status_code == 200
        assert (await rpc(app, tok, "tools/list")).status_code == 401
        assert (await a.post(f"/tokens/{tid}/reactivate")).status_code == 200
        async with mcp_client(app, tok) as m:
            assert not (await call(m, "whoami"))[0]
        r = await a.post(f"/tokens/{tid}/rotate")
        new = r.json()["plain"]
        assert new != tok and new.startswith("kura_")
        async with mcp_client(app, new) as m:
            assert not (await call(m, "whoami"))[0]
            assert (await a.post(f"/tokens/{tid}/revoke")).status_code == 200
            with pytest.raises(Exception):
                await m.call_tool("whoami", {})
        await a.post(f"/tokens/{tid}/reactivate")
        assert svc.tokens.get(tid)["status"] == "revoked"
        # un jeton révoqué n'a plus de formulaire de modification
        assert (await a.get(f"/tokens/{tid}")).status_code == 404
        assert (await a.post("/tokens/inconnu/suspend")).status_code == 404
        actions = [r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log WHERE kind='admin'")]
        for x in ("token_suspend", "token_reactivate", "token_rotate", "token_revoke"):
            assert x in actions
        await a.aclose()


async def test_e77_token_edit(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(app)
        rid = svc.roles.create("Santé", "", set(), {("health", "read")})
        a = await logged_in(app)
        form = (await a.get(f"/tokens/{tid}")).json()
        assert form["token"]["name"] == "agent@test" and "token_hash" not in form["token"]
        r = await a.put(f"/tokens/{tid}", {"name": "agent@test", "agent": "agent", "roles": [rid],
                                           "rate_per_min": "5"})  # fmt: skip
        assert r.status_code == 200, r.text
        assert svc.roles.of_token(tid) == [rid] and svc.tokens.get(tid)["rate_per_min"] == 5
        async with mcp_client(app, tok) as m:
            _, d = await call(m, "search_notes", query="zorglubine")
            assert d["count"] == 1
        r = await a.put(f"/tokens/{tid}", {"name": "", "agent": "agent"})
        assert r.status_code == 400
        assert (await a.put("/tokens/inconnu", {"name": "x", "agent": "y"})).status_code == 404
        await a.aclose()


async def test_e77_preview_equals_server_policy(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(
            app, sensitivities=["technical", "personal"], path_deny=["1. Projects/Memento/**"], can_write=True
        )
        a = await logged_in(app)
        preview: set[str] = set()
        page = 1
        while True:
            d = (await a.get(f"/tokens/{tid}/preview", params={"page": page})).json()
            preview |= {i["path"] for i in d["items"]}
            if page >= d["pages"]:
                break
            page += 1
        assert len(preview) == d["total"]
        row = svc.tokens.get(tid)
        scope = app.state.admin_core.scope_of(row)
        expected = set()
        for rel, disk, _ in svc.vault.walk():
            if policy.visibility(scope, svc.vault.read_disk(rel, disk).facts()).allowed:
                expected.add(rel)
        assert preview == expected
        async with mcp_client(app, tok) as m:
            seen, cursor = set(), None
            while True:
                args = {"folder": "", "recursive": True, "limit": 100} | ({"cursor": cursor} if cursor else {})
                _, d = await call(m, "list_notes", **args)
                seen |= {i["path"] for i in d["items"]}
                cursor = d["next_cursor"]
                if not cursor:
                    break
        assert seen == expected
        # filtres
        d = (await a.get(f"/tokens/{tid}/preview", params={"folder": "2. Perso", "sensitivity": "Personal"})).json()
        assert d["filtered"] and all(i["path"].startswith("2. Perso/") for i in d["items"])
        # tester un chemin
        ex = (await a.get(f"/tokens/{tid}/preview", params={"test_path": env.files["health"]})).json()["explain"]
        assert "pas de lecture sur la catégorie health" in ex["reason"] and ex["visible"] is False
        ex = (await a.get(f"/tokens/{tid}/preview", params={"test_path": env.files["frozen"]})).json()["explain"]
        assert "chemin dans path_deny" in ex["reason"]
        tid2, _ = make_token(app, name="w@test", sensitivities=["technical"], can_write=True)
        ex = (await a.get(f"/tokens/{tid2}/preview", params={"test_path": env.files["frozen_str"]})).json()["explain"]
        assert "agent_edit" in ex["write_reason"]
        ex = (await a.get(f"/tokens/{tid}/preview", params={"test_path": "../x.md"})).json()["explain"]
        assert "chemin refusé" in ex["reason"]
        assert (await a.get("/tokens/inconnu/preview")).status_code == 404
        await a.aclose()


async def test_e73_delete_only_revoked_token_audit_keeps_name(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, plain = make_token(app, "vieux@test")
        async with mcp_client(app, plain) as m:
            await call(m, "list_folders")
        a = await logged_in(app)
        r = await a.delete(f"/tokens/{tid}")
        assert r.status_code == 400 and "révoqué" in r.json()["message"]
        assert svc.tokens.get(tid) is not None
        svc.tokens.revoke(tid)
        r = await a.delete(f"/tokens/{tid}")
        assert r.status_code == 200 and svc.tokens.get(tid) is None
        assert "vieux@test" not in (await a.get("/tokens")).text
        rows = svc.db.fetchall("SELECT tool_or_action, token_name FROM audit_log WHERE token_id=?", (tid,))
        assert ("list_folders", "vieux@test") in {tuple(r) for r in rows}
        assert svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='token_delete'") == 1
        assert (await rpc(app, plain, "tools/list")).status_code == 401
        make_token(app, "vieux@test", roles=[])  # le nom redevient libre
        assert (await a.post(f"/tokens/{tid}/delete")).status_code == 404  # suppression : DELETE seulement
        await a.aclose()


# -- audit, tableau de bord, non classées, conflits ------------------------------------------------


async def test_e77_audit_filters_detail_csv_commit(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app, can_write=True)
        async with mcp_client(app, tok) as m:
            _, d = await call(m, "read_note", path=env.files["genki"])
            _, w = await call(
                m, "append_to_note", path=env.files["genki"], content="=cmd|' /C calc'!A0", expected_etag=d["etag"]
            )
        a = await logged_in(app)
        d = (await a.get("/audit", params={"token": tid, "tool": "append_to_note"})).json()
        assert d["total"] == 1 and d["rows"][0]["commit_sha"] == w["commit"] and "args_json" not in d["rows"][0]
        assert d["rows"][0]["bytes_h"].endswith(" o") or d["rows"][0]["bytes_h"].endswith("Ko")
        d = (await a.get("/audit", params={"path": "Genki.md", "kind": "mcp"})).json()
        assert d["total"] == 2 and d["rows"][0]["notes"] == [env.files["genki"]]
        assert d["filters"]["kind"] == "mcp" and {"id": tid, "name": "agent@test"} in d["tokens"]
        e = (await a.get(f"/audit/{d['rows'][0]['id']}")).json()
        assert e["args"]["content_len"] and "content" not in e["args"] and e["bytes_h"]
        assert (await a.get("/audit/999999")).status_code == 404
        r = await a.get("/audit/export.csv", params={"kind": "mcp"})
        assert r.headers["content-type"].startswith("text/csv") and "append_to_note" in r.text
        assert "attachment" in r.headers["content-disposition"] and "calc" not in r.text
        r = await a.get(f"/commits/{w['commit']}", params={"path": env.files["genki"]})
        assert r.status_code == 200 and "KB-Tool: append_to_note" in r.json()["text"]
        assert (await a.get("/commits/zzz")).status_code == 404
        assert (await a.get(f"/commits/{w['commit']}", params={"path": "../x"})).status_code == 404
        # lignes par page : valeur autorisée conservée, sinon défaut (100)
        assert (await a.get("/audit", params={"n": "25"})).json()["size"] == 25
        assert (await a.get("/audit", params={"n": "7"})).json()["size"] == 100
        d = (await a.get("/audit", params={"n": "1", "page": "2"})).json()
        assert d["page"] == 2 and d["pages"] == 1 and d["rows"] == []
        d = (await a.get("/audit", params={"since": "2999-01-01"})).json()
        assert d["total"] == 0
        actions = {r[0] for r in app.state.services.db.fetchall("SELECT tool_or_action FROM audit_log")}
        assert {"audit_export", "commit_view"} <= actions
        await a.aclose()


async def test_e77_csv_neutralises_formulas():
    from kura.admin.core import csv_safe

    assert csv_safe("=1+1") == "'=1+1" and csv_safe("@x") == "'@x" and csv_safe("ok") == "ok" and csv_safe(3) == 3


async def test_e77_dashboard_unclassified_conflicts_alerts(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _tid, tok = make_token(app, can_write=True)
        async with mcp_client(app, tok) as m:
            await call(m, "read_note", path=env.files["genki"])
            await call(m, "read_note", path=env.files["genki"])
            await call(m, "search_notes", query="genki")
            await call(m, "flag_conflict", path=env.files["genki"], description="<script>alert('c')</script>")
        a = await logged_in(app)
        for period in ("24h", "7d", "n_importe_quoi"):
            d = (await a.get("/dashboard", params={"p": period})).json()
            k = d["kpis"]
            assert k["requests"]["value"] == 4 and sum(k["requests"]["spark"]) == 4
            assert k["writes"]["value"] == 1 and sum(k["writes"]["spark"]) == 1
            assert sum(k["bytes"]["spark"]) == k["bytes"]["raw"] > 0
            assert k["agents"] == {"value": 1, "of": 1, "tokens": [{"name": "agent@test", "called": True}]}
            assert k["failures"]["value"] == 0 and k["failures"]["rate"] == 0.0
            assert k["latency"]["scale"] >= 200 and k["latency"]["p95"] >= k["latency"]["p50"]
            assert len(k["requests"]["spark"]) in (8, 25) and d["now"]
            c = d["callers"][0]
            assert c["name"] == "agent@test" and c["recent"] is True and c["fail_alert"] is False
            assert d["tools"][0]["label"] == "read_note" and d["tools"][0]["pct"] == 50 and d["tools_total"] == 4
            assert d["top_notes"][0]["label"] == env.files["genki"] and d["top_notes"][0]["title"]
            ch = d["chart"]
            assert ch["total"] == 4 and ch["peak"]["value"] == 4 and ch["max"] == 4 and ch["ticks"] == [0, 1, 2, 3, 4]
            assert any(b["axis"] for b in ch["bars"]) and all(b["label"] for b in ch["bars"])
        assert d["period"]["key"] == "24h" and [p["key"] for p in d["periods"]] == ["24h", "7d"]
        assert d["read_watch"] is False and d["telegram_alerts"] is False and d["uptime"].endswith("min")
        assert d["index_missing"] >= 0
        assert d["trust_source_ip"] is False and d["counts"]["notes"] > 0 and d["active_tokens"] == 1
        assert d["version"] == __version__ and d["tz_name"]
        assert any(al["kind"] == "icloud_placeholder" for al in d["alerts"])
        aid = d["alerts"][0]["id"]
        assert (await a.post(f"/alerts/{aid}/ack")).status_code == 200
        assert svc.db.scalar("SELECT acknowledged_at FROM alerts WHERE id=?", (aid,))
        # E101 : pastilles de la navigation dans /status, acquittement groupé (une ligne d'audit par alerte)
        nav = (await a.get("/status")).json()["nav"]
        assert nav["conflicts"] == 1 and nav["unclassified"] >= 4
        svc.alerts.raise_alert("read_watch", "Jeton x : test", token_id=_tid)
        svc.alerts.raise_alert("index_error", "test")
        before = svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='alert_ack'")
        n_open = len(svc.alerts.open_alerts())
        r = await a.post("/alerts/ack-all")
        assert r.status_code == 200 and r.json()["count"] == n_open >= 2 and svc.alerts.open_alerts() == []
        assert svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='alert_ack'") == before + n_open
        assert (await a.post("/alerts/ack-all")).json()["count"] == 0
        u = (await a.get("/unclassified")).json()
        paths = {n["path"] for g in u["groups"] for n in g["notes"]}
        for k in ("nofm", "badyaml", "unknown_sens", "no_sens"):
            assert env.files[k] in paths
        assert u["total"] == len(paths) and any("YAML invalide" in (n["parse_error"] or "") for g in u["groups"]
                                                for n in g["notes"])  # fmt: skip
        cf = (await a.get("/conflicts")).json()
        assert cf["status"] == "open" and cf["rows"][0]["description"] == "<script>alert('c')</script>"
        cid = cf["rows"][0]["id"]
        r = await a.patch(f"/conflicts/{cid}", {"status": "resolved", "admin_note": "corrigé"})
        assert r.status_code == 200 and svc.db.scalar("SELECT status FROM conflicts WHERE id=?", (cid,)) == "resolved"
        assert (await a.get("/conflicts")).json()["rows"] == []
        assert len((await a.get("/conflicts", params={"status": "all"})).json()["rows"]) == 1
        assert (await a.get("/conflicts", params={"status": "zzz"})).json()["status"] == "open"
        assert (await a.patch(f"/conflicts/{cid}", {"status": "nimporte"})).status_code == 400
        assert (await a.patch("/conflicts/9999", {"status": "open"})).status_code == 404
        await a.aclose()


# -- réglages, compte --------------------------------------------------------------------------------


async def test_e77_settings_update_and_password_change(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        s = (await a.get("/settings")).json()
        assert s["inbox_dir"] == "0. Inbox-Agents" and s["conn"]["peer"] == "127.0.0.1" and s["port"] == 8443
        assert s["telegram"]["has_token"] is False and "frontmatter_pending" in s
        base = settings_body(extra_excludes=["Archive/**"], rate_per_min="30", agent_allowed_cidrs=["198.51.100.0/24"],
                             admin_allowed_cidrs=["198.51.100.0/24"])  # fmt: skip
        r = await a.put("/settings", base)
        assert r.status_code == 200 and r.json() == {"ok": True, "restart_needed": False}
        r = await a.put("/settings", base | {"archive_dirs": ["**/Vieux/**"]})  # E89
        assert r.status_code == 200 and (await a.get("/settings")).json()["archive_dirs"] == ["**/Vieux/**"]
        new = {"obsidian_name": "Coffre", "guide_path": "R.md", "projects_root": "P", "templates_dir": "T"}  # E91
        assert (await a.put("/settings", base | new)).status_code == 200
        assert (await a.put("/settings", base)).status_code == 200  # champs absents : conservés
        got = (await a.get("/settings")).json()
        assert {k: got[k] for k in new} == new
        assert (await a.put("/settings", base | {"projects_root": "../x"})).status_code == 400
        assert svc.runtime.default_limits().rate_per_min == 30 and "Archive/**" in svc.runtime.excludes()
        for bad in ({"inbox_dir": "../x"}, {"audit_retention_days": "5"}, {"agent_allowed_cidrs": ["pas-un-cidr"]},
                    {"rate_per_min": "0x1"}, {"rate_per_min": ""}):  # fmt: skip
            r = await a.put("/settings", base | bad)
            assert r.status_code == 400 and r.json()["code"] == "SETTINGS_INVALID", bad
        r = await a.post("/account/password", {"old": "faux", "new": "x" * 20, "confirm": "x" * 20})
        assert r.status_code == 400 and r.json()["message"] == "Ancien mot de passe incorrect."
        r = await a.post("/account/password", {"old": PASSWORD, "new": "y" * 20, "confirm": "z" * 20})
        assert r.status_code == 400 and r.json()["message"] == "Les deux saisies diffèrent."
        r = await a.post("/account/password", {"old": PASSWORD, "new": "court", "confirm": "court"})
        assert r.status_code == 400 and "14" in r.json()["message"]
        new = "nouveau mot de passe long"
        r = await a.post("/account/password", {"old": PASSWORD, "new": new, "confirm": new})
        assert r.status_code == 200
        assert (await a.get("/dashboard")).status_code == 401  # sessions invalidées
        await a.aclose()
        b = Admin(http(app))
        assert (await b.login(new)).status_code == 200
        await b.aclose()
        actions = {r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log WHERE kind='admin'")}
        assert {"settings_update", "password_change"} <= actions


async def test_e74_single_save_also_saves_telegram(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        tg = {"enabled": True, "chat_id": "42", "bot_token": BOT, "alerts": False, "report": False,
              "report_weekday": 0, "report_hour": "18"}  # fmt: skip
        r = await a.put("/settings", settings_body(rate_per_min="42", telegram=tg))
        assert r.status_code == 200, r.text
        cfg = app.state.notifier.config()
        assert svc.runtime.default_limits().rate_per_min == 42
        assert cfg.enabled and cfg.chat_id == "42" and cfg.hour == 18 and cfg.has_token
        # jeton laissé vide = inchangé ; Telegram décoché = désactivé
        r = await a.put("/settings", settings_body(telegram=tg | {"enabled": False, "bot_token": ""}))
        cfg = app.state.notifier.config()
        assert r.status_code == 200 and not cfg.enabled and cfg.has_token
        await a.aclose()


async def test_e74_single_save_is_all_or_nothing(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        before = svc.runtime.default_limits().rate_per_min
        tg = {"enabled": False, "chat_id": "pas valide"}
        r = await a.put("/settings", settings_body(rate_per_min="7", telegram=tg))
        assert r.status_code == 400 and "Telegram" in r.json()["message"]
        assert svc.runtime.default_limits().rate_per_min == before and svc.db.get_setting("rate_per_min") is None
        await a.aclose()


async def test_e70_auto_frontmatter_switch(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        assert (await a.put("/settings", settings_body(auto_frontmatter=True, admin_allowed_cidrs=[],
                                                       agent_allowed_cidrs=[]))).status_code == 200  # fmt: skip
        assert app.state.services.runtime.auto_frontmatter() is True
        assert (await a.put("/settings", settings_body(auto_frontmatter=False))).status_code == 200
        assert app.state.services.runtime.auto_frontmatter() is False
        # champ absent : valeur actuelle conservée
        body = settings_body()
        body.pop("auto_frontmatter")
        app.state.services.runtime.validate_and_save({"auto_frontmatter": True})
        assert (await a.put("/settings", body)).status_code == 200
        assert app.state.services.runtime.auto_frontmatter() is True
        await a.aclose()


async def test_e57_admin_never_shows_bot_token_and_telegram_actions(env):
    async with running_app(make_settings(env)) as app:
        fake = FakeSender()
        app.state.notifier.sender = fake
        a = await logged_in(app)
        tg = {"enabled": True, "alerts": True, "bot_token": BOT, "chat_id": "42", "report_weekday": 4,
              "report_hour": 18}  # fmt: skip
        r = await a.put("/settings/telegram", tg)
        assert r.status_code == 200, r.text
        s = (await a.get("/settings")).text
        assert BOT not in s and json.loads(s)["telegram"]["token_hint"] == "…" + BOT[-4:]
        r = await a.post("/settings/telegram/test")
        assert r.status_code == 200 and fake.sent[-1][2].startswith("<b>Kura</b>")
        r = await a.post("/settings/telegram/report")
        assert r.status_code == 200 and "rapport hebdomadaire" in fake.sent[-1][2]
        fake.fail = True
        r = await a.post("/settings/telegram/test")
        assert r.status_code == 502 and "HTTP 502" in r.json()["message"]
        assert (await a.post("/settings/telegram/nimporte")).status_code == 404
        r = await a.post("/settings/telegram/forget")
        assert r.status_code == 200 and not app.state.services.db.get_setting("telegram_bot_token")
        r = await a.put("/settings/telegram", tg | {"report_hour": "x"})
        assert r.status_code == 400
        rows = app.state.services.db.fetchall("SELECT args_json FROM audit_log WHERE tool_or_action LIKE 'telegram%'")
        assert rows and all(BOT not in (row[0] or "") for row in rows)
        await a.aclose()


async def test_e74_account_lists_sessions_and_revokes_one(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        b = Admin(http(app))
        assert (await b.login()).status_code == 200
        acc = (await a.get("/account")).json()
        assert acc["totp_enabled"] is False and len(acc["sessions"]) == 2
        other = next(s["id"] for s in acc["sessions"] if s["id"] != acc["current"])
        assert (await a.delete(f"/account/sessions/{other}")).status_code == 200
        assert (await b.get("/dashboard")).status_code == 401
        assert (await a.get("/dashboard")).status_code == 200
        await a.aclose()
        await b.aclose()


def _sources_settings(env):
    root = env.root / "sources"
    (root / "docs-tech" / "guides").mkdir(parents=True)
    (root / "docs-tech" / "guides" / "install.md").write_text("# Install\n\nkubernetes pas à pas\n")
    (root / "autre").mkdir()
    (root / ".cache").mkdir()
    return make_settings(env, storage={"data_dir": env.data, "backup_dir": env.backups, "sources_dir": root})


async def test_e75_add_source_from_admin_served_after_restart(env):
    settings = _sources_settings(env)
    async with running_app(settings) as app:
        a = await logged_in(app)
        s = (await a.get("/settings")).json()
        assert s["source_folders"] == ["autre", "docs-tech"]  # dossiers cachés exclus
        ns = {"folder": "docs-tech", "name": "docs", "description": "Docs du Mac", "category": "technical"}
        r = await a.put("/settings", settings_body(new_source=ns))
        assert r.status_code == 200 and r.json()["restart_needed"] is True, r.text
        s = (await a.get("/settings")).json()
        assert {x["name"]: x["state"] for x in s["sources"]}["docs"] == "pending"
        assert "docs-tech" not in s["source_folders"]
        assert [v.name for v in app.state.services.vault.all()] == ["vault"]  # pas à chaud
        await a.aclose()
    async with running_app(settings) as app:  # redémarrage
        assert {v.name: v.writable for v in app.state.services.vault.all()} == {"vault": True, "docs": False}
        _, tok = make_token(app, "docs@test", sources=["vault", "docs"])
        async with mcp_client(app, tok) as m:
            err, r = await call(m, "read_note", path="docs:guides/install.md")
            assert not err and "kubernetes" in r["content"]
        a = await logged_in(app)
        s = (await a.get("/settings")).json()
        row = {x["name"]: x for x in s["sources"]}["docs"]
        assert row["state"] == "active" and row["origin"] == "admin"
        r = await a.delete("/settings/sources/docs")
        assert r.status_code == 200
        s = (await a.get("/settings")).json()
        assert {x["name"]: x["state"] for x in s["sources"]}["docs"] == "removed"
        assert (await a.delete("/settings/sources/inconnue")).status_code == 404
        await a.aclose()
    async with running_app(settings) as app:
        assert [v.name for v in app.state.services.vault.all()] == ["vault"]
        assert (env.root / "sources" / "docs-tech" / "guides" / "install.md").exists()


async def test_e75_add_source_validation(env):
    settings = _sources_settings(env)
    async with running_app(settings) as app:
        svc = app.state.services
        a = await logged_in(app)
        for extra in ({"folder": "docs-tech", "name": "Docs!"}, {"folder": "docs-tech", "name": "vault"},
                      {"folder": "../etc", "name": "etc"},
                      {"folder": "docs-tech", "name": "docs", "category": "zzz"}):  # fmt: skip
            r = await a.put("/settings", settings_body(rate_per_min="9", new_source=extra))
            assert r.status_code == 400 and "Source" in r.json()["message"], extra
            assert svc.source_store.list() == [] and svc.db.get_setting("rate_per_min") is None
        await a.aclose()


async def test_e75_no_sources_dir(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        s = (await a.get("/settings")).json()
        assert s["source_folders"] == [] and s["sources_dir"]
        await a.aclose()


async def test_e76_enable_ip_controls_behind_proxy(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        assert svc.runtime.trust_source_ip is False
        a = await logged_in(app, ip=GW, headers={"X-Forwarded-For": "127.0.0.5"})
        s = (await a.get("/settings")).json()
        assert s["conn"]["peer"] == GW and s["conn"]["xff"] == "127.0.0.5"
        base = settings_body(agent_allowed_cidrs=["127.0.0.0/8"], admin_allowed_cidrs=["127.0.0.0/8"],
                             ip_controls=True)  # fmt: skip
        r = await a.put("/settings", base | {"trusted_proxies": []})
        assert r.status_code == 400 and "couperaient" in r.json()["message"] and GW in r.json()["message"]
        assert svc.runtime.trust_source_ip is False
        r = await a.put("/settings", base | {"trusted_proxies": [GW]})
        assert r.status_code == 200, r.text
        assert svc.runtime.trust_source_ip is True and svc.runtime.trusted_proxies() == [GW]
        assert (await a.get("/settings")).json()["conn"]["ip"] == "127.0.0.5"
        async with http(app, ip=GW, headers={"X-Forwarded-For": "203.0.113.9"}) as other:
            assert (await other.get(P + "/auth/session")).status_code == 403
        await a.aclose()


# -- catégories, rôles, arborescence ------------------------------------------------------------------


async def test_e50_categories_crud(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        r = await a.post("/categories", {"name": "famille", "label": "Famille", "level": "2", "description": "d"})
        assert r.status_code == 200 and r.json()["name"].lower() == "famille"
        r = await a.post("/categories", {"name": "Bad!", "label": "x"})
        assert r.status_code == 400 and "nom technique invalide" in r.json()["message"]
        r = await a.post("/categories", {"name": "", "label": "Sécurité Sensible 2"})  # E60 : dérivé du libellé
        assert r.status_code == 200 and "Securite-Sensible-2" in app.state.services.categories.names()
        r = await a.post("/categories", {"name": "FAMILLE", "label": "x"})
        assert r.status_code == 400 and "existe déjà" in r.json()["message"]
        r = await a.post("/categories", {"name": "x2", "label": "x", "level": "z"})
        assert r.status_code == 400 and "niveau" in r.json()["message"]
        r = await a.put("/categories/famille", {"label": "Famille proche", "level": 3, "replaced_by": ""})
        assert r.status_code == 200
        d = (await a.get("/categories")).json()
        fam = next(c for c in d["categories"] if c["name"].lower() == "famille")
        assert fam["label"] == "Famille proche" and fam["level"] == 3 and fam["name"] in d["usage"]
        assert (await a.put("/categories/inconnue", {"label": "x"})).status_code == 404
        r = await a.delete("/categories/health")
        assert r.status_code == 400 and "encore utilisée" in r.json()["message"]
        assert (await a.delete("/categories/famille")).status_code == 200
        assert "famille" not in {n.lower() for n in app.state.services.categories.names()}
        await a.aclose()


async def test_e69_long_category_description(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        assert (await a.get("/meta")).json()["description_max"] == 10_000
        body = "Contient : santé, soins.\r\nExclut : sport.\r\n" + "x" * (10_000 - 60)
        r = await a.post("/categories", {"name": "soins", "label": "Soins", "level": 3, "description": body})
        assert r.status_code == 200
        stored = svc.categories.get("soins").description
        assert "\r" not in stored and stored.startswith("Contient : santé, soins.\nExclut : sport.\n")
        r = await a.put("/categories/soins", {"label": "Soins", "level": 3, "description": "y" * 10_001})
        assert r.status_code == 400 and "10000 caractères max" in r.json()["message"]
        await a.aclose()


async def test_e61_roles_crud(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        r = await a.post("/roles", {"name": "Écrivain", "description": "d", "caps": ["tree"],
                                    "grants": [["technical", "write"]]})  # fmt: skip
        assert r.status_code == 200
        rid = r.json()["id"]
        role = next(x for x in (await a.get("/roles")).json()["roles"] if x["id"] == rid)
        assert ["technical", "read"] in role["grants"] and role["caps"] == ["tree"]  # Écriture ajoute la Lecture
        r = await a.post("/roles", {"name": "Mixte", "caps": ["classify", "tree"]})
        assert r.status_code == 400 and r.json()["code"] == "ROLE_INVALID"
        r = await a.put(f"/roles/{rid}", {"name": "Écrivain 2", "grants": [["personal", "read"]]})
        assert r.status_code == 200 and svc.roles.get(rid).name == "Écrivain 2"
        assert (await a.put("/roles/9999", {"name": "x"})).status_code == 404
        make_token(app, "porteur@test", roles=[rid])
        r = await a.delete(f"/roles/{rid}")
        assert r.status_code == 400
        tid = svc.tokens.by_name("porteur@test")["id"]
        svc.tokens.update(tid, svc.tokens.spec_from_row(svc.tokens.get(tid)).__class__(name="porteur@test",
                                                                                      agent="x", roles=[]))  # fmt: skip
        assert (await a.delete(f"/roles/{rid}")).status_code == 200
        actions = {r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log WHERE kind='admin'")}
        assert {"role_create", "role_update", "role_delete"} <= actions
        await a.aclose()


async def test_e53_folders_page_and_save(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        d = (await a.get("/folders")).json()
        assert any(r["path"] == "2. Perso" for r in d["rows"]) and "unclassified_folders" in d["anomalies"]
        r = await a.put("/folders", {"values": {"2. Perso": "personal", "3. Finance": ""}})
        assert r.status_code == 200
        assert app.state.services.folders.assigned() == {"2. Perso": "Personal"}  # nom canonique (E60)
        d = (await a.get("/folders")).json()
        row = next(r for r in d["rows"] if r["path"] == "2. Perso/Santé")
        assert row["effective"] == "Personal" and row["inherited_from"] == "2. Perso"
        r = await a.put("/folders", {"values": {"2. Perso": "zzz"}})
        assert r.status_code == 400
        await a.aclose()


async def test_totp_code_pasted_with_dash_or_spaces(env):
    # Strongbox affiche le code sous la forme « 123-456 » : collé tel quel, il doit passer.
    async with running_app(make_settings(env)) as app:
        secret = pyotp.random_base32()
        code = pyotp.TOTP(secret).now()
        for pasted in (f"{code[:3]}-{code[3:]}", f" {code[:3]} {code[3:]} ", code):
            assert sec(app).verify_totp(pasted, secret, consume=False), pasted
        assert not sec(app).verify_totp(f"{code[:3]}--{code[3:]}x", secret, consume=False)
        assert not sec(app).verify_totp(code[:5], secret, consume=False)
