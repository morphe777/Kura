"""Lot 0.5 (docs/ECARTS.md E60 à E67) : rôles, gardien du front matter, dates, déplacement,
suppression, arborescence, liens, cohérence. Un test par règle, l'ID dans le nom."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from kura import coherence, policy
from kura import markdown as md
from kura.api import TOOLS
from kura.categories import tech_name
from kura.links import Resolver
from kura.roles import RoleError
from kura.util import FM_DATE_FORMAT, fm_now, parse_fm_date
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.vaultgen import fm

ROOT = Path(__file__).resolve().parent.parent
DATE_RE = r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}"
TECH_RW = {("technical", "read"), ("technical", "write")}


def note(env, rel: str, body: str, sens: str | None = "technical") -> None:
    p = env.vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(fm(sens, title=Path(rel).stem, agent_edit="true") + body, encoding="utf-8")


async def etag(c, path: str) -> str:
    err, d = await call(c, "read_note", path=path)
    assert not err, d
    return d["etag"]


# -- E60 : noms de catégories ------------------------------------------------------------------


async def test_e60_tech_name_and_case_insensitive_catalog(env):
    assert tech_name("Sécurité Sensible") == "Securite-Sensible"
    assert tech_name("  santé / famille ") == "Sante-Famille"
    async with running_app(make_settings(env)) as app:
        cats = app.state.services.categories
        # les graines 0.4 en minuscules sont renommées au démarrage, les notes ne bougent pas
        assert {"Technical", "Security-Sensitive", "Personal", "Finance", "Health"} <= cats.names()
        assert cats.canonical("TECHNICAL") == "Technical" and cats.canonical("nope") is None
        assert "technical" in cats.keys()
        _, tok = make_token(app, sensitivities=["technical"])
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path=env.files["genki"])  # « technical » en minuscules
            assert not err and d["sensitivity"] == "technical"


# -- E61 : rôles ---------------------------------------------------------------------------------


async def test_e61_roles_union_read_implied_and_deny_by_default(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = svc.roles.create("A", "", set(), {("technical", "write")})
        b = svc.roles.create("B", "", {"tree"}, {("personal", "read")})
        assert ("technical", "read") in svc.roles.get(a).grants  # Écriture implique Lecture
        with pytest.raises(RoleError, match="existe|porte déjà"):
            svc.roles.create("a", "", set(), set())  # nom sans tenir compte de la casse
        with pytest.raises(RoleError, match="catégorie inconnue"):
            svc.roles.create("C", "", set(), {("inventee", "read")})
        with pytest.raises(RoleError, match="capacité inconnue"):
            svc.roles.create("C", "", {"root"}, set())
        _, tok = make_token(app, "deux@test", roles=[a, b])
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "whoami")
            assert d["rights"] == {"Technical": ["read", "write"], "Personal": ["read"]}
            assert d["capabilities"] == {"tree": True, "classify": False}
            assert sorted(d["roles"]) == ["A", "B"]
        with pytest.raises(RoleError, match="encore porté"):
            svc.roles.delete(a)
        _, none = make_token(app, "rien@test", roles=[])
        async with mcp_client(app, none) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == set(policy.ALWAYS_TOOLS)
            err, d = await call(c, "read_note", path=env.files["genki"])
            assert err


async def test_e61_unclassified_row_gives_access_to_notes_without_category(env):
    async with running_app(make_settings(env)) as app:
        _, tech = make_token(app, "tech@test", grants={("technical", "read")})
        _, cls = make_token(app, "cls@test", grants={("_unclassified", "read")})
        for path in (env.files["no_sens"], env.files["unknown_sens"]):
            async with mcp_client(app, tech) as c:
                assert (await call(c, "read_note", path=path))[0]
            async with mcp_client(app, cls) as c:
                err, d = await call(c, "read_note", path=path)
                assert not err, d
        async with mcp_client(app, cls) as c:
            assert (await call(c, "read_note", path=env.files["genki"]))[0]  # classée : invisible


# -- E62 : gardien du front matter ---------------------------------------------------------------


async def test_e62_protected_fields_refused_even_through_edit_note(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=TECH_RW)
        g = env.files["genki"]
        async with mcp_client(app, tok) as c:
            for field in ("created", "updated", "updated_by", "sensitivity", "id", "agent_edit"):
                err, d = await call(
                    c, "update_frontmatter", path=g, fields={field: "x"}, expected_etag=await etag(c, g)
                )
                assert err and d["error"] == "forbidden", (field, d)
            err, d = await call(
                c,
                "edit_note",
                path=g,
                old_text="sensitivity: technical",
                new_text="sensitivity: personal",
                expected_etag=await etag(c, g),
            )
            # edit_note ne touche que le corps : le front matter n'y est pas atteignable
            assert err and d["error"] == "invalid_argument", d
            # champ protégé en plus par l'administrateur
            app.state.services.runtime.validate_and_save({"protected_fields": ["status"]})
            err, d = await call(
                c, "update_frontmatter", path=g, fields={"status": "draft"}, expected_etag=await etag(c, g)
            )
            assert err and d["error"] == "forbidden"
            err, d = await call(c, "update_frontmatter", path=g, fields={"title": "T2"}, expected_etag=await etag(c, g))
            assert not err, d
        assert "sensitivity: technical" in (env.vault / g).read_text()
    with pytest.raises(ValueError):
        app.state.services.runtime.validate_and_save({"protected_fields": ["pas valide!"]})


async def test_e62_create_note_inherits_folder_category_and_refuses_agent_choice(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.folders.set_many({"1. Projects": "Technical"})
        _, tok = make_token(app, grants={("technical", "read"), ("technical", "create")})
        _, cls = make_token(
            app, "classifier@test", grants={("technical", "read"), ("personal", "create")}, caps={"classify"}
        )
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "create_note", title="Héritée", content="x", folder="1. Projects/Genki")
            assert not err, d
            assert "sensitivity: Technical" in (env.vault / d["path"]).read_text()
            # la même catégorie que le dossier est acceptée ; une autre est refusée
            err, d = await call(
                c, "create_note", title="Même", content="x", folder="1. Projects", sensitivity="technical"
            )
            assert not err, d
            err, d = await call(
                c, "create_note", title="Autre", content="x", folder="1. Projects", sensitivity="personal"
            )
            assert err and d["error"] == "forbidden" and "classifier" in d["message"]
            # Inbox sans catégorie → non classée ; le jeton n'a pas la création « non classée »
            err, d = await call(c, "create_note", title="Inbox", content="x")
            assert err and d["error"] == "forbidden"
        async with mcp_client(app, cls) as c:
            err, d = await call(
                c, "create_note", title="Choisie", content="x", folder="1. Projects", sensitivity="personal"
            )
            assert not err, d


async def test_e62_set_category_is_classifier_only(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, rw = make_token(app, grants=TECH_RW)
        _, cls = make_token(
            app,
            "classifier@test",
            grants={("technical", "read"), ("technical", "write"), ("personal", "read"), ("personal", "write")},
            caps={"classify"},
        )
        g = env.files["genki"]
        async with mcp_client(app, rw) as c:
            assert "set_category" not in {t.name for t in (await c.list_tools()).tools}
            err, d = await call(c, "set_category", path=g, category="Personal", expected_etag=await etag(c, g))
            assert err and d["error"] == "forbidden"
        async with mcp_client(app, cls) as c:
            err, d = await call(c, "set_category", path=g, category="personal", expected_etag=await etag(c, g))
            assert not err and d["sensitivity"] == "Personal", d
            err, d = await call(c, "set_folder_category", folder="1. Projects/Genki", category="Personal")
            assert not err and d["category"] == "Personal"
        assert "sensitivity: Personal" in (env.vault / g).read_text()
        kinds = {r[0] for r in svc.db.fetchall("SELECT kind FROM change_log")}
        assert kinds == {"category_set"}
        assert svc.folders.assigned()["1. Projects/Genki"] == "Personal"


# -- E63 : dates ---------------------------------------------------------------------------------


def test_e63_obsidian_date_format_day_first():
    assert FM_DATE_FORMAT == "%d-%m-%Y %H:%M"
    assert re.fullmatch(DATE_RE, fm_now())
    d = parse_fm_date("04-12-2026 08:57")
    assert d is not None and (d.astimezone().day, d.astimezone().month, d.astimezone().hour) == (4, 12, 8)
    assert parse_fm_date(dt.date(2026, 11, 1)) is not None
    assert parse_fm_date("2026-11-01") is not None
    assert parse_fm_date("2026-11-01T10:00:00Z") == dt.datetime(2026, 11, 1, 10, tzinfo=dt.UTC)
    assert parse_fm_date("pas une date") is None and parse_fm_date(None) is None


async def test_e63_kura_stamps_created_and_updated(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=TECH_RW | {("_unclassified", "create")})
        g = env.files["genki"]
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "append_to_note", path=g, content="x", expected_etag=await etag(c, g))
            assert not err
            err, d = await call(c, "create_note", title="Datée", content="x")
            assert not err
        text = (env.vault / g).read_text()
        assert "created: 2026-11-01" in text  # created jamais réécrit
        assert re.search(rf"^updated: {DATE_RE}$", text, re.M)
        new = (env.vault / d["path"]).read_text()
        assert re.search(rf"^created: {DATE_RE}$", new, re.M) and re.search(rf"^updated: {DATE_RE}$", new, re.M)


# -- E64 : déplacement, suppression, dossiers, changements ----------------------------------------


async def test_e64_move_delete_and_list_changes(env):
    note(env, "1. Projects/Genki/Cible.md", "Corps.\n")
    note(env, "1. Projects/Genki/Source.md", "Voir [[Cible]] et [le lien](Cible.md).\n")
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        _, ro = make_token(app, "ro@test", grants=TECH_RW)
        _, mv = make_token(app, "mv@test", grants=TECH_RW | {("technical", "move"), ("technical", "delete")})
        async with mcp_client(app, ro) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert "move_note" not in names and "delete_note" not in names
        async with mcp_client(app, mv) as c:
            src = "1. Projects/Genki/Cible.md"
            err, d = await call(
                c, "move_note", path=src, folder="1. Projects/Memento", expected_etag=await etag(c, src)
            )
            assert not err, d
            assert d["path"] == "1. Projects/Memento/Cible.md" and d["old_path"] == src
            assert d["links_to_repair"] == ["1. Projects/Genki/Source.md"]  # lien Markdown par chemin
            assert not (env.vault / src).exists() and (env.vault / d["path"]).exists()
            err, b = await call(c, "backlinks", path=d["path"])
            assert [x["path"] for x in b["backlinks"]] == ["1. Projects/Genki/Source.md"]  # [[Cible]] survit
            err, br = await call(c, "broken_links", folder="1. Projects/Genki")
            assert br["broken"] == [{"src": "1. Projects/Genki/Source.md", "link": "Cible.md", "kind": "md"}]
            # dossier de premier niveau : jamais créé par un agent
            err, e = await call(c, "move_note", path=d["path"], folder="Nouveau", expected_etag=d["etag"])
            assert err
            moved = d["path"]
            err, d = await call(c, "delete_note", path=moved, expected_etag=await etag(c, moved))
            assert not err, d
            assert d["trash"] == ".trash/Cible.md" and (env.vault / ".trash" / "Cible.md").exists()
            assert d["links_to_repair"] == ["1. Projects/Genki/Source.md"]
            err, ch = await call(c, "list_changes", hours=1)
            kinds = [e["kind"] for e in ch["events"]]
            assert kinds.count("moved") == 1 and kinds.count("deleted") == 1
            assert any(e.get("old_path") == src for e in ch["events"])
        log = svc.gits["vault"].last_commit()
        assert log is not None


async def test_e64_folders_need_tree_capability_and_never_root(env):
    async with running_app(make_settings(env)) as app:
        app.state.services.folders.set_many({"1. Projects": "Technical"})
        grants = {("technical", "read"), ("technical", "create"), ("_unclassified", "create")}
        _, plain = make_token(app, "plain@test", grants=grants)
        _, tree = make_token(app, "tree@test", grants=grants, caps={"tree"})
        async with mcp_client(app, plain) as c:
            err, d = await call(c, "create_note", title="X", content="x", folder="1. Projects/Genki/Neuf")
            assert err
        async with mcp_client(app, tree) as c:
            err, d = await call(c, "create_note", title="X", content="x", folder="Racine/Neuf")
            assert err  # jamais au premier niveau
            err, d = await call(c, "create_note", title="X", content="x", folder="1. Projects/Genki/a/b/c/d")
            assert err  # au plus 3 niveaux nouveaux
            err, d = await call(c, "create_note", title="X", content="x", folder="1. Projects/Genki/Neuf")
            assert not err and d["path"] == "1. Projects/Genki/Neuf/X.md", d
            err, ch = await call(c, "list_changes", hours=1)
            assert {"kind": "folder_created", "path": "1. Projects/Genki/Neuf"}.items() <= next(
                e for e in ch["events"] if e["kind"] == "folder_created"
            ).items()
        assert not (env.vault / "Racine").exists()


# -- E65 : liens ---------------------------------------------------------------------------------


def test_e65_extract_and_resolve_links():
    text = "Voir [[A]], [[b/C|alias]], [[D#titre]] et [x](sous/E.md).\n```\n[[Pas un lien]]\n```\n`[[non plus]]` ![[img.png]]"
    links = md.extract_links(text)
    targets = [t for t, _ in links]
    assert "A" in targets and "b/C" in targets and "D" in targets and "sous/E.md" in targets
    assert "Pas un lien" not in targets and "non plus" not in targets
    r = Resolver(["x/A.md", "a/b/C.md", "D.md", "n/sous/E.md", "docs:A.md"])
    assert r.resolve("n/Note.md", "A", "wiki") == ["x/A.md"]  # même source seulement
    assert r.resolve("n/Note.md", "b/C", "wiki") == ["a/b/C.md"]  # chemin partiel
    assert r.resolve("n/Note.md", "sous/E.md", "md") == ["n/sous/E.md"]  # relatif au dossier
    assert r.resolve("n/Note.md", "Absente", "wiki") == []
    assert r.resolve("n/Note.md", "img.png", "wiki") is None  # pièce jointe : non vérifiée


async def test_e65_link_to_invisible_note_is_not_reported_broken(env):
    note(env, "1. Projects/Genki/Lien.md", f"Vers [[{Path(env.files['health']).stem}]] et [[Introuvable]].\n")
    async with running_app(make_settings(env)) as app:
        app.state.services.indexer.scan()
        _, tok = make_token(app, grants={("technical", "read")})
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "broken_links", folder="1. Projects/Genki")
        links = {b["link"] for b in d["broken"] if b["src"] == "1. Projects/Genki/Lien.md"}
        assert links == {"Introuvable"}  # la note santé existe : ni révélée, ni signalée


# -- E66 : cohérence ------------------------------------------------------------------------------


def test_e66_coherence_doc_generated_and_every_tool_documented():
    assert set(coherence.TOOLS) == set(policy.ALL_TOOLS)
    assert (ROOT / "docs" / "COHERENCE.md").read_text(encoding="utf-8") == coherence.markdown()
    for t in TOOLS:
        if coherence.TOOLS[t.name].does_not:
            assert "Kura ne fait pas" in t.description


async def test_e66_coherence_rules_filtered_by_token_tools(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants={("technical", "read")})
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "get_coherence_rules")
        assert not err
        assert "read_note" in d["tools"] and "move_note" not in d["tools"]
        assert {"id", "task", "trigger"} <= set(d["classifier_queue"][0])
        assert "created" in d["protected_fields"] and "JJ-MM-AAAA" in d["date_format"]


# -- E67 : migration des jetons 0.4 ---------------------------------------------------------------


def test_e67_tokens_migrated_to_roles(env, monkeypatch, tmp_path):
    from kura import db as dbmod

    real = dbmod._migrations()
    monkeypatch.setattr(dbmod, "_migrations", lambda: [m for m in real if m[0] < 4])
    d = dbmod.Database(tmp_path / "k.db")
    d.migrate()
    cols = d.fetchall("PRAGMA table_info(tokens)")
    row = {}
    for c in cols:
        name, typ, notnull, default = c[1], str(c[2]).upper(), c[3], c[4]
        if notnull and default is None:
            row[name] = 0 if "INT" in typ else "x"
    row |= {
        "id": "t1",
        "name": "ava@claude",
        "token_hash": "h" * 64,
        "status": "active",
        "sensitivities": '["technical", "personal"]',
        "can_read": 1,
        "can_write": 1,
        "can_create": 1,
    }
    d.execute(
        f"INSERT INTO tokens ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )
    monkeypatch.setattr(dbmod, "_migrations", lambda: real)
    d.migrate(backup_dir=tmp_path)
    roles = d.fetchall("SELECT r.name FROM token_roles tr JOIN roles r ON r.id = tr.role_id WHERE tr.token_id='t1'")
    assert [r[0] for r in roles] == ["Jeton ava@claude"]
    grants = {(r[0], r[1]) for r in d.fetchall('SELECT category, "right" FROM role_rights')}
    assert grants == {
        ("technical", "read"),
        ("technical", "write"),
        ("technical", "create"),
        ("personal", "read"),
        ("personal", "write"),
        ("personal", "create"),
        ("_unclassified", "create"),
    }


async def test_e64_move_delete_edge_cases(env):
    note(env, "1. Projects/Genki/Doublon.md", "a\n")
    note(env, "1. Projects/Memento/Doublon.md", "b\n")
    note(env, "1. Projects/Memento/Autre.md", "c\n")
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        (env.vault / ".trash").mkdir(exist_ok=True)
        (env.vault / ".trash" / "Autre.md").write_text("déjà là\n")
        rights = {("technical", r) for r in policy.RIGHTS} | {("personal", "read")}
        _, tok = make_token(app, grants=rights, caps={"tree", "classify"})
        async with mcp_client(app, tok) as c:
            src = "1. Projects/Genki/Doublon.md"
            err, d = await call(c, "move_note", path=src, folder="1. Projects/Genki", expected_etag=await etag(c, src))
            assert err and d["error"] == "invalid_argument"  # déjà dans ce dossier
            err, d = await call(
                c, "move_note", path=src, folder="1. Projects/Genki/.x", expected_etag=await etag(c, src)
            )
            assert err and d["error"] == "invalid_path"
            err, d = await call(c, "move_note", path=src, folder="1. Projects/Memento", expected_etag="0" * 64)
            assert err and d["error"] == "conflict"
            err, d = await call(
                c, "move_note", path=src, folder="1. Projects/Memento", expected_etag=await etag(c, src)
            )
            assert not err and d["path"] == "1. Projects/Memento/Doublon-2.md"  # nom déjà pris
            assert any("Doublon-2.md" in g for g in d["guidance"])
            err, d = await call(c, "move_note", path=env.files["health"], folder="1. Projects", expected_etag="0" * 64)
            assert err and d["error"] == "not_found"  # note invisible : ni révélée, ni déplacée
            a = "1. Projects/Memento/Autre.md"
            err, d = await call(c, "delete_note", path=a, expected_etag=await etag(c, a))
            assert not err and d["trash"] == ".trash/Autre 2.md"
            # classement : erreurs
            g = env.files["genki"]
            err, d = await call(c, "set_category", path=g, category="Inconnue", expected_etag=await etag(c, g))
            assert err and d["error"] == "invalid_argument"
            err, d = await call(c, "set_category", path=g, category="Health", expected_etag=await etag(c, g))
            assert err and d["error"] == "forbidden"  # pas d'écriture sur la catégorie cible
            err, d = await call(c, "set_folder_category", folder="")
            assert err and d["error"] in ("invalid_argument", "invalid_path")
            err, d = await call(c, "set_folder_category", folder="2. Perso/Santé")
            assert err and d["error"] == "not_found"
            err, d = await call(c, "set_folder_category", folder="1. Projects", category="Inconnue")
            assert err and d["error"] == "invalid_argument"
            err, d = await call(c, "set_folder_category", folder="1. Projects", category="")
            assert not err and d["category"] is None


@pytest.mark.parametrize("tz", ["Europe/Paris", "Pacific/Kiritimati", "Pacific/Pago_Pago", "UTC"])
def test_e63_trap_dates_round_trip_in_local_time(tz, monkeypatch):
    """Dates pièges (31/12 tard le soir, 29/02, fin de mois) : JJ-MM-AAAA HH:mm relu à l'identique."""
    import time

    monkeypatch.setenv("TZ", tz)
    time.tzset()
    try:
        for text in ("31-12-2026 23:59", "29-02-2028 00:00", "30-04-2027 23:30", "01-01-2027 00:01"):
            d = parse_fm_date(text)
            assert d is not None and d.tzinfo is not None
            assert d.astimezone().strftime(FM_DATE_FORMAT) == text
        assert parse_fm_date("31-02-2027 10:00") is None  # date impossible
    finally:
        monkeypatch.undo()
        time.tzset()
