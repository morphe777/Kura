"""0.4 : API REST commune au MCP (E55), catalogue des catégories (E50), arborescence et écriture
libre (E52/E53), Inbox (E56), Telegram (E57), bulles d'aide (E58). Un test par règle, ID dans le nom."""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest

from kura.admin import help as help_text
from kura.categories import CategoryError, effective
from kura.notify import Notifier, NotifyError, check_inbox, folder_anomalies, render_report, report_kpis
from kura.roles import RoleError
from kura.tokens import TokenError, TokenSpec
from tests.conftest import make_settings
from tests.helpers import ADMIN_BASE, call, http, make_token, mcp_client, running_app
from tests.test_admin import logged_in, page_csrf


def audit_rows(app, action: str) -> list[dict]:
    return [
        dict(r)
        for r in app.state.services.db.fetchall(
            "SELECT * FROM audit_log WHERE tool_or_action = ? ORDER BY id", (action,)
        )
    ]


# -- E55 : API REST = MCP ---------------------------------------------------------------------


async def test_e55_rest_lists_allowed_tools_with_schema(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok) as c:
            r = await c.get("/api/v1/tools")
        assert r.status_code == 200
        tools = {t["name"]: t for t in r.json()["tools"]}
        assert "read_note" in tools and "edit_note" not in tools  # lecture seule par défaut
        assert tools["search_notes"]["input_schema"]["properties"]["query"]["type"] == "string"
        assert "query" in tools["search_notes"]["input_schema"]["required"]


async def test_e55_rest_and_mcp_same_result_and_one_audit_line_each(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok) as c:
            r = await c.post("/api/v1/tools/read_note", json={"path": env.files["genki"]})
        assert r.status_code == 200 and r.headers["x-request-id"]
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "read_note", path=env.files["genki"])
        assert not err and d == r.json()
        rows = audit_rows(app, "read_note")
        assert [x["channel"] for x in rows] == ["api", "mcp"]
        assert all(x["kind"] == "mcp" and x["status"] == "ok" for x in rows)


@pytest.mark.parametrize(
    ("tool", "body", "status", "code"),
    [
        ("read_note", {"path": "Nulle part.md"}, 404, "not_found"),
        ("read_note", {"path": "x.md", "intrus": 1}, 400, "invalid_argument"),
        ("search_notes", {}, 400, "invalid_argument"),
        ("edit_note", {"path": "a.md", "old_text": "a", "new_text": "b", "expected_etag": "0" * 64}, 403, "forbidden"),
        ("delete_note", {"path": "a.md"}, 403, "forbidden"),
        ("read_note", "pas un objet", 400, "invalid_argument"),
    ],
)
async def test_e55_rest_error_mapping(env, tool, body, status, code):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok) as c:
            r = await c.post(f"/api/v1/tools/{tool}", json=body)
        assert r.status_code == status and r.json()["error"] == code
        assert audit_rows(app, tool)[-1]["status"] == code


async def test_e55_rest_invalid_json_and_auth(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app) as c:
            r = await c.get("/api/v1/tools")
            assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
        async with http(app, tok) as c:
            r = await c.post("/api/v1/tools/whoami", content=b"{oups", headers={"content-type": "application/json"})
            assert r.status_code == 400 and r.json()["error"] == "invalid_argument"
            r = await c.get("/api/v1/inconnu")
            assert r.status_code == 404
            r = await c.get("/api/v1/tools?token=kura_x")
            assert r.status_code == 400 and r.json()["error"] == "token_in_query"


