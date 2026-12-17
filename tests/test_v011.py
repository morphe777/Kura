"""Lot 0.11 : catégorie jamais exposée aux IA (E94), plus de champ ``projects`` vide (E95), ``updated`` après
``append_to_note``. Un test par règle, l'ID dans le nom."""

from __future__ import annotations

import json

import pytest

from kura import frontmatter as fmod
from kura import policy
from kura.categories import CategoryError
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.test_v05 import note

ALL = {(k, r) for k in ("technical", "personal", "_unclassified") for r in policy.RIGHTS}
SECRET = "Coffre-Fort"  # nom technique de la catégorie cachée
BOX = "2. Areas/Boite"


async def ok(c, tool: str, **args) -> dict:
    err, d = await call(c, tool, **args)
    assert not err, (tool, d)
    return d


async def ko(c, tool: str, **args) -> dict:
    err, d = await call(c, tool, **args)
    assert err, (tool, d)
    return d


def hidden_vault(env) -> None:
    """Une note de la catégorie cachée parmi des notes visibles, et un dossier caché qui contient une note
    non classée et un sous-dossier d'une catégorie ordinaire."""
    note(env, f"{BOX}/Visible.md", "zorglub visible\n")
    note(env, f"{BOX}/Liens.md", "[[Trésor]] [[Intime]] [[Visible]]\n")  # texte de Mehdi : visible tel quel
    note(env, f"{BOX}/Trésor.md", "zorglub trésor\n", SECRET)
    note(env, f"{BOX}/Coffre/Intime.md", "zorglub intime\n", None)
    note(env, f"{BOX}/Coffre/Sous/Plan.md", "zorglub plan\n")


def hide(app) -> None:
    svc = app.state.services
    svc.categories.create(SECRET, "Coffre", "Ne jamais montrer.", 4, ai_hidden=True)
    svc.folders.set_many({f"{BOX}/Coffre": SECRET})
    svc.indexer.scan()


def leaks(d: object) -> bool:
    text = json.dumps(d, ensure_ascii=False).casefold()
    return any(w in text for w in ("coffre", "trésor", "intime", "plan.md"))


# -- E94 : catégorie jamais exposée aux IA ---------------------------------------------------------


async def test_e94_hidden_category_never_exposed_even_with_all_rights(env):
    hidden_vault(env)
    async with running_app(make_settings(env)) as app:
        hide(app)
        # Droits complets, y compris sur la catégorie cachée : ils ne comptent pas.
        grants = ALL | {(SECRET.lower(), r) for r in policy.RIGHTS}
        _, tok = make_token(app, grants=grants, caps={"tree"})
        async with mcp_client(app, tok) as c:
            for tool, args in (
                ("whoami", {}),
                ("list_categories", {}),
                ("list_folders", {}),
                ("list_changes", {}),
                ("git_status", {}),
                ("search_notes", {"query": "zorglub"}),
                ("search_archives", {"query": "zorglub"}),
                ("list_notes", {"folder": BOX, "recursive": True}),
            ):
                d = await ok(c, tool, **args)
                assert not leaks(d), (tool, d)
            found = await ok(c, "search_notes", query="zorglub")
            assert [r["path"] for r in found["results"]] == [f"{BOX}/Visible.md"]
            assert found["archived_matches"] == 0
            # Lire une note cachée = lire une note qui n'existe pas.
            missing = await ko(c, "read_note", path=f"{BOX}/Rien.md")
            for rel in ("Trésor.md", "Coffre/Intime.md", "Coffre/Sous/Plan.md"):
                assert await ko(c, "read_note", path=f"{BOX}/{rel}") == missing
            # Les liens vers une note cachée sont vus comme cassés.
            broken = await ok(c, "broken_links", folder=BOX)
            assert {b["link"] for b in broken["broken"]} == {"Trésor", "Intime"}
            v = await ok(c, "read_note", path=f"{BOX}/Visible.md")
            # Écrire, créer ou renommer dans le dossier caché : refusé comme un dossier interdit.
            d = await ko(c, "create_note", title="Espion", content="x", folder=f"{BOX}/Coffre")
            assert not leaks(d["message"])
            d = await ko(c, "rename_folder", path=BOX, new_name="Autre")
            assert d["error"] in ("forbidden", "not_found") and not leaks(d)
            assert v["category"] == "Technical"


