"""Lot 0.9 (docs/ECARTS.md E79 à E88) : guide, types, corps entier, renommages, etag, projets, filtres, liens
Obsidian, reprise git. Un test par règle, l'ID dans le nom."""

from __future__ import annotations

import os
import time

import pytest

from kura import frontmatter as fmod
from kura import policy
from kura.config import ProjectsConfig
from kura.gitwriter import GitError
from kura.links import Resolver
from kura.markdown import rewrite_links
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.test_v05 import note
from tests.vaultgen import git

ALL = {("technical", r) for r in policy.RIGHTS}
ROOT = "1. Projects"
TPL = "9. System/Templates"
GUIDE = "9. System/_Agents.md"


async def ok(c, tool: str, **args) -> dict:
    err, d = await call(c, tool, **args)
    assert not err, (tool, d)
    return d


async def ko(c, tool: str, **args) -> dict:
    err, d = await call(c, tool, **args)
    assert err, (tool, d)
    return d


def fm_of(env, rel: str) -> dict:
    return fmod.parse((env.vault / rel).read_text()).frontmatter


def body_of(env, rel: str) -> str:
    return fmod.parse((env.vault / rel).read_text()).body


def last_commit(env) -> tuple[str, set[str]]:
    subject = git(env.git_dir, env.vault, "log", "-1", "--format=%s").strip()
    files = git(
        env.git_dir, env.vault, "-c", "core.quotepath=false", "show", "--no-renames", "--name-only", "--format="
    )
    return subject, {f for f in files.splitlines() if f}


# -- E79 : guide ----------------------------------------------------------------------------------


async def test_e79_guide_path_then_root_fallback_then_error_with_path(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            assert (await ok(c, "get_guide"))["path"] == "_Agents.md"  # repli
            note(env, GUIDE, "# Règles\n\nNouvelle place.\n")
            app.state.services.indexer.scan()
            assert (await ok(c, "get_guide"))["path"] == GUIDE
            # Lisible et modifiable comme une note ordinaire.
            d = await ok(c, "read_note", path=GUIDE)
            await ok(c, "edit_note", path=GUIDE, old_text="Nouvelle", new_text="Bonne", expected_etag=d["etag"])
            assert "Bonne place" in (await ok(c, "get_guide"))["content"]
            assert (await ko(c, "rename_note", path=GUIDE, new_title="Autre"))["error"] == "forbidden"
            (env.vault / GUIDE).unlink()
            (env.vault / "_Agents.md").unlink()
            d = await ko(c, "get_guide")
            assert d["error"] == "not_found" and GUIDE in d["message"]


# -- E80 : types ----------------------------------------------------------------------------------


async def test_e80_types_created_searched_and_diagram_still_read(env):
    note(env, f"{ROOT}/Genki/Schéma.md", "Ancien schéma ornithorynque.\n")
    p = env.vault / f"{ROOT}/Genki/Schéma.md"
    p.write_text(p.read_text().replace("type: note", "type: diagram"))
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL | {("_unclassified", "create"), ("_unclassified", "read")})
        async with mcp_client(app, tok) as c:
            for t in ("note", "decision", "procedure", "journal", "project", "index", "spec", "agent"):
                await ok(c, "create_note", title=f"T {t}", content="ocapi", type=t, folder=f"{ROOT}/Genki")
                found = await ok(c, "search_notes", query="ocapi", type=t)
                assert [r["type"] for r in found["results"]] == [t]
            d = await ko(c, "create_note", title="D", content="x", type="diagram", folder=f"{ROOT}/Genki")
            assert d["error"] == "invalid_argument" and "procedure" in d["message"]
            found = await ok(c, "search_notes", query="ornithorynque", type="diagram")
            assert found["count"] == 1
            assert (await ok(c, "read_note", path=f"{ROOT}/Genki/Schéma.md"))["frontmatter"]["type"] == "diagram"


# -- E81 : corps entier -----------------------------------------------------------------------------


async def test_e81_edit_note_content_replaces_body_keeps_frontmatter(env):
    g = env.files["genki"]
    before = fm_of(env, g)
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            e = (await ok(c, "read_note", path=g))["etag"]
            for bad in (
                {"content": "x", "old_text": "a", "new_text": "b"},
                {"content": "  \n"},
                {"old_text": "a"},
                {},
            ):
                assert (await ko(c, "edit_note", path=g, expected_etag=e, **bad))["error"] == "invalid_argument"
            assert (await ko(c, "edit_note", path=g, content="x", expected_etag="0" * 64))["error"] == "conflict"
            await ok(c, "edit_note", path=g, content="# Neuf\n\nTout.", expected_etag=e)
            assert (await ko(c, "edit_note", path=g, content="y", expected_etag=e))["error"] == "conflict"
    assert body_of(env, g) == "\n# Neuf\n\nTout.\n"
    after = fm_of(env, g)
    assert {k: v for k, v in after.items() if k not in policy.KURA_STAMPED} == {
        k: v for k, v in before.items() if k not in policy.KURA_STAMPED
    }