async def test_e55_rest_not_on_admin_port(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with http(app, tok, base=ADMIN_BASE) as c:
            r = await c.get("/api/v1/tools")
        assert r.status_code == 404


async def test_e55_rest_rate_limit_retry_after(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, rate_per_min=2)
        async with http(app, tok) as c:
            for _ in range(2):
                assert (await c.post("/api/v1/tools/whoami", json={})).status_code == 200
            r = await c.post("/api/v1/tools/whoami", json={})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


async def test_e55_mcp_invalid_args_still_audited_once(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as m:
            r = await m.call_tool("search_notes", {"limit": "beaucoup"})
        assert r.is_error
        rows = audit_rows(app, "search_notes")
        assert len(rows) == 1 and rows[0]["status"] == "invalid_argument"


# -- E50 : catalogue des catégories -------------------------------------------------------------


async def test_e50_new_category_makes_notes_visible_only_to_tokens_that_check_it(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app, sensitivities=["technical"])
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "read_note", path=env.files["unknown_sens"])
            assert err and d["error"] == "not_found"  # « public » hors catalogue : invisible
        assert svc.indexer.counts()["unclassified"] >= 1
        before = svc.indexer.counts()["unclassified"]
        svc.categories.create("public", "Public", "Ouvert à tous", 0)
        assert svc.indexer.counts()["unclassified"] == before - 1
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "read_note", path=env.files["unknown_sens"])
            assert err  # catégorie au catalogue, mais pas cochée sur ce jeton
        _, tok2 = make_token(app, "pub@test", sensitivities=["public"])
        async with mcp_client(app, tok2) as m:
            err, d = await call(m, "read_note", path=env.files["unknown_sens"])
            assert not err and d["category"] == "public"
            err, cats = await call(m, "list_categories")
        by = {c["name"].lower(): c for c in cats["categories"]}
        assert by["public"]["your_rights"] == ["read"] and not by["health"]["your_rights"]
        assert by["health"]["level"] == 4
        # La description sert de contexte au classifier : elle doit remonter telle quelle.
        assert by["public"]["description"] == "Ouvert à tous"


async def test_e50_token_rejects_category_outside_catalog(env):
    async with running_app(make_settings(env)) as app:
        # E61 : les catégories vivent dans les rôles ; un rôle refuse une catégorie hors catalogue.
        with pytest.raises(RoleError, match="catégorie inconnue"):
            make_token(app, sensitivities=["secret"])
        app.state.services.categories.create("Secret", "Secret", level=4)
        make_token(app, "s@test", sensitivities=["secret"])
    with pytest.raises(TokenError):
        TokenSpec(name="x", agent="x", roles=[99]).validate(known_roles={1})


async def test_e50_delete_refused_while_used_and_replaced_by(env):
    async with running_app(make_settings(env)) as app:
        cats = app.state.services.categories
        with pytest.raises(CategoryError, match="encore utilisée"):
            cats.delete("health")  # des notes la portent
        cats.create("sante", "Santé (nouveau nom)", level=4)
        cats.update("health", "Santé", "ancienne", 4, "sante")
        with pytest.raises(CategoryError, match="encore utilisée"):
            cats.delete("sante")  # « health » pointe vers elle
        with pytest.raises(CategoryError, match="elle-même"):
            cats.update("sante", "x", "", 4, "sante")
        with pytest.raises(CategoryError, match="nom technique invalide"):
            cats.create("Bad Name", "x")
        cats.create("vide", "Vide")
        cats.delete("vide")
        assert "vide" not in cats.names()
        _, tok = make_token(app, sensitivities=["health"])
        async with mcp_client(app, tok) as m:
            _, d = await call(m, "list_categories")
        assert {c["name"]: c for c in d["categories"]}["Health"]["replaced_by"] == "sante"


async def test_e70_create_note_has_no_category_argument(env):
    """E70 (remplace E50/E62 « sensitivity seulement si celle du dossier ») : un agent ne choisit jamais
    la catégorie, l'argument n'existe plus ; kura_category par front matter libre est refusé."""
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, can_create=True, sensitivities=["technical"])
        async with mcp_client(app, tok) as m:
            schema = next(t for t in (await m.list_tools()).tools if t.name == "create_note").input_schema
            assert "sensitivity" not in schema["properties"] and "frontmatter" in schema["properties"]
            err, d = await call(m, "create_note", title="X", content="y", frontmatter={"kura_category": "technical"})
            assert err and d["error"] == "forbidden"