async def test_e94_classifier_cannot_see_or_assign_hidden_category(env):
    hidden_vault(env)
    async with running_app(make_settings(env)) as app:
        hide(app)
        _, tok = make_token(app, name="classy@test", grants=set(), caps={"classify"})
        async with mcp_client(app, tok) as c:
            idx = await ok(c, "list_notes_index")
            mine = [i["path"] for i in idx["items"] if i["path"].startswith(BOX)]
            assert mine == [f"{BOX}/Liens.md", f"{BOX}/Visible.md"]
            d = await ok(c, "read_note", path=f"{BOX}/Visible.md")
            bad = await ko(
                c, "set_classification", path=d["path"], category=SECRET, confidence=0.9,
                source="classifier", expected_hash=d["hash"],
            )  # fmt: skip
            none = await ko(
                c, "set_classification", path=d["path"], category="Nulle-Part", confidence=0.9,
                source="classifier", expected_hash=d["hash"],
            )  # fmt: skip
            assert bad == none
            assert await ko(c, "read_note", path=f"{BOX}/Trésor.md") == await ko(c, "read_note", path="Rien.md")


async def test_e94_admin_rules_replacement_and_flag(env):
    async with running_app(make_settings(env)) as app:
        cats = app.state.services.categories
        cats.create(SECRET, "Coffre", "", 4, ai_hidden=True)
        cats.create("Ancienne", "Ancienne", "", 1)
        with pytest.raises(CategoryError, match="jamais exposée"):
            cats.update("Ancienne", "Ancienne", "", 1, SECRET)
        cats.create("Cible", "Cible", "", 1)
        cats.update("Ancienne", "Ancienne", "", 1, "Cible")
        with pytest.raises(CategoryError, match="remplacée par"):
            cats.update("Cible", "Cible", "", 1, None, True)
        # ai_hidden absent : inchangé.
        cats.update(SECRET, "Coffre 2", "", 4, None)
        assert cats.get(SECRET).ai_hidden and cats.hidden_keys() == {SECRET.lower()}
        assert SECRET not in [c.name for c in cats.exposed()]
        cats.update(SECRET, "Coffre 2", "", 4, None, False)
        assert not cats.get(SECRET).ai_hidden


def test_e94_policy_hidden_dirs_case_and_source_root():
    s = policy.Scope(hidden_dirs=("2. Areas/Coffre", "docs:"), sources=frozenset({"vault", "docs"}))
    assert policy.in_hidden_dir(s, "2. areas/coffre/x.md")
    assert policy.in_hidden_dir(s, "2. Areas/Coffre")
    assert not policy.in_hidden_dir(s, "2. Areas/Coffre-2/x.md")
    assert policy.in_hidden_dir(s, "docs:a/b.md")
    assert not policy.path_in_scope(s, "docs:a.md").allowed
    t = policy.Scope(hidden=frozenset({"coffre"}), catalog=frozenset({"coffre", "old"}), replaced=(("old", "coffre"),))
    assert policy.is_hidden_category(t, "Coffre") and policy.is_hidden_category(t, "OLD")
    assert not policy.is_hidden_category(t, "technical") and not policy.is_hidden_category(t, None)
    assert policy.Scope.from_json(t.to_json()) == t


# -- E95 : plus de champ projects vide -------------------------------------------------------------


async def test_e95_create_note_without_projects_writes_no_projects_field(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            a = await ok(c, "create_note", title="Sans projet", content="x")
            b = await ok(c, "create_note", title="Avec projet", content="x", projects=["genki"])
    assert "projects" not in fmod.parse((env.vault / a["path"]).read_text()).frontmatter
    assert fmod.parse((env.vault / b["path"]).read_text()).frontmatter["projects"] == ["genki"]


# -- Backlog 16-12-2026 : vérifications -------------------------------------------------------------


async def test_append_to_note_updates_updated_field(env):
    note(env, "Notes/Journal.md", "## Faits\n\n- un\n")
    async with running_app(make_settings(env)) as app:
        app.state.services.indexer.scan()
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            e = (await ok(c, "read_note", path="Notes/Journal.md"))["etag"]
            await ok(c, "append_to_note", path="Notes/Journal.md", content="- deux", heading="Faits", expected_etag=e)
    data = fmod.parse((env.vault / "Notes/Journal.md").read_text()).frontmatter
    assert data["updated"] != "2026-11-02" and data["kura_last_editor"] == "agent@test"
