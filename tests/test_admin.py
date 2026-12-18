"""Administration (E77) : service du front React sous /admin/, séparation des ports, CLI, helpers.

Les comportements de l'administration (sessions, TOTP, jetons, réglages…) sont testés sur l'API JSON
dans test_admin_api.py ; les parcours dans le navigateur dans web/e2e (Playwright).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kura.admin import help as help_text
from kura.admin import spa
from tests.conftest import make_settings
from tests.helpers import ADMIN_BASE, make_token, mcp_client, running_app
from tests.helpers import http as _http

PASSWORD = "correct horse battery staple"
WEB_SRC = Path(__file__).resolve().parents[1] / "web" / "src"


def http(app, token=None, **kw):
    """Client du port ADMIN (8444) ; le port MCP n'expose pas /admin."""
    kw.setdefault("base", ADMIN_BASE)
    return _http(app, token, **kw)


@pytest.fixture
def dist(tmp_path, monkeypatch):
    """Front « construit » factice : le service ne dépend pas de Node dans les tests Python."""
    d = tmp_path / "web"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text(
        '<!doctype html><html lang="fr"><head><script src="/admin/theme.js"></script>'
        '<script type="module" src="/admin/assets/index-abc123.js"></script></head>'
        '<body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    (d / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (d / "theme.js").write_text("(()=>{})()", encoding="utf-8")
    (d / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    monkeypatch.setattr(spa, "web_dir", lambda: d)
    return d


async def test_e77_spa_served_with_fallback_and_cache(env, dist):
    async with running_app(make_settings(env)) as app:
        async with http(app) as c:
            r = await c.get("/admin")
            assert r.status_code == 307 and r.headers["location"] == "/admin/"
            # Toute page de l'admin renvoie le front (navigation côté client, page 404 comprise).
            for path in ("/admin/", "/admin/tokens", "/admin/audit/12", "/admin/nexistepas", "/admin/login"):
                r = await c.get(path)
                assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), path
                assert '<div id="root">' in r.text
                assert r.headers["cache-control"] == "no-store"
                csp = r.headers["content-security-policy"]
                assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "default-src 'self'" in csp
                assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "same-origin"
            r = await c.get("/admin/assets/index-abc123.js")
            assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
            assert (await c.get("/admin/assets/nexiste.js")).status_code == 404  # pas de repli sur index.html
            r = await c.get("/admin/theme.js")
            assert r.status_code == 200 and "javascript" in r.headers["content-type"]
            assert r.headers["cache-control"] == "no-store"
            assert (await c.get("/admin/icon.svg")).status_code == 200
            # L'API inconnue reste en JSON, jamais le front.
            r = await c.get("/admin/api/v1/nexiste")
            assert r.status_code in (401, 404) and r.headers["content-type"].startswith("application/json")


async def test_e77_spa_page_keeps_admin_guard(env, dist):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, base="https://evil.example:8444") as c:
            assert (await c.get("/admin/")).status_code == 421
            assert (await c.get("/admin")).status_code == 421
        async with http(app, tok) as c:  # un jeton d'agent n'ouvre jamais l'administration
            r = await c.get("/admin/")
            assert r.status_code == 403 and "root" not in r.text


async def test_e77_front_not_built_placeholder(env, tmp_path, monkeypatch):
    monkeypatch.setattr(spa, "web_dir", lambda: tmp_path / "absent")
    async with running_app(make_settings(env)) as app:
        async with http(app) as c:
            r = await c.get("/admin/")
            assert r.status_code == 200 and "make web" in r.text


async def test_admin_host_check(env):
    async with running_app(make_settings(env)) as app:
        async with http(app, base="https://evil.example:8444") as c:
            assert (await c.get("/admin/login")).status_code == 421
            assert (await c.get("/admin/api/v1/auth/session")).status_code == 421


async def test_ports_are_separated(env, dist):
    """/admin n'existe pas sur le port MCP, /mcp n'existe pas sur le port admin, autre port → 404."""
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with _http(app) as c:  # port MCP
            for path in ("/admin/login", "/admin", "/admin/", "//admin/login", "/admin/api/v1/meta", "/x"):
                assert (await c.get(path)).status_code == 404, path
            assert (await c.get("/healthz")).status_code == 200
        async with http(app, tok) as c:  # port admin
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert r.status_code == 404
            assert (await c.get("/api/v1/tools")).status_code == 404
            assert (await c.get("/healthz")).status_code == 200
        async with _http(app, base="https://kura.test:9999") as c:
            assert (await c.get("/healthz")).status_code == 404
        async with mcp_client(app, tok) as m:  # MCP fonctionne sur son port
            assert (await m.list_tools()).tools


async def test_browser_post_sends_real_origin(env):
    """Régression 0.2.1 : avec Referrer-Policy no-referrer, un navigateur envoie « Origin: null »."""
    async with running_app(make_settings(env)) as app:
        app.state.admin_core.sec.set_password(PASSWORD)
        for origin, expected in ((ADMIN_BASE, 200), ("null", 403), ("https://evil.example", 403)):
            async with http(app) as c:
                r = await c.get("/admin/api/v1/auth/session")
                assert r.headers["referrer-policy"] not in ("no-referrer", "")
                r = await c.post(
                    "/admin/api/v1/auth/login",
                    json={"password": PASSWORD},
                    headers={"Origin": origin, "X-CSRF-Token": r.json()["login_csrf"]},
                )
                assert r.status_code == expected, (origin, r.text)