# -- E53 : arborescence -------------------------------------------------------------------------


def test_e53_effective_category_is_inherited():
    assigned = {"2. Perso": "personal", "2. Perso/Santé": "health", "docs:guides": "technical"}
    assert effective("2. Perso/Santé/Maladies", assigned) == ("health", "2. Perso/Santé")
    assert effective("2. Perso/Famille", assigned) == ("personal", "2. Perso")
    assert effective("docs:guides/a", assigned) == ("technical", "docs:guides")
    assert effective("3. Finance", assigned) == (None, None)


async def test_e53_list_folders_hides_names_outside_token_categories(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        (env.vault / "2. Perso" / "Santé" / "Maladies").mkdir()
        (env.vault / "6. Vide").mkdir()
        svc.indexer.scan()
        svc.folders.set_many({"2. Perso/Santé": "health", "6. Vide": "technical"})
        _, tok = make_token(app, sensitivities=["technical", "personal"])
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "list_folders")
        assert not err
        paths = {f["path"] for f in d["folders"]}
        assert "6. Vide" in paths  # aucune note, mais le jeton lit cette catégorie
        assert "2. Perso" in paths  # contient une note visible
        assert not any("Santé" in p for p in paths)  # nom d'un dossier santé jamais révélé
        assert "3. Finance" not in paths and "Templates" not in paths
        assert all(f["can_create"] is False for f in d["folders"])  # pas le droit de création
        _, htok = make_token(app, "h@test", sensitivities=["health"])
        async with mcp_client(app, htok) as m:
            _, d = await call(m, "list_folders")
        paths = {f["path"]: f for f in d["folders"]}
        assert paths["2. Perso/Santé/Maladies"]["category"] == "Health"  # héritée, nom canonique


