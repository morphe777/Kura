"""Rôles standard créés à l'installation (docs/ECARTS.md E72)."""

from __future__ import annotations

import kura.db as dbmod
from kura.db import Database
from kura.tokens import TokenSpec
from tests.conftest import make_settings
from tests.helpers import mcp_client, running_app

L12 = {"technical", "personal"}  # niveaux 1 et 2 du catalogue de départ


def by_name(svc):
    return {r.name: r for r in svc.roles.list()}


async def test_e72_standard_roles_on_fresh_install(env):
    async with running_app(make_settings(env)) as app:
        roles = by_name(app.state.services)
        assert {"Classifier", "Lecteur", "Rédacteur", "Rangement"} <= set(roles)
        cl = roles["Classifier"]
        assert cl.caps == {"classify"} and cl.grants == frozenset()
        assert roles["Lecteur"].caps == frozenset()
        assert roles["Lecteur"].grants == {(c, "read") for c in L12}
        red = roles["Rédacteur"]
        assert red.caps == frozenset()
        assert red.grants == {(c, r) for c in L12 for r in ("read", "write", "meta", "create")} | {
            ("_unclassified", "create")
        }
        ran = roles["Rangement"]
        assert ran.caps == {"tree"}
        assert ran.grants == {(c, r) for c in L12 for r in ("read", "meta", "move")}
        # jamais de Suppression, jamais les niveaux 3 et 4
        for r in roles.values():
            assert not any(right == "delete" for _c, right in r.grants)
            assert not {c for c, _ in r.grants} & {"finance", "security-sensitive", "health"}
        assert all(r.description for r in roles.values())


async def test_e72_classifier_role_alone_makes_a_classifier_token(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        rid = by_name(svc)["Classifier"].id
        _tid, plain = svc.tokens.create(TokenSpec(name="classy", agent="classy", llm="local", roles=[rid]))
        async with mcp_client(app, plain) as c:
            tools = {t.name for t in (await c.list_tools()).tools}
        assert {"set_classification", "list_notes_index", "read_note"} <= tools
        assert not tools & {"edit_note", "create_note", "move_note", "delete_note", "update_frontmatter"}


def test_e72_migration_respects_existing_roles_and_levels(tmp_path, monkeypatch):
    every = dbmod._migrations()
    monkeypatch.setattr(dbmod, "_migrations", lambda: [m for m in every if m[0] < 7])
    db = Database(tmp_path / "k.db")
    db.migrate()
    now = "2026-12-01T00:00:00Z"
    # un rôle « lecteur » à moi (casse différente), et Personnel passé en niveau 3 avant la mise à jour
    db.execute(
        "INSERT INTO roles (name, description, caps, created_at, updated_at) VALUES ('lecteur','à moi','[]',?,?)",
        (now, now),
    )
    mine = db.scalar("SELECT id FROM roles WHERE name='lecteur'")
    db.execute("INSERT INTO role_rights (role_id, category, \"right\") VALUES (?, 'health', 'read')", (mine,))
    db.execute("UPDATE categories SET level=3 WHERE name='personal'")
    monkeypatch.setattr(dbmod, "_migrations", lambda: every)
    db.migrate()
    names = [r[0] for r in db.fetchall("SELECT name FROM roles ORDER BY name")]
    assert "Lecteur" not in names and names.count("lecteur") == 1
    assert {"Classifier", "Rédacteur", "Rangement"} <= set(names)
    rights = {tuple(r) for r in db.fetchall('SELECT category, "right" FROM role_rights WHERE role_id=?', (mine,))}
    assert rights == {("health", "read")}  # mon rôle n'est pas touché
    red = db.scalar("SELECT id FROM roles WHERE name='Rédacteur'")
    cats = {r[0] for r in db.fetchall("SELECT DISTINCT category FROM role_rights WHERE role_id=?", (red,))}
    assert cats == {"technical", "_unclassified"}  # Personnel n'est plus de niveau 1 ou 2
    db.close()