def _web_sources() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(WEB_SRC.rglob("*.ts*")))


@pytest.mark.skipif(not WEB_SRC.is_dir(), reason="sources du front absentes")
def test_e77_front_help_keys_exist():
    """Chaque bulle « i » du front a son texte dans help.py (source unique, servie par /meta)."""
    code = _web_sources()
    keys = set(re.findall(r"<(?:Info|Lbl)\b[^>]*?\bk=[\"']([a-z0-9_]+)[\"']", code))
    assert len(keys) > 40, keys
    missing = sorted(k for k in keys if k not in help_text.HELP)
    assert not missing, missing


@pytest.mark.skipif(not WEB_SRC.is_dir(), reason="sources du front absentes")
def test_e77_front_calls_only_the_admin_api():
    """Le front ne parle qu'à /admin/api/v1 : aucune URL absolue, aucun CDN, aucun style ou script inline."""
    code = _web_sources()
    assert not re.search(r"https?://", code.replace("http://www.w3.org/2000/svg", "")), "URL absolue dans le front"
    assert "style={{" not in code and 'style="' not in code  # CSP style-src 'self'
    assert re.findall(r"fetch\(", code) == ["fetch("]  # un seul point d'appel : lib/api.ts
    api = (WEB_SRC / "lib" / "api.ts").read_text(encoding="utf-8")
    assert "/admin/api/v1" in api and "fetch(" in api
    index = (WEB_SRC.parent / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*>\s*</script>", index) and "<script>" not in index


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


def test_server_config_validation():
    from pydantic import ValidationError

    from kura.config import ServerConfig

    with pytest.raises(ValidationError):
        ServerConfig(port=8443, admin_port=8443)
    with pytest.raises(ValidationError):
        ServerConfig(tls_cert="/x.pem")
    assert ServerConfig().tls_cert is None


def test_kpi_helpers():
    from kura.admin import kpi

    assert kpi.human_bytes(10) == "10 o" and kpi.human_bytes(2048) == "2,0 Ko"
    assert kpi.human_bytes(5 * 1024**3) == "5,0 Go"
    assert kpi._delta(5, 0) is None
    assert kpi._delta(15, 10) == {"pct": 50, "sign": "up"} and kpi._delta(10, 10)["sign"] == "flat"
    assert kpi._delta(5, 10)["sign"] == "down"
    assert kpi._percentile([], 0.95) == 0 and kpi._percentile([3, 1, 2], 0.5) == 2
    # E101 : haut d'axe divisible en 4 intervalles entiers (5 lignes de grille)
    assert kpi._nice_max(0) == 4 and kpi._nice_max(7) == 8 and kpi._nice_max(12345) == 16000
    assert kpi._nice_max(363) == 400 and kpi._nice_max(81) == 120 and kpi._nice_max(100) == 120
    assert kpi.period_of("7d").key == "7d" and kpi.period_of(None).key == "24h"
    assert kpi._pct(1, 3) == 33.3 and kpi._pct(1, 0) == 0.0


def test_e101_note_title_folder_and_human_duration():
    from kura.admin import kpi
    from kura.admin.core import human_duration

    assert kpi.note_title_folder("2. Areas/Apps/Kura/Kura - Admin.md") == ("Kura - Admin", "2. Areas/Apps/Kura")
    assert kpi.note_title_folder("Racine.md") == ("Racine", "")
    assert kpi.note_title_folder("docs:guides/x.md") == ("x", "docs:guides")
    assert kpi.note_title_folder("docs:x.md") == ("x", "docs:")
    assert human_duration(0) == "0 min" and human_duration(5 * 3600 + 49 * 60 + 12) == "5 h 49 min"
    assert human_duration(2 * 86400 + 3 * 3600) == "2 j 3 h" and human_duration(-5) == "0 min"


def test_e101_alert_view_links():
    from kura.admin.core import alert_view

    names = {"t1": "Classy"}
    a = alert_view({"kind": "read_watch", "token_id": "t1", "detail": "x"}, names)
    assert a["subject"] == "Classy" and a["link"] == {"to": "audit", "token": "t1"}
    detail = (
        "retour en arrière possible : 2. Areas/Note — 2 ligne(s) écrite(s) par agent (commit abc1234) "
        "ont disparu dans une modification faite hors de Kura ; l'ancienne version reste dans git"
    )
    a = alert_view({"kind": "git_revert", "token_id": None, "detail": detail.replace("Note", "Note.md")}, names)
    assert a["subject"] == "Note" and a["link"] == {"to": "commit", "sha": "abc1234", "path": "2. Areas/Note.md"}
    a = alert_view({"kind": "git_revert", "token_id": None, "detail": "autre texte"}, names)
    assert a["subject"] is None and a["link"] is None
    assert alert_view({"kind": "index_error", "token_id": None, "detail": ""}, names)["link"] is None