async def test_e52_create_note_in_chosen_folder(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.folders.set_many({"2. Perso/Santé": "health"})
        _, tok = make_token(app, can_create=True, sensitivities=["technical", "personal"])
        async with mcp_client(app, tok) as m:
            err, d = await call(m, "create_note", title="Idée", content="x", folder="1. Projects/Genki")
            assert not err and d["path"] == "1. Projects/Genki/Idée.md"
            err, d = await call(m, "create_note", title="Idée", content="x", folder="1. Projects/Genki/")
            assert not err and d["path"] == "1. Projects/Genki/Idée-2.md"
            # dossier dont le jeton ne voit pas le nom : comme s'il n'existait pas
            err, d = await call(m, "create_note", title="X", content="x", folder="2. Perso/Santé")
            assert err and d["error"] == "not_found"
            err, d = await call(m, "create_note", title="X", content="x", folder="Nulle/Part")
            assert err and d["error"] == "not_found"
            err, d = await call(m, "create_note", title="X", content="x", folder="../dehors")
            assert err and d["error"] == "invalid_path"
            err, d = await call(m, "create_note", title="Sans dossier", content="x")
            assert not err and d["path"].startswith("0. Inbox-Agents/")
        assert (env.vault / "1. Projects" / "Genki" / "Idée.md").exists()


async def test_e52_create_respects_path_deny(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, can_create=True, path_deny=["1. Projects/Memento/**"])
        async with mcp_client(app, tok) as m:
            _, d = await call(m, "list_folders")
            assert "1. Projects/Memento" not in {f["path"] for f in d["folders"]}
            err, d = await call(m, "create_note", title="X", content="x", folder="1. Projects/Memento")
        assert err and d["error"] == "not_found"


async def test_e53_anomalies_note_vs_folder_category(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.folders.set_many({"2. Perso": "personal"})
        a = folder_anomalies(svc)
        mism = {m["path"]: m for m in a["mismatch"]}
        assert mism[env.files["health"]]["folder"] == "Personal" and mism[env.files["health"]]["note"] == "health"
        assert env.files["journal"] not in mism
        assert {"path": "3. Finance"} in a["unclassified_folders"]
        with pytest.raises(CategoryError):
            svc.folders.set_many({"x": "inconnue"})
        assert svc.folders.set_many({"2. Perso": None}) == 1


# -- E56 : Inbox --------------------------------------------------------------------------------


async def test_e56_inbox_alert_over_threshold(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.runtime.validate_and_save({"inbox_alert_threshold": 1})
        assert check_inbox(svc) == 1
        assert not [a for a in svc.alerts.open_alerts() if a["kind"] == "inbox_backlog"]
        (env.vault / "0. Inbox-Agents" / "Deux.md").write_text("---\nsensitivity: technical\n---\nx\n")
        svc.indexer.scan()
        assert check_inbox(svc) == 2
        check_inbox(svc)  # dédupliquée
        assert len([a for a in svc.alerts.open_alerts() if a["kind"] == "inbox_backlog"]) == 1


# -- E57 : Telegram -----------------------------------------------------------------------------

BOT = "123456789:" + "A" * 35


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail = False

    def __call__(self, token: str, chat: str, text: str) -> None:
        if self.fail:
            raise NotifyError("HTTP 502")
        self.sent.append((token, chat, text))


async def test_e57_alerts_pushed_once_and_failure_signalled_once(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        fake = FakeSender()
        n = Notifier(svc, fake)
        svc.alerts.raise_alert("git_failure", "avant activation")
        n.save(enabled=True, chat_id="42", token=BOT, alerts=True, report=True, weekday=0, hour=9)
        assert n.push_alerts() == 0  # l'existant n'est pas renvoyé en rafale
        svc.alerts.raise_alert("git_failure", "après <activation>")
        assert n.push_alerts() == 1 and n.push_alerts() == 0
        assert fake.sent[0][:2] == (BOT, "42") and "&lt;activation&gt;" in fake.sent[0][2]
        fake.fail = True
        svc.alerts.raise_alert("index_error", "x")
        assert n.push_alerts() == 0 and n.push_alerts() == 0  # relancé à chaque passage
        fails = [a for a in svc.alerts.open_alerts() if a["kind"] == "notify_failure"]
        assert len(fails) == 1  # premier échec signalé une seule fois
        fake.fail = False
        assert n.push_alerts() == 2  # l'alerte en attente + notify_failure


async def test_e57_weekly_report_due_once_per_week(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        fake = FakeSender()
        n = Notifier(svc, fake)
        n.save(enabled=True, chat_id="42", token=BOT, alerts=False, report=True, weekday=0, hour=9)
        tz = dt.timezone(dt.timedelta(hours=1))
        monday_8 = dt.datetime(2026, 12, 28, 8, 0, tzinfo=tz)  # semaine 53, jour piège de fin d'année
        assert not n.weekly_report(monday_8)
        assert n.weekly_report(monday_8.replace(hour=9, minute=5))
        assert not n.weekly_report(monday_8.replace(hour=23, minute=59))
        assert n.weekly_report(dt.datetime(2027, 1, 4, 9, 0, tzinfo=tz))  # semaine suivante
        assert len(fake.sent) == 2 and "rapport hebdomadaire" in fake.sent[0][2]
        fake.fail = True
        assert not n.weekly_report(dt.datetime(2027, 1, 11, 10, 0, tzinfo=tz))
        assert n.weekly_report(dt.datetime(2027, 1, 11, 10, 15, tzinfo=tz)) is False  # toujours en échec
        fake.fail = False
        assert n.weekly_report(dt.datetime(2027, 1, 11, 10, 30, tzinfo=tz))  # relancé, puis fait


async def test_e57_report_kpis_and_render(env):
    async with running_app(make_settings(env)) as app:
        k = report_kpis(app.state.services)
        assert k["unclassified"] >= 5 and k["inbox"] == 1
        text = render_report(k)
        assert "<b>Anomalies</b>" in text and "notes non classées" in text and len(text) < 3900


async def test_e57_config_validation(env):
    async with running_app(make_settings(env)) as app:
        n = Notifier(app.state.services, FakeSender())
        with pytest.raises(ValueError, match="jeton du bot et chat_id"):
            n.save(enabled=True, chat_id="", token=None, alerts=True, report=True, weekday=0, hour=9)
        with pytest.raises(ValueError, match="jeton de bot invalide"):
            n.save(enabled=False, chat_id="1", token="nope", alerts=True, report=True, weekday=0, hour=9)
        with pytest.raises(ValueError, match="chat_id invalide"):
            n.save(enabled=False, chat_id="abc", token=None, alerts=True, report=True, weekday=0, hour=9)
        with pytest.raises(NotifyError, match="non configuré"):
            n.send("x")


async def test_e57_admin_never_shows_bot_token(env):
    async with running_app(make_settings(env)) as app:
        fake = FakeSender()
        app.state.notifier.sender = fake
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings")
        data = {
            "csrf_token": csrf,
            "telegram_enabled": "on",
            "telegram_alerts": "on",
            "telegram_bot_token": BOT,
            "telegram_chat_id": "42",
            "report_weekday": "4",
            "report_hour": "18",
        }
        r = await c.post("/admin/settings/telegram", data=data)
        assert r.status_code == 303, r.text[:500]
        r = await c.get("/admin/settings")
        assert BOT not in r.text and "configuré …" + BOT[-4:] in r.text
        r = await c.post("/admin/settings/telegram/test", data={"csrf_token": csrf})
        assert r.status_code == 303 and fake.sent[-1][2].startswith("<b>Kura</b>")
        r = await c.post("/admin/settings/telegram/report", data={"csrf_token": csrf})
        assert r.status_code == 303 and "rapport hebdomadaire" in fake.sent[-1][2]
        fake.fail = True
        r = await c.post("/admin/settings/telegram/test", data={"csrf_token": csrf})
        assert r.status_code == 502 and "HTTP 502" in r.text
        r = await c.post("/admin/settings/telegram/forget", data={"csrf_token": csrf})
        assert r.status_code == 303
        assert not app.state.services.db.get_setting("telegram_bot_token")
        assert all(BOT not in json.dumps(row["args_json"]) for row in audit_rows(app, "telegram_update"))


# -- E50 / E53 : écrans d'administration --------------------------------------------------------


async def test_e50_admin_categories_crud(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/categories")
        r = await c.post(
            "/admin/categories",
            data={"csrf_token": csrf, "name": "famille", "label": "Famille", "level": "2", "description": "d"},
        )
        assert r.status_code == 303
        r = await c.post("/admin/categories", data={"csrf_token": csrf, "name": "Bad!", "label": "x"})
        assert r.status_code == 400 and "nom technique invalide" in r.text
        # E60 : nom technique vide → dérivé du libellé ; la casse ne crée pas de doublon
        r = await c.post("/admin/categories", data={"csrf_token": csrf, "name": "", "label": "Sécurité Sensible 2"})
        assert r.status_code == 303 and "Securite-Sensible-2" in app.state.services.categories.names()
        r = await c.post("/admin/categories", data={"csrf_token": csrf, "name": "FAMILLE", "label": "x"})
        assert r.status_code == 400 and "existe déjà" in r.text
        r = await c.get("/admin/categories/famille/edit", headers={"HX-Request": "true"})
        assert r.status_code == 200 and 'action="/admin/categories/famille"' in r.text
        r = await c.post(
            "/admin/categories/famille",
            data={"csrf_token": csrf, "label": "Famille proche", "level": "3", "replaced_by": ""},
        )
        assert r.status_code == 303
        r = await c.get("/admin/categories")
        assert "Famille proche" in r.text and "/admin/categories/famille/edit" in r.text
        r = await c.get("/admin/categories/famille/confirm-delete")
        assert r.status_code == 200 and "/admin/categories/famille/delete" in r.text
        r = await c.post("/admin/categories/health/delete", data={"csrf_token": csrf})
        assert r.status_code == 400 and "encore utilisée" in r.text
        r = await c.post("/admin/categories/famille/delete", data={"csrf_token": csrf})
        assert r.status_code == 303
        assert "famille" not in app.state.services.categories.names()


async def test_e69_long_category_description_admin_and_mcp(env):
    """E69 : description jusqu'à 10 000 caractères, multiligne, rendue telle quelle par list_categories."""
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        c = await logged_in(app)
        r = await c.get("/admin/categories/new", headers={"HX-Request": "true"})
        assert '<textarea id="m-desc" name="description"' in r.text and 'maxlength="10000"' in r.text
        csrf = await page_csrf(c, "/admin/categories")
        body = "Contient : santé, soins.\r\nExclut : sport.\r\n" + "x" * (10_000 - 60)
        r = await c.post(
            "/admin/categories",
            data={"csrf_token": csrf, "name": "soins", "label": "Soins", "level": "3", "description": body},
        )
        assert r.status_code == 303
        stored = svc.categories.get("soins").description
        assert "\r" not in stored and stored.startswith("Contient : santé, soins.\nExclut : sport.\n")
        with pytest.raises(CategoryError, match="10000 caractères max"):
            svc.categories.update("soins", "Soins", "y" * 10_001, 3, None)
        svc.categories.update("soins", "Soins", "y" * 10_000, 3, None)
        _, tok = make_token(app, "cls@test", sensitivities=["soins"])
        async with mcp_client(app, tok) as m:
            _, cats = await call(m, "list_categories")
        by = {x["name"]: x for x in cats["categories"]}
        assert by["soins"]["description"] == "y" * 10_000
        r = await c.get("/admin/categories")
        assert 'class="meta clamp"' in r.text


async def test_e53_admin_folders_page_and_save(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        r = await c.get("/admin/folders")
        assert r.status_code == 200 and "Dossiers sans catégorie" in r.text
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
        r = await c.post("/admin/folders", data={"csrf_token": csrf, "cat:2. Perso": "personal", "cat:3. Finance": ""})
        assert r.status_code == 303
        r = await c.get("/admin/folders")
        assert "Notes hors catégorie de leur dossier" in r.text
        assert app.state.services.folders.assigned() == {"2. Perso": "Personal"}  # nom canonique (E60)


# -- E58 : bulles d'aide ------------------------------------------------------------------------


def test_e58_help_markup_is_escaped_and_formatted():
    help_text.HELP["_t"] = "Texte **gras** et *ital* `a<b`\n- puce <x>"
    try:
        out = str(help_text.render("_t"))
    finally:
        del help_text.HELP["_t"]
    assert "<strong>gras</strong>" in out and "<em>ital</em>" in out and "<code>a&lt;b</code>" in out
    assert '<span class="li">puce &lt;x&gt;</span>' in out
    with pytest.raises(KeyError):
        help_text.render("inexistante")


async def test_e58_every_config_screen_has_help_bubbles(env):
    async with running_app(make_settings(env)) as app:
        tid, _ = make_token(app)
        c = await logged_in(app)
        for url, minimum in (
            ("/admin/settings", 15),
            ("/admin/tokens/new", 12),
            (f"/admin/tokens/{tid}/edit", 12),
            ("/admin/categories/new", 4),
            ("/admin/roles/new", 4),
            ("/admin/folders", 1),
        ):
            r = await c.get(url)
            assert r.status_code == 200, url
            assert r.text.count('class="info"') >= minimum, (url, r.text.count('class="info"'))
            # chaque bulle est reliée à son texte
            for key in re.findall(r'aria-describedby="h-([a-z_]+)(?:--[^"]+)?"', r.text):
                assert key in help_text.HELP
