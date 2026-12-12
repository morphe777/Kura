"""Admin (docs/specs/07 « Admin ») + parcours fonctionnels des écrans de docs/specs/05."""

from __future__ import annotations

import datetime as dt
import re

import pyotp
import pytest

from kura import policy
from kura.admin.security import AdminSecurity
from kura.util import iso, utcnow
from tests.conftest import make_settings
from tests.helpers import ADMIN_BASE, call, make_token, mcp_client, rpc, running_app
from tests.helpers import http as _http


def http(app, token=None, **kw):
    """Client du port ADMIN (8444) ; le port MCP n'expose pas /admin."""
    kw.setdefault("base", ADMIN_BASE)
    return _http(app, token, **kw)


PASSWORD = "correct horse battery staple"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def sec(app) -> AdminSecurity:
    return app.state.admin.sec


def csrf_of(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, html[:500]
    return m.group(1)


async def login(c, password=PASSWORD):
    r = await c.get("/admin/login")
    return await c.post("/admin/login", data={"csrf_token": csrf_of(r.text), "password": password})


async def logged_in(app):
    sec(app).set_password(PASSWORD)
    c = http(app)
    r = await login(c)
    assert r.status_code == 303 and r.headers["location"] == "/admin/", r.text
    return c


async def page_csrf(c, url="/admin/"):
    r = await c.get(url)
    assert r.status_code == 200, r.text[:300]
    return csrf_of(r.text)


async def test_no_session_redirects_to_login(env):
    async with running_app(make_settings(env)) as app:
        async with http(app) as c:
            for url in ("/admin/", "/admin/tokens", "/admin/audit", "/admin/settings", "/admin/unclassified"):
                r = await c.get(url)
                assert r.status_code == 303 and r.headers["location"] == "/admin/login"
            r = await c.post("/admin/tokens/new", data={"name": "x"})
            assert r.status_code == 403


async def test_login_cookie_flags_and_headers(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        async with http(app) as c:
            r = await login(c)
            cookie = r.headers["set-cookie"]
            assert "kura_session=" in cookie
            for flag in ("secure", "httponly", "samesite=strict", "path=/admin"):
                assert flag in cookie.lower()
            r = await c.get("/admin/")
            assert r.status_code == 200 and "Tableau de bord" in r.text
            h = r.headers
            assert h["x-frame-options"] == "DENY" and h["referrer-policy"] == "same-origin"
            assert "default-src 'self'" in h["content-security-policy"] and "unsafe" not in h["content-security-policy"]
            assert "max-age" in h["strict-transport-security"] and h["cache-control"] == "no-store"
            assert "<script>" not in r.text  # aucun script inline
            r = await c.get("/admin/static/htmx.min.js")
            assert r.status_code == 200 and "htmx" in r.text[:2000]


async def test_session_rotation_and_password_not_in_db(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        async with http(app) as c:
            await login(c)
            s1 = c.cookies.get("kura_session")
            await login(c)
            assert c.cookies.get("kura_session") != s1
        raw = (env.data / "kura.db").read_bytes() + (env.data / "kura.db-wal").read_bytes()
        assert PASSWORD.encode() not in raw
        assert b"$argon2id$" in raw


async def test_wrong_password_lockout_progressive(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        svc = app.state.services
        async with http(app) as c:
            for _ in range(5):
                r = await login(c, "mauvais mot de passe !!")
                assert r.status_code == 200 and "Identifiants invalides" in r.text
            r = await login(c)  # bon mot de passe, mais verrouillé
            assert r.status_code == 429
            assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='login_lockout'") == 1
            # expiration du verrou → nouvelle série → durée doublée
            svc.db.execute("UPDATE login_attempts SET ts = ?", (iso(utcnow() - dt.timedelta(minutes=16)),))
            assert sec(app).lockout_until("127.0.0.1") is None
            for _ in range(5):
                await login(c, "mauvais mot de passe !!")
            until = sec(app).lockout_until("127.0.0.1")
            assert until is not None and until - utcnow() > dt.timedelta(minutes=29)
        audit = svc.db.fetchall("SELECT status FROM audit_log WHERE tool_or_action='admin_login'")
        assert [r[0] for r in audit].count("failed") == 10 and "locked" in [r[0] for r in audit]


async def test_totp_flow(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings")
        r = await c.post("/admin/settings/totp/start", data={"csrf_token": csrf})
        assert r.status_code == 200 and "<svg" in r.text
        secret = re.search(r'id="totp-secret">([A-Z2-7]+)<', r.text).group(1)
        r = await c.post("/admin/settings/totp/confirm", data={"csrf_token": csrf, "code": "000000"})
        assert r.status_code == 400
        r = await c.post("/admin/settings/totp/start", data={"csrf_token": csrf})
        secret = re.search(r'id="totp-secret">([A-Z2-7]+)<', r.text).group(1)
        r = await c.post("/admin/settings/totp/confirm", data={"csrf_token": csrf, "code": pyotp.TOTP(secret).now()})
        assert r.status_code == 303 and sec(app).totp_enabled()
        await c.aclose()
        app.state.services.db.execute("UPDATE admin SET totp_last_step = NULL")
        async with http(app) as c2:
            r = await login(c2)
            assert r.headers["location"] == "/admin/totp"
            r = await c2.get("/admin/")  # session « totp » ≠ session complète
            assert r.status_code == 303
            r = await c2.get("/admin/totp")
            # champ reconnu par les gestionnaires de mots de passe (StrongBox…)
            assert 'id="totp" name="totp"' in r.text and 'autocomplete="one-time-code"' in r.text
            tcsrf = csrf_of(r.text)
            r = await c2.post("/admin/totp", data={"csrf_token": tcsrf, "totp": "123456"})
            assert "Code invalide" in r.text
            code = pyotp.TOTP(secret).now()
            r = await c2.post("/admin/totp", data={"csrf_token": tcsrf, "totp": code})
            assert r.status_code == 303 and r.headers["location"] == "/admin/"
            assert (await c2.get("/admin/")).status_code == 200
        # rejeu du même code refusé
        assert not sec(app).verify_totp(code)


async def test_post_without_csrf_is_403(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        for url in ("/admin/tokens/new", "/admin/settings", "/admin/logout", "/admin/alerts/1/ack"):
            r = await c.post(url, data={"name": "x"})
            assert r.status_code == 403, url
            r = await c.post(url, data={"csrf_token": "faux"})
            assert r.status_code == 403, url
        # Origin étrangère refusée même avec le bon jeton
        csrf = await page_csrf(c)
        r = await c.post("/admin/logout", data={"csrf_token": csrf}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        r = await c.post("/admin/logout", data={"csrf_token": csrf}, headers={"X-CSRF-Token": csrf})
        assert r.status_code == 303
        await c.aclose()


async def test_login_post_requires_login_csrf(env):
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        async with http(app) as c:
            r = await c.post("/admin/login", data={"password": PASSWORD})
            assert r.status_code == 403


async def test_agent_token_never_opens_admin(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok) as c:
            r = await c.get("/admin/")
            assert r.status_code == 403
        # même avec une session admin valide, un en-tête Authorization est refusé
        c = await logged_in(app)
        r = await c.get("/admin/", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403
        await c.aclose()


async def test_session_idle_and_absolute_timeout(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        db = app.state.services.db
        db.execute("UPDATE admin_sessions SET last_seen_at = ?", (iso(utcnow() - dt.timedelta(minutes=31)),))
        assert (await c.get("/admin/")).status_code == 303
        await c.aclose()
        c = await logged_in(app)
        db.execute("UPDATE admin_sessions SET created_at = ?", (iso(utcnow() - dt.timedelta(hours=9)),))
        assert (await c.get("/admin/")).status_code == 303
        await c.aclose()


async def test_token_shown_once_and_only_hash_stored(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        rid = svc.roles.create(
            "Lecteur test", "", set(), {("technical", "read"), ("personal", "read"), ("technical", "create")}
        )
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/tokens/new")
        r = await c.post(
            "/admin/tokens/new",
            data={
                "csrf_token": csrf,
                "name": "ava@claude",
                "agent": "ava",
                "llm": "claude",
                "roles": [str(rid)],
                "path_allow": "",
                "allow_folders": ["1. Projects", "2. Perso"],
                "path_deny": "2. Perso/Santé/**",
            },
        )
        assert r.status_code == 200
        plain = re.search(r'<pre id="tok" class="secret">(kura_[A-Za-z0-9_-]{43})</pre>', r.text).group(1)
        assert "claude mcp add --transport http kb" in r.text and "ne sera plus jamais affiché" in r.text
        lst = await c.get("/admin/tokens")
        assert plain not in lst.text and plain[5:13] in lst.text
        row = app.state.services.tokens.by_name("ava@claude")
        assert row["path_allow"] == '["1. Projects/**", "2. Perso/**"]'
        assert svc.roles.of_token(row["id"]) == [rid]
        await c.aclose()
        raw = b"".join(p.read_bytes() for p in env.data.glob("kura.db*"))
        assert plain.encode() not in raw
        assert row["token_hash"].encode() in raw
        # le jeton fonctionne
        async with mcp_client(app, plain) as m:
            err, d = await call(m, "whoami")
            assert d["roles"] == ["Lecteur test"]
            assert d["rights"] == {"Technical": ["read", "create"], "Personal": ["read"]}


async def test_token_defaults_are_safe(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        r = await c.get("/admin/tokens/new")
        csrf = csrf_of(r.text)
        r = await c.post(
            "/admin/tokens/new",
            data={
                "csrf_token": csrf,
                "name": "min@x",
                "agent": "min",
            },
        )
        # E61 : sans rôle coché, aucun droit (deny by default).
        row = app.state.services.tokens.by_name("min@x")
        assert app.state.services.roles.of_token(row["id"]) == []
        grants, caps = app.state.services.roles.access(row["id"])
        assert grants == frozenset() and caps == frozenset()
        r = await c.post("/admin/tokens/new", data={"csrf_token": csrf, "name": "bad name", "agent": "x"})
        assert r.status_code == 400 and "nom invalide" in r.text
        await c.aclose()


async def test_token_actions_revoke_suspend_rotate(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app)
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/tokens")
        r = await c.get(f"/admin/tokens/{tid}/confirm/revoke", headers={"HX-Request": "true"})
        assert "Révoquer définitivement" in r.text and 'name="csrf_token"' in r.text
        r = await c.post(f"/admin/tokens/{tid}/suspend", data={"csrf_token": csrf})
        assert r.status_code == 303
        assert (await rpc(app, tok, "tools/list")).status_code == 401
        r = await c.post(f"/admin/tokens/{tid}/reactivate", data={"csrf_token": csrf})
        async with mcp_client(app, tok) as m:
            assert not (await call(m, "whoami"))[0]
        r = await c.post(f"/admin/tokens/{tid}/rotate", data={"csrf_token": csrf})
        new = re.search(r'<pre id="tok" class="secret">(kura_[A-Za-z0-9_-]{43})</pre>', r.text).group(1)
        assert new != tok
        async with mcp_client(app, new) as m:
            assert not (await call(m, "whoami"))[0]
            r = await c.post(f"/admin/tokens/{tid}/revoke", data={"csrf_token": csrf})
            assert r.status_code == 303
            with pytest.raises(Exception):
                await m.call_tool("whoami", {})
        r = await c.post(f"/admin/tokens/{tid}/reactivate", data={"csrf_token": csrf})
        assert app.state.services.tokens.get(tid)["status"] == "revoked"
        actions = [
            r[0]
            for r in app.state.services.db.fetchall(
                "SELECT tool_or_action FROM audit_log WHERE kind='admin' ORDER BY id"
            )
        ]
        for a in ("token_suspend", "token_reactivate", "token_rotate", "token_revoke"):
            assert a in actions
        await c.aclose()


async def test_token_edit(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app)
        svc = app.state.services
        rid = svc.roles.create("Santé", "", set(), {("health", "read")})
        c = await logged_in(app)
        r = await c.get(f"/admin/tokens/{tid}/edit")
        csrf = csrf_of(r.text)
        r = await c.post(
            f"/admin/tokens/{tid}/edit",
            data={
                "csrf_token": csrf,
                "name": "agent@test",
                "agent": "agent",
                "roles": [str(rid)],
                "rate_per_min": "5",
            },
        )
        assert r.status_code == 303
        row = svc.tokens.get(tid)
        assert svc.roles.of_token(tid) == [rid] and row["rate_per_min"] == 5
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "search_notes", query="zorglubine")
            assert d["count"] == 1
        await c.aclose()


async def test_preview_equals_server_policy(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(
            app, sensitivities=["technical", "personal"], path_deny=["1. Projects/Memento/**"], can_write=True
        )
        c = await logged_in(app)
        preview_paths: list[str] = []
        page = 1
        while True:
            r = await c.get(f"/admin/tokens/{tid}/preview?page={page}")
            preview_paths += re.findall(r'<td class="path">([^<]+)</td>', r.text)
            if "suivante" not in r.text:
                break
            page += 1
        total = int(re.search(r'id="visible-count">(\d+)<', r.text).group(1))
        import html as h

        preview = {h.unescape(p) for p in preview_paths}
        assert len(preview) == total
        # oracle : politique appliquée au fichier courant pour chaque note du vault
        from kura.paths import resolve_note

        row = svc.tokens.get(tid)
        scope = app.state.admin.scope_of(row)
        expected = set()
        for rel, disk, _ in svc.vault.walk():
            nf = svc.vault.read_disk(rel, disk)
            if policy.visibility(scope, nf.facts()).allowed:
                expected.add(rel)
        assert preview == expected
        # et identique à ce que l'agent voit réellement
        async with mcp_client(app, tok) as m:
            seen, cursor = set(), None
            while True:
                args = {"folder": "", "recursive": True, "limit": 100}
                if cursor:
                    args["cursor"] = cursor
                err, d = await call(m, "list_notes", **args)
                seen |= {i["path"] for i in d["items"]}
                cursor = d["next_cursor"]
                if not cursor:
                    break
        assert seen == expected
        # tester un chemin
        r = await c.get(f"/admin/tokens/{tid}/preview", params={"test_path": env.files["health"]})
        assert "pas de lecture sur la catégorie health" in r.text
        r = await c.get(f"/admin/tokens/{tid}/preview", params={"test_path": env.files["frozen"]})
        assert "chemin dans path_deny" in r.text
        tid2, _ = make_token(app, name="w@test", sensitivities=["technical"], can_write=True)
        r = await c.get(f"/admin/tokens/{tid2}/preview", params={"test_path": env.files["frozen_str"]})
        assert "agent_edit" in r.text
        r = await c.get(f"/admin/tokens/{tid}/preview", params={"test_path": "../x.md"})
        assert "chemin refusé" in r.text
        await c.aclose()
        assert resolve_note  # import utilisé


async def test_xss_title_escaped_everywhere(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app)
        (env.vault / "<img src=x onerror=alert(1)>.md").write_text("pas de front matter")
        app.state.services.indexer.scan()
        async with mcp_client(app, tok) as m:
            await call(m, "read_note", path="XSS.md")
            await call(m, "flag_conflict", path="XSS.md", description="<script>alert('c')</script>")
        c = await logged_in(app)
        for url in (
            "/admin/unclassified",
            f"/admin/tokens/{tid}/preview",
            "/admin/audit",
            "/admin/conflicts",
            f"/admin/tokens/{tid}/preview?test_path=XSS.md",
        ):
            r = await c.get(url)
            assert r.status_code == 200
            assert "<script>alert" not in r.text and "<img src=x" not in r.text, url
        r = await c.get("/admin/conflicts")
        assert "&lt;script&gt;alert(" in r.text
        await c.aclose()


async def test_audit_screen_filters_detail_csv_commit(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app, can_write=True)
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "read_note", path=env.files["genki"])
            err, w = await call(
                m, "append_to_note", path=env.files["genki"], content="=cmd|' /C calc'!A0", expected_etag=d["etag"]
            )
        c = await logged_in(app)
        r = await c.get("/admin/audit", params={"token": tid, "tool": "append_to_note"})
        assert w["commit"][:8] in r.text and len(re.findall(r'<a href="/admin/audit/\d+">', r.text)) == 1
        r = await c.get("/admin/audit", params={"path": "Genki.md", "kind": "mcp"})
        assert len(re.findall(r'<a href="/admin/audit/\d+">', r.text)) == 2
        eid = re.search(r'<a href="/admin/audit/(\d+)">', r.text).group(1)
        r = await c.get(f"/admin/audit/{eid}")
        assert "Arguments (sans contenu)" in r.text
        r = await c.get("/admin/audit/export.csv", params={"kind": "mcp"})
        assert r.headers["content-type"].startswith("text/csv") and "append_to_note" in r.text
        assert "calc" not in r.text  # pas de contenu (seulement content_len)
        r = await c.get(f"/admin/commit/{w['commit']}", params={"path": env.files["genki"]})
        assert r.status_code == 200 and "KB-Tool: append_to_note" in r.text
        r = await c.get("/admin/commit/zzz")
        assert r.status_code == 404
        # lignes par page : valeur autorisée conservée dans la pagination, sinon défaut (100)
        r = await c.get("/admin/audit", params={"n": "25", "page": "1"})
        assert 'aria-current="true">25<' in r.text and 'name="n" value="25"' in r.text
        r = await c.get("/admin/audit", params={"n": "7"})
        assert 'aria-current="true">100<' in r.text
        r = await c.get("/admin/audit", params={"n": "1", "page": "2"})  # 1 hors liste : défaut
        assert "page 2 / 1" in r.text
        await c.aclose()


async def test_dashboard_unclassified_conflicts_alerts(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(app, can_write=True)
        async with mcp_client(app, tok) as m:
            await call(m, "read_note", path=env.files["genki"])
            await call(m, "read_note", path=env.files["health"])
            await call(m, "flag_conflict", path=env.files["genki"], description="Contradiction X")
        c = await logged_in(app)
        r = await c.get("/admin/")
        assert "agent@test" in r.text and "icloud_placeholder" in r.text
        assert "désactivés" in r.text  # trust_source_ip=false affiché
        csrf = csrf_of(r.text)
        aid = svc.db.scalar("SELECT id FROM alerts LIMIT 1")
        r = await c.post(f"/admin/alerts/{aid}/ack", data={"csrf_token": csrf})
        assert svc.db.scalar("SELECT acknowledged_at FROM alerts WHERE id=?", (aid,))
        r = await c.get("/admin/unclassified")
        for k in ("nofm", "badyaml", "unknown_sens", "no_sens"):
            assert env.files[k] in r.text
        assert "YAML invalide" in r.text
        r = await c.get("/admin/conflicts")
        assert "Contradiction X" in r.text
        cid = svc.db.scalar("SELECT id FROM conflicts")
        r = await c.post(
            f"/admin/conflicts/{cid}", data={"csrf_token": csrf, "status": "resolved", "admin_note": "corrigé"}
        )
        assert svc.db.scalar("SELECT status FROM conflicts WHERE id=?", (cid,)) == "resolved"
        await c.aclose()


async def test_settings_update_and_password_change(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings")
        base = {
            "csrf_token": csrf,
            "extra_excludes": "Archive/**",
            "inbox_dir": "0. Inbox-Agents",
            "rate_per_min": "30",
            "rate_per_day": "1000",
            "bytes_per_hour": "1000000",
            "breaker_notes": "50",
            "breaker_window_min": "10",
            "agent_allowed_cidrs": "198.51.100.0/24",
            "admin_allowed_cidrs": "198.51.100.0/24",
            "audit_retention_days": "365",
        }
        r = await c.post("/admin/settings", data=base)
        assert r.status_code == 303
        assert svc.runtime.default_limits().rate_per_min == 30 and "Archive/**" in svc.runtime.excludes()
        r = await c.post("/admin/settings", data=base | {"inbox_dir": "../x"})
        assert r.status_code == 400
        r = await c.post("/admin/settings", data=base | {"audit_retention_days": "5"})
        assert r.status_code == 400
        r = await c.post("/admin/settings", data=base | {"agent_allowed_cidrs": "pas-un-cidr"})
        assert r.status_code == 400
        r = await c.post(
            "/admin/settings/password", data={"csrf_token": csrf, "old": "faux", "new": "x" * 20, "confirm": "x" * 20}
        )
        assert r.status_code == 400
        r = await c.post(
            "/admin/settings/password", data={"csrf_token": csrf, "old": PASSWORD, "new": "court", "confirm": "court"}
        )
        assert r.status_code == 400 and "14" in r.text
        r = await c.post(
            "/admin/settings/password",
            data={
                "csrf_token": csrf,
                "old": PASSWORD,
                "new": "nouveau mot de passe long",
                "confirm": "nouveau mot de passe long",
            },
        )
        assert r.status_code == 303
        assert (await c.get("/admin/")).status_code == 303  # sessions invalidées
        await c.aclose()
        async with http(app) as c2:
            assert (await login(c2, "nouveau mot de passe long")).status_code == 303
        actions = {r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log WHERE kind='admin'")}
        assert {"settings_update", "password_change"} <= actions


async def test_admin_cidr_when_trusted(env):
    async with running_app(
        make_settings(env, server={"trust_source_ip": True, "admin_allowed_cidrs": ["10.9.0.0/16"]})
    ) as app:
        sec(app).set_password(PASSWORD)
        async with http(app, ip="127.0.0.1") as c:
            assert (await c.get("/admin/login")).status_code == 403
        async with http(app, ip="10.9.1.1") as c:
            assert (await c.get("/admin/login")).status_code == 200


async def test_admin_host_check(env):
    async with running_app(make_settings(env)) as app:
        async with http(app, base="https://evil.example:8444") as c:
            assert (await c.get("/admin/login")).status_code == 421


def test_cli_set_password_and_reset_totp(env, monkeypatch, capsys):
    import io

    from kura import cli

    settings = make_settings(env)
    monkeypatch.setenv("KURA_STORAGE__DATA_DIR", str(settings.storage.data_dir))
    monkeypatch.setattr("sys.stdin", io.StringIO("court\n"))
    assert cli.main(["admin", "set-password", "--stdin"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert cli.main(["admin", "set-password", "--stdin"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["admin", "set-password"]) == 2  # pas de TTY → refus
    from kura.db import Database

    db = Database(settings.storage.db_path)
    stored = db.scalar("SELECT password_hash FROM admin WHERE id=1")
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    db.execute("UPDATE admin SET totp_enabled=1, totp_secret='ABC'")
    assert cli.main(["admin", "reset-totp"]) == 0
    assert db.scalar("SELECT totp_enabled FROM admin WHERE id=1") == 0
    db.execute("INSERT INTO login_attempts (ip, ts, success) VALUES ('?', '2026-01-01T00:00:00.000Z', 0)")
    assert cli.main(["admin", "unlock"]) == 0
    assert db.scalar("SELECT COUNT(*) FROM login_attempts") == 0
    actions = {r[0] for r in db.fetchall("SELECT tool_or_action FROM audit_log")}
    assert actions >= {"password_set_cli", "totp_reset_cli", "login_unlock_cli"}


async def test_behind_reverse_proxy_public_port_443(env):
    """RP HTTPS (443) devant les DEUX portes : Host/Origin sans port acceptés, URL /mcp publique sans port."""
    s = make_settings(
        env,
        server={
            "public_hostnames": ["kura.example.tld"],
            "public_port": 443,
            "admin_hostnames": ["kura-admin.example.tld"],
            "admin_public_port": 443,
        },
    )
    assert s.server.allowed_origins() == ["https://kura.example.tld", "https://kura.example.tld:8443"]
    assert s.server.allowed_origins(admin=True) == [
        "https://kura-admin.example.tld",
        "https://kura-admin.example.tld:8444",
    ]
    assert s.server.public_url("/mcp") == "https://kura.example.tld/mcp"
    async with running_app(s) as app:
        sec(app).set_password(PASSWORD)
        origin = {"Origin": "https://kura-admin.example.tld"}
        async with http(app, base="https://kura-admin.example.tld", listen=8444) as c:
            r = await c.get("/admin/login")
            assert r.status_code == 200
            r = await c.post("/admin/login", data={"csrf_token": csrf_of(r.text), "password": PASSWORD}, headers=origin)
            assert r.status_code == 303
            csrf = await page_csrf(c, "/admin/tokens/new")
            r = await c.post(
                "/admin/tokens/new",
                headers=origin,
                data={
                    "csrf_token": csrf,
                    "name": "rp@test",
                    "agent": "rp",
                    "can_read": "on",
                    "sensitivities": ["technical"],
                },
            )
            assert r.status_code == 200 and "https://kura.example.tld/mcp" in r.text
            # l'origine publique MCP n'est pas une origine admin
            r = await c.post("/admin/logout", data={"csrf_token": csrf}, headers={"Origin": "https://kura.example.tld"})
            assert r.status_code == 403
        # le nom public MCP n'est pas accepté sur la porte admin
        async with http(app, base="https://kura.example.tld", listen=8444) as c:
            assert (await c.get("/admin/login")).status_code == 421


async def test_ports_are_separated(env):
    """/admin n'existe pas sur le port MCP, /mcp n'existe pas sur le port admin, autre port → 404."""
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        _, tok = make_token(app)
        async with _http(app) as c:  # port MCP
            for path in ("/admin/login", "/admin", "/admin/", "//admin/login", "/x"):
                assert (await c.get(path)).status_code == 404, path
            assert (await c.get("/healthz")).status_code == 200
        async with http(app, tok) as c:  # port admin
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert r.status_code == 404
            assert (await c.get("/healthz")).status_code == 200
        async with _http(app, base="https://kura.test:9999") as c:
            assert (await c.get("/healthz")).status_code == 404
        async with mcp_client(app, tok) as m:  # MCP fonctionne sur son port
            assert (await m.list_tools()).tools


def test_server_config_validation():
    from pydantic import ValidationError

    from kura.config import ServerConfig

    with pytest.raises(ValidationError):
        ServerConfig(port=8443, admin_port=8443)
    with pytest.raises(ValidationError):
        ServerConfig(tls_cert="/x.pem")
    assert ServerConfig().tls_cert is None


async def test_browser_form_post_sends_real_origin(env):
    """Régression : avec Referrer-Policy no-referrer, un navigateur envoie « Origin: null » sur un POST de
    formulaire (Fetch, « serializing a request origin ») → tout login refusé. same-origin garde la vraie origine."""
    async with running_app(make_settings(env)) as app:
        sec(app).set_password(PASSWORD)
        async with http(app) as c:
            r = await c.get("/admin/login")
            assert r.headers["referrer-policy"] not in ("no-referrer", "")
            r = await c.post(
                "/admin/login",
                data={"csrf_token": csrf_of(r.text), "password": PASSWORD},
                headers={"Origin": ADMIN_BASE},
            )
            assert r.status_code == 303
        async with http(app) as c:  # Origin: null reste refusée
            r = await c.get("/admin/login")
            r = await c.post(
                "/admin/login", data={"csrf_token": csrf_of(r.text), "password": PASSWORD}, headers={"Origin": "null"}
            )
            assert r.status_code == 403


async def test_dashboard_kpis_theme_and_icons(env):
    async with running_app(make_settings(env)) as app:
        _tid, tok = make_token(app)
        async with mcp_client(app, tok) as m:
            await call(m, "read_note", path=env.files["genki"])
            await call(m, "read_note", path=env.files["genki"])
            await call(m, "search_notes", query="genki")
        c = await logged_in(app)
        for period in ("24h", "7d", "n_importe_quoi"):
            r = await c.get("/admin/", params={"p": period})
            assert r.status_code == 200
            assert 'class="kpi-value">3<' in r.text  # 3 requêtes MCP
            assert "agent@test" in r.text and "read_note" in r.text and env.files["genki"] in r.text
            assert 'class="bar-ok"' in r.text and "<title>" in r.text
            assert "style=" not in r.text  # CSP : aucun style inline
        # bandeau trust_source_ip : plus en haut de chaque page, seulement sur « Administration »
        assert 'class="banner warn">Contrôles IP' not in r.text
        r = await c.get("/admin/settings")
        assert "<h1>Administration</h1>" in r.text and 'class="banner warn">Contrôles IP' in r.text
        # thème : auto par défaut, sinon posé côté serveur (pas de flash)
        assert "data-theme=" not in r.text.split(">", 2)[1] and 'data-theme-current="auto"' in r.text
        c.cookies.set("kura_theme", "dark")
        r = await c.get("/admin/settings")
        assert '<html lang="fr" data-theme="dark">' in r.text and 'data-theme-current="dark"' in r.text
        c.cookies.set("kura_theme", "<script>")
        r = await c.get("/admin/settings")
        assert '<html lang="fr">' in r.text
        for icon in ("icon.svg", "favicon.ico", "apple-touch-icon.png"):
            r = await c.get(f"/admin/static/{icon}")
            assert r.status_code == 200 and int(r.headers["content-length"]) > 500, icon
        await c.aclose()


def test_kpi_helpers():
    from kura.admin import kpi

    assert kpi.human_bytes(10) == "10 o" and kpi.human_bytes(2048) == "2,0 Ko"
    assert kpi.human_bytes(5 * 1024**3) == "5,0 Go"
    assert kpi._delta(5, 0) is None
    assert kpi._delta(15, 10) == {"pct": 50, "sign": "up"} and kpi._delta(10, 10)["sign"] == "flat"
    assert kpi._delta(5, 10)["sign"] == "down"
    assert kpi._percentile([], 0.95) == 0 and kpi._percentile([3, 1, 2], 0.5) == 2
    assert kpi._nice_max(0) == 4 and kpi._nice_max(7) == 10 and kpi._nice_max(12345) == 20000
    assert kpi.period_of("7d").key == "7d" and kpi.period_of(None).key == "24h"


async def test_unknown_admin_page_renders_html_error(env):
    # Bug 0.6.2 : une adresse inconnue sous /admin/ affichait {"detail":"Not Found"} (JSON brut).
    async with running_app(make_settings(env)) as app:
        async with http(app) as anon:
            r = await anon.get("/admin/nexistepas")
            assert r.status_code == 303 and r.headers["location"] == "/admin/login"  # session d'abord
        c = await logged_in(app)
        r = await c.get("/admin/nexistepas")
        assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
        assert "Introuvable" in r.text and "Retour au tableau de bord" in r.text and "detail" not in r.text
        r = await c.get("/admin/static/nexiste.css")  # les fichiers statiques gardent leur 404 brut
        assert r.status_code == 404


async def test_e73_delete_only_revoked_token_audit_keeps_name(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, plain = make_token(app, "vieux@test")
        async with mcp_client(app, plain) as m:
            await call(m, "list_folders")
        c = await logged_in(app)
        # actif : pas de bouton, et refus côté serveur
        r = await c.get("/admin/tokens")
        assert f"/admin/tokens/{tid}/confirm/delete" not in r.text
        csrf = await page_csrf(c, "/admin/tokens")
        r = await c.post(f"/admin/tokens/{tid}/delete", data={"csrf_token": csrf})
        assert r.status_code == 400 and "révoqué" in r.text
        assert svc.tokens.get(tid) is not None
        # révoqué : bouton, confirmation, suppression
        svc.tokens.revoke(tid)
        r = await c.get("/admin/tokens")
        assert f"/admin/tokens/{tid}/confirm/delete" in r.text
        r = await c.get(f"/admin/tokens/{tid}/confirm/delete")
        assert r.status_code == 200 and "Supprimer" in r.text and "vieux@test" in r.text
        r = await c.post(f"/admin/tokens/{tid}/delete", data={"csrf_token": csrf})
        assert r.status_code == 303 and r.headers["location"] == "/admin/tokens?ok=deleted"
        assert svc.tokens.get(tid) is None
        assert "vieux@test" not in (await c.get("/admin/tokens")).text
        # l'audit garde l'historique et le nom ; la suppression est tracée
        rows = svc.db.fetchall("SELECT tool_or_action, token_name FROM audit_log WHERE token_id=?", (tid,))
        assert ("list_folders", "vieux@test") in {tuple(r) for r in rows}
        assert svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='token_delete'") == 1
        # le jeton supprimé ne s'authentifie plus, et son nom redevient libre
        r = await rpc(app, plain, "tools/list")
        assert r.status_code == 401
        make_token(app, "vieux@test", roles=[])