async def test_e81_body_starting_with_dashes_never_becomes_frontmatter(env):
    nofm = env.files["nofm"]
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants={("_unclassified", "read"), ("_unclassified", "write")})
        async with mcp_client(app, tok) as c:
            e = (await ok(c, "read_note", path=nofm))["etag"]
            await ok(c, "edit_note", path=nofm, content="---\nstatus: pirate\n---\nx", expected_etag=e)
    assert "status" not in fm_of(env, nofm) and "status: pirate" in body_of(env, nofm)


# -- E83 : etag et classement -------------------------------------------------------------------------


async def test_e83_classification_between_read_and_write_is_not_a_conflict(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        _, agent = make_token(app, "a@test", grants=ALL)
        _, classy = make_token(app, "classy@test", grants=set(), caps={"classify"})
        async with mcp_client(app, agent) as a, mcp_client(app, classy) as k:

            async def classify(conf: float, source: str = "classifier") -> dict:
                h = (await ok(k, "read_note", path=g))["hash"]
                return await ok(k, "set_classification", path=g, category="Technical", confidence=conf, source=source,
                                expected_hash=h)  # fmt: skip

            async def reread() -> str:
                return (await ok(a, "read_note", path=g))["etag"]

            e = await reread()
            await classify(0.5)
            assert await reread() == e
            await ok(a, "append_to_note", path=g, content="Un.", expected_etag=e)
            assert fm_of(env, g)["kura_confidence"] == 0.5  # le classement n'est pas écrasé
            e = await reread()
            await classify(0.6, "human")
            await ok(a, "replace_section", path=g, heading="Résumé", content="Deux.\n", expected_etag=e)
            assert fm_of(env, g)["kura_class_source"] == "human"
            # Front matter changé par un autre agent : le corps reste modifiable, pas le front matter.
            e = await reread()
            await ok(a, "update_frontmatter", path=g, fields={"status": "x"}, expected_etag=e)
            assert (await ko(a, "update_frontmatter", path=g, fields={"status": "y"}, expected_etag=e))[
                "error"
            ] == "conflict"
            await ok(a, "edit_note", path=g, old_text="Deux.", new_text="Trois.", expected_etag=e)
            # Corps changé : le front matter reste modifiable, pas le corps ; la suppression exige les deux.
            e = await reread()
            await ok(a, "append_to_note", path=g, content="Quatre.", expected_etag=e)
            assert (await ko(a, "append_to_note", path=g, content="z", expected_etag=e))["error"] == "conflict"
            assert (await ko(a, "delete_note", path=g, expected_etag=e))["error"] == "conflict"
            await ok(a, "update_frontmatter", path=g, fields={"status": "z"}, expected_etag=e)


async def test_e83_note_became_more_sensitive_since_read_is_refused(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        _, agent = make_token(app, "a@test", grants=ALL)
        _, classy = make_token(app, "classy@test", grants=set(), caps={"classify"})
        async with mcp_client(app, agent) as a, mcp_client(app, classy) as k:
            e = (await ok(a, "read_note", path=g))["etag"]
            h = (await ok(k, "read_note", path=g))["hash"]
            await ok(k, "set_classification", path=g, category="Health", confidence=1, source="classifier",
                     expected_hash=h)  # fmt: skip
            assert (await ko(a, "append_to_note", path=g, content="x", expected_etag=e))["error"] == "not_found"


async def test_e83_same_classification_writes_nothing(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, classy = make_token(app, "classy@test", grants=set(), caps={"classify"})
        async with mcp_client(app, classy) as k:
            h = (await ok(k, "read_note", path=g))["hash"]
            args = {"path": g, "category": "technical", "confidence": 0.5, "source": "classifier", "expected_hash": h}
            first = await ok(k, "set_classification", **args)
            raw, head = (env.vault / g).read_bytes(), git(env.git_dir, env.vault, "rev-parse", "HEAD")
            events = svc.db.scalar("SELECT COUNT(*) FROM change_log")
            again = await ok(k, "set_classification", **(args | {"confidence": 0.9}))
            assert set(again) == set(first) and again["commit"] is None
            assert (env.vault / g).read_bytes() == raw
            assert git(env.git_dir, env.vault, "rev-parse", "HEAD") == head
            assert svc.db.scalar("SELECT COUNT(*) FROM change_log") == events
            assert (await ko(k, "set_classification", **(args | {"expected_hash": "0" * 64})))["error"] == "conflict"
            assert (await ok(k, "set_classification", **(args | {"source": "human"})))["commit"]
            assert (await ko(k, "set_classification", **args))["error"] == "forbidden"


def test_e83_index_still_sees_a_classification_made_outside(env):
    """L'index compare les octets du fichier, pas l'etag : une catégorie changée à la main est vue."""
    from kura.services import build_services

    svc = build_services(make_settings(env))
    svc.indexer.scan()
    p = env.vault / env.files["genki"]
    p.write_text(p.read_text().replace("kura_category: technical", "kura_category: personal"))
    svc.indexer.scan()
    assert svc.db.scalar("SELECT sensitivity FROM notes WHERE path = ?", (env.files["genki"],)) == "personal"


# -- E82 : renommages ---------------------------------------------------------------------------------


def test_e82_rewrite_links_keeps_anchor_alias_and_code():
    def to_new(target: str, kind: str) -> str | None:
        return {"Old": "New (1)", "Old.md": "New (1).md"}.get(target)

    src = "[[Old]] ![[Old#A|x]] | [[Old\\|t]] `[[Old]]` [m](Old.md#b) [u](https://x/Old.md)\n```\n[[Old]]\n```\n"
    assert rewrite_links(src, to_new) == (
        "[[New (1)]] ![[New (1)#A|x]] | [[New (1)\\|t]] `[[Old]]` [m](New%20%281%29.md#b) [u](https://x/Old.md)\n"
        "```\n[[Old]]\n```\n"
    )


@pytest.mark.parametrize(
    ("src", "target", "kind", "new"),
    [
        ("n/S.md", "Old", "wiki", "New"),
        ("n/S.md", "b/Old", "wiki", "b/New"),
        ("n/S.md", "a/b/Old.md", "wiki", "a/b/New.md"),
        ("n/S.md", "../a/b/Old.md", "md", "../a/b/New.md"),
        ("a/b/S.md", "Old.md", "md", "New.md"),
        ("a/b/S.md", "./Old.md", "md", "./New.md"),
        ("n/S.md", "a/b/Old.md", "md", "a/b/New.md"),
        ("n/S.md", "Autre", "wiki", None),
    ],
)
def test_e82_retarget_keeps_the_form_of_the_link(src, target, kind, new):
    r = Resolver(["a/b/Old.md", "n/S.md", "a/b/S.md", "Autre.md"])
    assert r.retarget(src, target, kind, {"a/b/Old.md": "a/b/New.md"}) == (new, False)


def test_e82_retarget_ambiguous_names():
    moved = {"a/Old.md": "a/New.md"}
    assert Resolver(["a/Old.md", "b/Old.md", "S.md"]).retarget("S.md", "Old", "wiki", moved) == (None, True)
    # Le nouveau nom existe déjà ailleurs : lien par chemin, sans ambiguïté.
    assert Resolver(["a/Old.md", "b/New.md", "S.md"]).retarget("S.md", "Old", "wiki", moved) == ("a/New", False)


async def test_e82_rename_note_title_file_links_one_commit_and_journal(env):
    g = env.files["genki"]
    new = f"{ROOT}/Genki/L'app 2.0.md"
    note(env, "Lien.md", "Voir [[Genki#Résumé|ici]] et [[Genki]].\n")
    p = env.vault / "Lien.md"
    p.write_text(p.read_text().replace("type: note", "type: note\nareas:\n  - '[[Genki]]'"))
    note(env, "Gelée liée.md", "[[Genki]]\n")
    q = env.vault / "Gelée liée.md"
    q.write_text(q.read_text().replace("kura_agent_edit: true", "kura_agent_edit: false"))
    note(env, "2. Perso/Secret.md", "[[Genki]]\n", "personal")
    async with running_app(make_settings(env)) as app:
        app.state.services.indexer.scan()
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            d = await ok(c, "rename_note", path=g, new_title="L'app 2.0")
            assert d["path"] == new and d["old_path"] == g and d["commit"]
            assert d["links_updated"] == ["Lien.md"] and d["links_to_repair"] == ["Gelée liée.md"]
            assert "Secret" not in str(d)  # une note invisible n'est ni modifiée ni citée
            assert (await ok(c, "read_note", path=new))["etag"] == d["etag"]
            assert {b["path"] for b in (await ok(c, "backlinks", path=new))["backlinks"]} == {"Lien.md"}
            events = (await ok(c, "list_changes"))["events"]
            assert {"kind": "renamed", "path": new, "old_path": g}.items() <= events[0].items()
            # Nom déjà pris : refus, rien ne bouge.
            assert (await ko(c, "rename_note", path=new, new_title="Doublons"))["error"] == "conflict"
    assert not (env.vault / g).exists() and fm_of(env, new)["title"] == "L'app 2.0"
    assert body_of(env, "Lien.md") == "Voir [[L'app 2.0#Résumé|ici]] et [[L'app 2.0]].\n"
    assert fm_of(env, "Lien.md")["areas"] == ["[[L'app 2.0]]"]
    assert fm_of(env, "Lien.md")["kura_last_editor"] != "agent@test"  # lien suivi, pas une édition
    assert "[[Genki]]" in body_of(env, "2. Perso/Secret.md")
    subject, files = last_commit(env)
    assert subject.startswith("kura(rename_note)") and files == {g, new, "Lien.md"}


async def test_e82_rename_rights(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "m@test", grants={("technical", "read"), ("technical", "move")})
        _, w = make_token(app, "w@test", grants=ALL - {("technical", "move")}, caps={"tree"})
        async with mcp_client(app, tok) as c:
            assert "métadonnées" in (await ko(c, "rename_note", path=g, new_title="X"))["message"]
            assert (await ko(c, "rename_folder", path=f"{ROOT}/Memento", new_name="X"))["error"] == "forbidden"
        async with mcp_client(app, w) as c:
            assert (await ko(c, "rename_note", path=g, new_title="X"))["error"] == "forbidden"


async def test_e82_rename_folder_links_category_and_journal(env):
    old, new = f"{ROOT}/Idée", f"{ROOT}/Memento bis"
    note(env, f"{old}/Idée.md", "[[1. Projects/Idée/sous/Détail]]\n")
    note(env, f"{old}/sous/Détail.md", "[retour](../Idée.md)\n")
    note(env, "Lien.md", "[[Idée/Idée|i]] [[Détail]] [d](1.%20Projects/Id%C3%A9e/sous/D%C3%A9tail.md)\n")
    (env.vault / old / "image.png").write_bytes(b"x")
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        svc.folders.set_many({old: "Technical"})
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        async with mcp_client(app, tok) as c:
            assert (await ko(c, "rename_folder", path=old, new_name="Genki"))["error"] == "conflict"
            assert (await ko(c, "rename_folder", path=old, new_name="a/b"))["error"] == "invalid_argument"
            assert (await ko(c, "rename_folder", path=ROOT, new_name="X"))["error"] == "forbidden"
            d = await ok(c, "rename_folder", path=old, new_name="Memento bis")
            assert d["path"] == new and d["notes_moved"] == 2 and d["notes_with_old_name"] == [f"{new}/Idée.md"]
            assert set(d["links_updated"]) == {"Lien.md", f"{new}/Idée.md"} and d["links_to_repair"] == []
            folders = {f["path"]: f["category"] for f in (await ok(c, "list_folders"))["folders"]}
            assert folders[new] == folders[f"{new}/sous"] == "Technical" and old not in folders
            assert (await ok(c, "broken_links"))["count"] == 0
            ev = (await ok(c, "list_changes"))["events"][0]
            assert ev["kind"] == "folder_renamed" and ev["old_path"] == old
    assert body_of(env, f"{new}/Idée.md") == "[[1. Projects/Memento bis/sous/Détail]]\n"
    assert body_of(env, f"{new}/sous/Détail.md") == "[retour](../Idée.md)\n"
    assert (env.vault / new / "image.png").exists() and not (env.vault / old).exists()
    assert "[[Memento bis/Idée|i]] [[Détail]] [d](1.%20Projects/Memento%20bis/sous/D%C3%A9tail.md)" in body_of(
        env, "Lien.md"
    )
    assert git(env.git_dir, env.vault, "status", "--porcelain").strip() == ""  # tout est dans le commit


async def test_e82_rename_folder_refused_when_rights_or_rules_do_not_cover_it(env):
    d = f"{ROOT}/Mixte"
    note(env, f"{d}/A.md", "x\n")
    note(env, f"{d}/Caché/B.md", "x\n", "personal")
    note(env, f"{ROOT}/Interdit/C.md", "x\n")
    async with running_app(make_settings(env)) as app:
        app.state.services.indexer.scan()
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        make_token(app, "autre@test", grants=ALL, path_deny=[f"{ROOT}/Interdit/**"])
        async with mcp_client(app, tok) as c:
            assert "hors de tes droits" in (await ko(c, "rename_folder", path=d, new_name="X"))["message"]
            # Un renommage ne doit pas rendre visible ce qui est interdit à un autre jeton.
            assert (await ko(c, "rename_folder", path=f"{ROOT}/Interdit", new_name="X"))["error"] == "forbidden"
    assert (env.vault / d / "Caché/B.md").exists()


# -- E84 : modèles et projets ----------------------------------------------------------------------------


def templates(env) -> None:
    head = 'domain: "{{domain}}"\nstatus: "{{status}}"\nmemento_id: "{{memento_id}}"\nareas: []\n'
    note(env, f"{TPL}/Modèle - Projet - Page principale.md", "# {{Nom}}\n\nAreas : {{areas}}. {{inconnu}}\n")
    note(env, f"{TPL}/Modèle - Projet - Décisions.md", "# Décisions de {{name}}\n\nVoir [[{{name}}]].\n")
    note(env, f"{TPL}/Modèle - Projet - Journal.md", "## {{date}}\n\nCréation.\n")
    p = env.vault / f"{TPL}/Modèle - Projet - Page principale.md"
    p.write_text(p.read_text().replace("type: note\n", "type: project\n" + head))


def project_settings(env, **vault):
    return make_settings(env, vault=vault)


async def test_e84_get_template_follows_rights(env):
    templates(env)
    note(env, f"{TPL}/Privé.md", "x\n", "personal")
    async with running_app(project_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            d = await ok(c, "get_template", name="Modèle - Projet - Journal")
            assert d["placeholders"] == ["date"] and "Création." in d["content"]
            assert not [k for k in d["frontmatter"] if k.startswith("kura_")]
            for name in ("Privé", "Absent"):
                d = await ko(c, "get_template", name=name)
                assert d["error"] == "not_found" and f"{TPL}/{name}.md" in d["message"]
            assert (await ko(c, "get_template", name="../../_Agents"))["error"] == "invalid_argument"


async def test_e84_create_project_three_notes_from_templates(env):
    templates(env)
    async with running_app(project_settings(env, obsidian_name="Coffre")) as app:
        svc = app.state.services
        svc.indexer.scan()
        svc.folders.set_many({ROOT: "Technical"})
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        async with mcp_client(app, tok) as c:
            d = await ok(c, "create_project", domain="Santé", name="Dos", memento_id="42", areas=["Corps", "[[Sport]]"])
            base = f"{ROOT}/Santé/Dos"
            assert d["folder"] == base and d["status"] == "active" and d["category"] == "Technical"
            assert [n["path"] for n in d["notes"]] == [
                f"{base}/Dos.md", f"{base}/Dos - Décisions.md", f"{base}/Dos - Journal.md"
            ]  # fmt: skip
            assert d["obsidian_uri"].startswith("obsidian://open?vault=Coffre&file=1.%20Projects%2FSant%C3%A9%2F")
            assert any("{{inconnu}}" in g for g in d["guidance"])
            assert (await ko(c, "create_project", domain="Santé", name="Dos"))["error"] == "conflict"
            assert (await ko(c, "create_project", domain="Santé", name="a/b"))["error"] == "invalid_argument"
            idea = await ok(c, "create_project", domain="Maison", name="Cabane")
            assert idea["status"] == "idea"
            # E88 : projets d'une Area, avec ou sans [[ ]] ; E85 : retrouver un dossier par memento_id.
            for area in ("corps", "[[Corps]]", "2. Areas/Corps"):
                found = await ok(c, "list_projects", area=area)
                assert [(x["folder"], x["memento_id"]) for x in found["projects"]] == [(base, "42")]
            assert (await ok(c, "list_projects", status="idea"))["count"] == 1
            found = await ok(c, "list_notes", recursive=True, frontmatter={"memento_id": 42})
            assert [i["path"] for i in found["items"]] == [f"{base}/Dos.md"]
    main = fm_of(env, f"{base}/Dos.md")
    assert (main["title"], main["type"], main["domain"], main["memento_id"]) == ("Dos", "project", "Santé", "42")
    assert main["areas"] == ["[[Corps]]", "[[Sport]]"] and main["kura_category"] == "Technical"
    assert "# Dos\n\nAreas : [[Corps]], [[Sport]]. {{inconnu}}" in body_of(env, f"{base}/Dos.md")
    assert fm_of(env, f"{base}/Dos - Journal.md")["title"] == "Dos - Journal"
    assert "{{" not in body_of(env, f"{base}/Dos - Journal.md")
    assert "memento_id" not in fm_of(env, f"{ROOT}/Maison/Cabane/Cabane.md")
    subject, files = last_commit(env)
    assert subject.startswith("kura(create_project)") and len(files) == 3


async def test_e84_create_project_is_all_or_nothing(env, monkeypatch):
    templates(env)
    (env.vault / f"{TPL}/Modèle - Projet - Journal.md").unlink()
    async with running_app(project_settings(env)) as app:
        svc = app.state.services
        svc.folders.set_many({ROOT: "Technical"})
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        _, flat = make_token(app, "flat@test", grants=ALL)
        async with mcp_client(app, tok) as c:
            d = await ko(c, "create_project", domain="Santé", name="Dos")
            assert d["error"] == "not_found" and "Journal.md" in d["message"]
            assert not (env.vault / ROOT / "Santé").exists()
            note(env, f"{TPL}/Modèle - Projet - Journal.md", "j\n")
            real = svc.vault.primary.create_exclusive

            def failing(directory, filename, data):
                if "Journal" in filename:
                    raise OSError("disque plein")
                return real(directory, filename, data)

            monkeypatch.setattr(svc.vault.primary, "create_exclusive", failing)
            assert (await ko(c, "create_project", domain="Santé", name="Dos"))["error"] == "internal"
            assert not (env.vault / ROOT / "Santé").exists()
            monkeypatch.undo()
            await ok(c, "create_project", domain="Santé", name="Dos")  # un nouvel essai passe
        async with mcp_client(app, flat) as c:
            assert (await ko(c, "create_project", domain="Santé", name="Z"))["error"] == "forbidden"


# -- E85, E86 : filtre front matter, lien Obsidian -----------------------------------------------------------


async def test_e85_frontmatter_filter(env):
    for name, extra in (("A", "memento_id: 42\nfait: true"), ("B", 'memento_id: "43"\nrefs: [x, 42]')):
        note(env, f"{ROOT}/Genki/{name}.md", "zèbre\n")
        p = env.vault / f"{ROOT}/Genki/{name}.md"
        p.write_text(p.read_text().replace("type: note", f"type: note\n{extra}"))
    note(env, "2. Perso/C.md", "zèbre\n", "personal")
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:

            async def found(flt: dict) -> list[str]:
                s = await ok(c, "search_notes", query="zèbre", frontmatter=flt)
                n = await ok(c, "list_notes", recursive=True, frontmatter=flt)
                names = sorted(r["title"] for r in s["results"])
                assert names == sorted(i["title"] for i in n["items"])
                return names

            assert await found({"memento_id": "42"}) == ["A"] == await found({"memento_id": 42})
            assert await found({"refs": "42"}) == ["B"]
            assert await found({"fait": True}) == ["A"]
            assert await found({"memento_id": "42", "refs": "x"}) == []
            assert await found({"title": "C"}) == []  # invisible pour ce jeton
            for bad in ({"kura_category": "technical"}, {"x": None}, {"x": [1]}, {str(i): 1 for i in range(11)}):
                assert (await ko(c, "list_notes", frontmatter=bad))["error"] == "invalid_argument"


async def test_e86_obsidian_uri(env):
    g = env.files["genki"]
    async with running_app(make_settings(env, vault={"obsidian_name": "Mon Vault"})) as app:
        _, tok = make_token(app, grants=ALL | {("_unclassified", "create")})
        async with mcp_client(app, tok) as c:
            uri = "obsidian://open?vault=Mon%20Vault&file=1.%20Projects%2FGenki%2F"
            assert (await ok(c, "read_note", path=g))["obsidian_uri"] == uri + "Genki"
            d = await ok(c, "create_note", title="Été & co", content="x", folder=f"{ROOT}/Genki")
            assert d["obsidian_uri"] == uri + "%C3%89t%C3%A9%20%26%20co"
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "b@test", grants=ALL)
        async with mcp_client(app, tok) as c:
            assert (await ok(c, "read_note", path=g))["obsidian_uri"] is None  # nom du vault non configuré


# -- E87 : reprise des commits ---------------------------------------------------------------------------------


async def test_e87_retry_covers_deletes_renames_and_is_logged(env, caplog):
    """Avant 0.9, la reprise ignorait un fichier supprimé ou déplacé : il partait en « changement humain »."""
    note(env, "Lien.md", "[[Memento]]\n")
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.git.sweep()
        _, tok = make_token(app, grants=ALL)
        _, other = make_token(app, "perso@test", grants={("personal", "read")})
        lock = env.git_dir / "index.lock"
        lock.write_text("")
        async with mcp_client(app, tok) as c:
            e = (await ok(c, "read_note", path=env.files["n02"]))["etag"]
            assert "git" in (await ok(c, "delete_note", path=env.files["n02"], expected_etag=e))["warning"]
            await ok(c, "rename_note", path=env.files["memento"], new_title="Mémo")
            d = await ok(c, "git_status")
            assert [x["tool"] for x in d["pending"]] == ["delete_note", "rename_note"] and d["pending_hidden"] == 0
            assert "index.lock" in d["pending"][0]["last_error"]
            async with mcp_client(app, other) as o:
                hidden = await ok(o, "git_status")
                assert hidden["pending"] == [] and hidden["pending_hidden"] == 2
            assert svc.git.retry_pending() == 0  # toujours bloqué : journalisé, gardé
            assert (await ok(c, "git_status"))["pending"][0]["attempts"] == 2
            lock.unlink()
            assert svc.git.retry_pending() == 2
            d = await ok(c, "git_status")
            assert d["pending"] == [] and d["last_retry"]
    msgs = [r.message for r in caplog.records]
    assert {"git_commit_failed", "git_retry_failed"} <= set(msgs)
    log = git(env.git_dir, env.vault, "log", "-2", "--format=%an %s")
    assert "agent@test kura(delete_note)" in log and "agent@test kura(rename_note)" in log
    assert last_commit(env)[1] == {env.files["memento"], f"{ROOT}/Memento/Mémo.md", "Lien.md"}
    status = git(env.git_dir, env.vault, "status", "--porcelain").splitlines()
    assert [x for x in status if ".trash/" not in x] == []


def test_e87_stale_git_lock_is_removed_recent_one_is_kept(env):
    from kura.services import build_services

    svc = build_services(make_settings(env))
    p = env.vault / env.files["memento"]
    args = {"token_name": "a@b", "token_id": "t", "tool": "edit_note", "request_id": "r"}
    lock = env.git_dir / "index.lock"
    lock.write_text("")
    p.write_text(p.read_text() + "\nun\n")
    with pytest.raises(GitError):
        svc.git.commit_path(p, **args)
    old = time.time() - svc.git.cfg.timeout_seconds - 120
    os.utime(lock, (old, old))
    assert svc.git.commit_path(p, **args) and not lock.exists()


# -- E88 : domaines, catégorie des sous-dossiers, liens du front matter -----------------------------------------


async def test_e92_domains_come_from_memento_no_list_in_kura(env):
    """Aucune liste : dossier réutilisé sans casse ni accents, sinon créé et signalé."""
    templates(env)
    note(env, f"{ROOT}/Santé/Ancien/Ancien.md", "x\n")
    note(env, f"{ROOT}/Secret/S.md", "x\n", "personal")
    async with running_app(project_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        svc.folders.set_many({ROOT: "Technical", f"{ROOT}/Secret": "Personal"})
        _, tok = make_token(app, grants=ALL | {("_unclassified", "create")}, caps={"tree"})
        async with mcp_client(app, tok) as c:
            for i, raw in enumerate(("Santé", "santé", "SANTE", " sante ")):
                d = await ok(c, "create_project", domain=raw, name=f"P{i}")
                assert d["folder"] == f"{ROOT}/Santé/P{i}" and d["domain"] == "Santé" and d["domain_created"] is False
            d = await ok(c, "create_project", domain="Amis & Social", name="Fête")
            assert d["domain_created"] is True and d["folder"] == f"{ROOT}/Amis & Social/Fête"
            assert "Amis & Social" in d["guidance"][0] and "Santé" in d["guidance"][0]
            assert "Secret" not in d["guidance"][0]  # dossier invisible pour ce jeton : jamais nommé
            assert (await ok(c, "create_project", domain="Amis & Social", name="Bal"))["domain_created"] is False
            for bad in ("a/b", ".x", "", "a:b"):
                d = await ko(c, "create_project", domain=bad, name="X")
                assert d["error"] == "invalid_argument", bad
            await ok(c, "create_note", title="A", content="x", folder=f"{ROOT}/Genki", domain="Patrimoine")
    assert fm_of(env, f"{ROOT}/Santé/P2/P2.md")["domain"] == "Santé"


def test_e92_old_domains_key_in_config_is_ignored():
    assert not hasattr(ProjectsConfig.model_validate({"domains": ["tech"]}), "domains")


async def test_e91_vault_and_project_settings_apply_without_restart(env):
    templates(env)
    note(env, "Regles.md", "Mes règles.\n")
    note(env, "Modeles/Essai.md", "e\n")
    note(env, "2. Areas/Zone.md", "z\n")
    async with running_app(make_settings(env)) as app:
        rt = app.state.services.runtime
        app.state.services.folders.set_many({"2. Areas": "Technical"})
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        async with mcp_client(app, tok) as c:
            assert (await ok(c, "read_note", path=env.files["genki"]))["obsidian_uri"] is None
            rt.validate_and_save({"obsidian_name": " Coffre ", "guide_path": "Regles.md", "templates_dir": "Modeles/"})
            assert "vault=Coffre&" in (await ok(c, "read_note", path=env.files["genki"]))["obsidian_uri"]
            assert "Mes règles." in str(await ok(c, "get_guide"))
            await ok(c, "get_template", name="Essai")
            rt.validate_and_save({"templates_dir": TPL, "projects_root": "2. Areas"})
            d = await ok(c, "create_project", domain="Maison", name="Serre")
            assert d["folder"] == "2. Areas/Maison/Serre"
            rt.validate_and_save({"guide_path": ""})  # vide : guide à la racine
            assert "Mes règles." not in str(await ok(c, "get_guide"))
    for bad in ({"guide_path": "../x.md"}, {"guide_path": "x.txt"}, {"projects_root": ""}, {"templates_dir": "/a"},
                {"obsidian_name": "a\nb"}):  # fmt: skip
        with pytest.raises(ValueError):
            rt.validate_and_save(bad)


async def test_e88_new_subfolder_inherits_parent_category(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        svc.folders.set_many({ROOT: "Technical"})
        _, tok = make_token(app, grants=ALL, caps={"tree"})
        async with mcp_client(app, tok) as c:
            d = await ok(c, "create_note", title="N", content="x", folder=f"{ROOT}/Neuf/Sous")
            assert d["category"] == "Technical"
            for _ in range(2):  # avant et après un scan
                folders = {f["path"]: f["category"] for f in (await ok(c, "list_folders"))["folders"]}
                assert folders[f"{ROOT}/Neuf"] == folders[f"{ROOT}/Neuf/Sous"] == "Technical"
                svc.indexer.scan()


async def test_e88_backlinks_see_frontmatter_links(env):
    note(env, "2. Areas/Corps.md", "x\n")
    note(env, f"{ROOT}/P.md", "Sans lien dans le corps.\n")
    p = env.vault / f"{ROOT}/P.md"
    p.write_text(p.read_text().replace("type: note", 'type: project\nareas: ["[[Corps]]", "[[Perdue|x]]"]'))
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            d = await ok(c, "backlinks", path="2. Areas/Corps.md")
            assert [b["path"] for b in d["backlinks"]] == [f"{ROOT}/P.md"]
            assert "Perdue" in {b["link"] for b in (await ok(c, "broken_links"))["broken"]}


# -- E89 : notes actives et archives --------------------------------------------------------------------------


async def test_e89_search_active_or_archives_never_both(env):
    note(env, f"{ROOT}/Actif.md", "quokka\n")
    note(env, "4. Archives/Projects/Vieux.md", "quokka\n")
    note(env, "4. Archives/Perso.md", "quokka\n", "personal")
    note(env, f"{ROOT}/Genki/Archives/Local.md", "quokka\n")
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:

            async def found(tool: str, **kw) -> tuple[list[str], dict]:
                d = await ok(c, tool, query="quokka", **kw)
                return sorted(r["title"] for r in d["results"]), d

            titles, d = await found("search_notes")
            assert titles == ["Actif", "Local"]
            assert d["scope"] == "active" and d["archived_matches"] == 1  # la note invisible n'est pas comptée
            titles, d = await found("search_archives")
            assert titles == ["Vieux"] and d["scope"] == "archives"
            # Même en visant le dossier : la règle ne change pas, le nombre oriente l'agent.
            titles, d = await found("search_notes", path_prefix="4. Archives")
            assert titles == [] and d["archived_matches"] == 1
            assert (await found("search_archives", frontmatter={"title": "Autre"}))[0] == []
            # Réglage de l'admin, sans redémarrage : tous les dossiers « Archives », à toute profondeur.
            svc.runtime.validate_and_save({"archive_dirs": ["4. archives", "**/Archives/**"]})
            assert (await found("search_notes"))[0] == ["Actif"]
            assert (await found("search_archives"))[0] == ["Local", "Vieux"]
            svc.runtime.validate_and_save({"archive_dirs": []})
            assert (await found("search_notes"))[0] == ["Actif", "Local", "Vieux"]
            # Lisible comme avant : archiver ne retire aucun droit. Et les agents voient les deux recherches.
            await ok(c, "read_note", path="4. Archives/Projects/Vieux.md")
            tools = {t.name: t.description for t in (await c.list_tools()).tools}
            assert "search_archives" in tools["search_notes"] and "SEULEMENT" in tools["search_archives"]
            assert "search_archives" in c.instructions
