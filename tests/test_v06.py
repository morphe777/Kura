"""Lot 0.6 (docs/ECARTS.md E70) : front matter kura_*, classifier local. Un test par règle, l'ID dans le nom."""

from __future__ import annotations

import pytest

from kura import frontmatter as fmod
from kura import policy
from kura.roles import RoleError
from kura.tokens import TokenError, TokenSpec
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app

TECH_RW = {("technical", "read"), ("technical", "write"), ("technical", "meta")}
UNC_RW = {("_unclassified", "read"), ("_unclassified", "write")}


async def etag(c, path: str) -> str:
    err, d = await call(c, "read_note", path=path)
    assert not err, d
    return d["etag"]


async def test_e70_read_note_hides_kura_keys_and_gives_category(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, grants=TECH_RW)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path=env.files["genki"])
        assert not err, d
        assert d["category"] == "Technical" and d["id"] == "01JE8Z6Q3K7M2V9X4T5R0B1C2D"
        assert not [k for k in d["frontmatter"] if k.startswith("kura_")]
        assert d["frontmatter"]["custom_key"] == "valeur inconnue" and "created" in d["frontmatter"]
        assert "hash" not in d  # réservé au classifier


async def test_e70_note_without_frontmatter_is_unclassified_and_writable(env):
    """Une note écrite dans Obsidian sans front matter : non classée (visible du seul rôle « Non classée »),
    et la première écriture d'un agent crée le bloc."""
    nofm = env.files["nofm"]
    async with running_app(make_settings(env)) as app:
        _, tech = make_token(app, "tech@test", grants=TECH_RW)
        _, unc = make_token(app, "unc@test", grants=UNC_RW)
        async with mcp_client(app, tech) as c:
            assert (await call(c, "read_note", path=nofm))[1]["error"] == "not_found"
        async with mcp_client(app, unc) as c:
            err, d = await call(c, "read_note", path=nofm)
            assert not err and d["category"] is None and d["frontmatter"] == {}, d
            err, d = await call(c, "append_to_note", path=nofm, content="Ajout.", expected_etag=d["etag"])
            assert not err, d
    text = (env.vault / nofm).read_text()
    fm = fmod.parse(text).frontmatter
    assert text.startswith("---\n") and set(fm) == {"updated", "kura_last_editor"}
    assert fm["kura_last_editor"] == "unc@test"
    assert fmod.parse(text).body.startswith("# Juste du texte")


async def test_e70_agent_write_keeps_kura_keys(env):
    g = env.files["genki"]
    before = fmod.parse((env.vault / g).read_text()).frontmatter
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "w@test", grants=TECH_RW)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "update_frontmatter", path=g, fields={"status": "x"}, expected_etag=await etag(c, g))
            assert not err, d
            err, d = await call(
                c, "update_frontmatter", path=g, fields={"kura_new": "x"}, expected_etag=await etag(c, g)
            )
            assert err and d["error"] == "forbidden"
    after = fmod.parse((env.vault / g).read_text()).frontmatter
    for k in ("kura_id", "kura_category", "kura_agent_edit"):
        assert after[k] == before[k]
    assert after["kura_last_editor"] == "w@test" and "kura_new" not in after


async def test_e70_replaced_category_new_one_decides(env):
    """Une note d'une catégorie remplacée se juge sur la catégorie qui la remplace (lecture, recherche)."""
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, per = make_token(app, "per@test", grants={("personal", "read")})
        _, tech = make_token(app, "tech@test", grants={("technical", "read")})
        svc.categories.update("Technical", "Technique", "", 1, "Personal")
        async with mcp_client(app, per) as c:
            err, d = await call(c, "read_note", path=env.files["genki"])
            assert not err and d["category"] == "Personal", d
            err, d = await call(c, "search_notes", query="kumquat")
            assert not err and [r["path"] for r in d["results"]] == [env.files["genki"]], d
        async with mcp_client(app, tech) as c:
            assert (await call(c, "read_note", path=env.files["genki"]))[1]["error"] == "not_found"


# -- Droits : Métadonnées, Classement (E70) -------------------------------------------------------


async def test_e70_meta_right_separate_from_write(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        _, body = make_token(app, "body@test", grants={("technical", "write")})
        _, meta = make_token(app, "meta@test", grants={("technical", "meta")})
        async with mcp_client(app, body) as c:
            assert "update_frontmatter" not in {t.name for t in (await c.list_tools()).tools}
            err, d = await call(c, "append_to_note", path=g, content="x", expected_etag=await etag(c, g))
            assert not err, d
        async with mcp_client(app, meta) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert "update_frontmatter" in names and "edit_note" not in names
            err, d = await call(c, "update_frontmatter", path=g, fields={"status": "x"}, expected_etag=await etag(c, g))
            assert not err, d
            err, d = await call(c, "append_to_note", path=g, content="x", expected_etag=await etag(c, g))
            assert err and d["error"] == "forbidden"


def test_e70_classifier_reads_everything_and_nothing_else():
    cat = frozenset({"technical", "health"})
    g = policy.classifier_grants(frozenset({("technical", "write")}), frozenset({"classify"}), cat)
    assert g == {("technical", "read"), ("health", "read"), (policy.UNCLASSIFIED, "read")}
    plain = frozenset({("technical", "write")})
    assert policy.classifier_grants(plain, frozenset(), cat) == plain


async def test_e70_classifier_role_and_token_are_dedicated(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        with pytest.raises(RoleError, match="Classement"):
            svc.roles.create("cls-w", "", {"classify"}, {("technical", "write")})
        with pytest.raises(RoleError, match="Classement"):
            svc.roles.create("cls-t", "", {"classify", "tree"}, set())
        cls = svc.roles.create("cls", "", {"classify"}, set())
        writer = svc.roles.create("writer", "", set(), {("technical", "write")})
        with pytest.raises(TokenError, match="Classement"):
            svc.tokens.create(TokenSpec(name="mix", agent="mix", roles=[cls, writer]))
        _, tok = svc.tokens.create(TokenSpec(name="classifier", agent="cls", roles=[cls]))
        async with mcp_client(app, tok) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"list_notes_index", "set_classification", "read_note"} <= names
            assert not names & {"edit_note", "update_frontmatter", "create_note", "move_note", "delete_note"}
            for key in ("health", "nofm", "unknown_sens"):
                err, d = await call(c, "read_note", path=env.files[key])
                assert not err, (key, d)


# -- Index et classement (E70) --------------------------------------------------------------------


async def classifier(app):
    rid = app.state.services.roles.create("classifier-test", "", {"classify"}, set())
    return make_token(app, "classifier@test", roles=[rid])[1]


async def test_e70_list_notes_index_paginated_with_hash_and_state(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tok = await classifier(app)
        svc.categories.update("Finance", "Finances", "", 3, "Personal")
        async with mcp_client(app, tok) as c:
            items, cursor = [], None
            while True:
                err, d = await call(c, "list_notes_index", limit=7, **({"cursor": cursor} if cursor else {}))
                assert not err, d
                items += d["items"]
                cursor = d["next_cursor"]
                if not cursor:
                    break
            by = {i["path"]: i for i in items}
            assert len(by) == len(items) == svc.db.scalar("SELECT COUNT(*) FROM notes WHERE parse_error IS NULL")
            genki = by[env.files["genki"]]
            err, d = await call(c, "read_note", path=env.files["genki"])
            assert genki["hash"] == d["hash"] and len(d["hash"]) == 64 and d["kura"]["category"] == "technical"
            assert genki["category"] == "Technical" and not genki["to_classify"] and genki["author"] is None
            assert by[env.files["nofm"]]["category"] is None and by[env.files["nofm"]]["to_classify"]
            assert by[env.files["unknown_sens"]]["to_classify"]
            fin = by[env.files["finance"]]
            assert fin["replaced_by"] == "Personal" and fin["to_classify"]
            assert genki["mtime"].endswith("Z")
            err, d = await call(c, "list_notes_index", cursor="pas valide !")
            assert err and d["error"] == "invalid_argument"


async def test_e70_set_classification_writes_four_keys_only(env):
    g = env.files["genki"]
    before = fmod.parse((env.vault / g).read_text()).frontmatter
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tok = await classifier(app)
        async with mcp_client(app, tok) as c:
            h = (await call(c, "read_note", path=g))[1]["hash"]
            err, d = await call(
                c,
                "set_classification",
                path=g,
                category="personal",
                confidence=0.87,
                source="classifier",
                expected_hash=h,
            )
            assert not err, d
            assert d["category"] == "Personal" and d["hash"] == h  # l'empreinte ignore les clés kura_*
            items = (await call(c, "list_notes_index", limit=1000))[1]["items"]
            assert next(i for i in items if i["path"] == g)["class_source"] == "classifier"
        after = fmod.parse((env.vault / g).read_text()).frontmatter
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert changed == set(policy.CLASSIFICATION_FIELDS)
        assert after["kura_category"] == "Personal" and after["kura_confidence"] == 0.87
        assert after["updated"] == before["updated"] and after["kura_last_editor"] == "mehdi"
        n = svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE tool_or_action='set_classification' AND status='ok'")
        assert n == 1


async def test_e70_set_classification_refusals(env):
    g = env.files["genki"]
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tok = await classifier(app)
        svc.categories.update("Finance", "Finances", "", 3, "Personal")
        async with mcp_client(app, tok) as c:
            h = (await call(c, "read_note", path=g))[1]["hash"]

            async def classify(**kw):
                args = {"path": g, "category": "Technical", "confidence": 0.5, "source": "classifier"}
                return await call(c, "set_classification", **(args | {"expected_hash": h} | kw))

            assert (await classify(category="Inconnue"))[1]["error"] == "invalid_argument"
            err, d = await classify(category="Finance")  # remplacée
            assert err and "Personal" in d["message"]
            assert (await classify(confidence=1.5))[1]["error"] == "invalid_argument"
            assert (await classify(source="robot"))[1]["error"] == "invalid_argument"
            assert (await classify(expected_hash="0" * 64))[1]["error"] == "conflict"
            assert not (await classify(source="human"))[0]
            err, d = await classify(category="Personal")  # validé par un humain : pas de retour en arrière
            assert err and d["error"] == "forbidden"
            assert not (await classify(category="Personal", source="human"))[0]
        # Une modification du corps (ici dans Obsidian) change l'empreinte : l'ancien hash est refusé.
        text = (env.vault / g).read_text().replace("Préambule", "Préambule modifié")
        (env.vault / g).write_text(text)
        svc.indexer.scan()
        async with mcp_client(app, tok) as c:
            err, d = await call(
                c, "set_classification", path=g, category="Personal", confidence=1, source="human", expected_hash=h
            )
            assert err and d["error"] == "conflict"


# -- Ajout automatique du front matter (E70) ------------------------------------------------------


def test_e70_auto_frontmatter_off_by_default_then_completes_and_migrates(env, monkeypatch):
    import subprocess
    import time

    from kura import normalize as nmod
    from kura.normalize import normalize, pending_count

    monkeypatch.setattr(nmod, "BATCH", 10)
    from kura.services import build_services

    legacy = env.vault / "Ancienne.md"
    legacy.write_text(
        "---\nid: 01OLD\ntitle: Ancienne\nsensitivity: health\nagent_edit: false\ncreated: 01-11-2026 10:00\n"
        "updated: 02-11-2026 11:00\nupdated_by: mehdi\nstatus: todo\n---\nCorps intact.\n"
    )
    svc = build_services(make_settings(env))
    svc.indexer.scan()
    later = time.time() + 3600  # toutes les notes sont « stables »
    pending = pending_count(svc)
    assert pending >= 30  # le vault de test est au format d'avant 0.6
    assert normalize(svc, now=later).done == []  # interrupteur désactivé par défaut
    svc.runtime.validate_and_save({"auto_frontmatter": True})
    nofm_before = (env.vault / env.files["nofm"]).read_text()
    assert normalize(svc).done == []  # notes modifiées il y a moins de 5 minutes : pas touchées
    stats = normalize(svc, now=later)
    assert len(stats.done) == 10 and stats.errors == 0 and len(stats.commits) == 1  # lot borné, un commit
    while normalize(svc, now=later).done:
        pass
    assert pending_count(svc) == 0
    fm = fmod.parse(legacy.read_text())
    assert fm.body == "Corps intact.\n"
    assert fm.frontmatter == {
        "title": "Ancienne",
        "created": "01-11-2026 10:00",
        "updated": "02-11-2026 11:00",
        "status": "todo",
        "kura_id": "01OLD",
        "kura_category": "health",
        "kura_agent_edit": False,
        "kura_last_editor": "mehdi",
    }
    nofm = fmod.parse((env.vault / env.files["nofm"]).read_text())
    assert set(nofm.frontmatter) == {"kura_id"} and nofm.body == nofm_before
    assert "kura_author" not in nofm.frontmatter  # créée par un humain
    # front matter illisible : jamais réparé
    assert (env.vault / env.files["badyaml"]).read_text().startswith("---\ntitle: [non fermé")
    log = subprocess.run(
        ["git", f"--git-dir={env.git_dir}", "log", "--format=%an %s", "-n", "1"], capture_output=True, text=True
    ).stdout
    assert log.startswith("kura kura(frontmatter): ")
    with pytest.raises(ValueError):
        svc.runtime.validate_and_save({"auto_frontmatter": "oui"})


async def test_e70_auto_frontmatter_switch_in_admin(env):
    from tests.test_admin import logged_in, page_csrf

    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        r = await c.get("/admin/settings")
        assert 'name="auto_frontmatter"' in r.text and "note(s) à compléter" in r.text
        csrf = await page_csrf(c, "/admin/settings")
        form = {
            "csrf_token": csrf,
            "inbox_dir": "0. Inbox-Agents",
            "auto_frontmatter_shown": "1",
            "auto_frontmatter": "on",
            **{k: "100" for k in ("rate_per_min", "rate_per_day", "bytes_per_hour", "breaker_notes")},
            "breaker_window_min": "10",
            "audit_retention_days": "365",
        }
        r = await c.post("/admin/settings", data=form)
        assert r.status_code == 303, r.text
        assert app.state.services.runtime.auto_frontmatter() is True
        form.pop("auto_frontmatter")
        r = await c.post("/admin/settings", data=form)
        assert r.status_code == 303 and app.state.services.runtime.auto_frontmatter() is False


def test_e70_migration_0005_on_populated_05_database(env, monkeypatch, tmp_path):
    """Base 0.5 en service (rôles, droits, notes indexées) → 0005 : Métadonnées là où il y avait Écriture,
    liens rôle ↔ jeton intacts, notes à réindexer."""
    from kura import db as dbmod

    real = dbmod._migrations()
    monkeypatch.setattr(dbmod, "_migrations", lambda: [m for m in real if m[0] < 5])
    d = dbmod.Database(tmp_path / "k.db")
    d.migrate()
    d.execute(
        "INSERT INTO roles (id, name, description, caps, created_at, updated_at) VALUES (7,'Rédacteur','','[]','x','x')"
    )
    d.execute(
        "INSERT INTO role_rights (role_id, category, \"right\") VALUES (7,'technical','read'), "
        "(7,'technical','write'), (7,'_unclassified','create')"
    )
    d.execute(
        "INSERT INTO notes (path, title, mtime, size, content_hash, indexed_at) VALUES ('a.md', 'a', 123, 1, 'e', 'x')"
    )
    monkeypatch.setattr(dbmod, "_migrations", lambda: real)
    d.migrate(backup_dir=tmp_path)
    grants = {(r[0], r[1]) for r in d.fetchall('SELECT category, "right" FROM role_rights WHERE role_id=7')}
    assert grants == {("technical", "read"), ("technical", "write"), ("technical", "meta"), ("_unclassified", "create")}
    assert d.scalar("SELECT mtime FROM notes WHERE path='a.md'") == 0
    assert d.scalar("SELECT content_hash FROM notes WHERE path='a.md'") == ""  # 0006 : relecture complète
    d.execute("INSERT INTO role_rights (role_id, category, \"right\") VALUES (7, 'health', 'meta')")
    with pytest.raises(Exception, match="CHECK"):
        d.execute("INSERT INTO role_rights (role_id, category, \"right\") VALUES (7, 'health', 'admin')")
    with pytest.raises(Exception, match="FOREIGN KEY"):
        d.execute("INSERT INTO role_rights (role_id, category, \"right\") VALUES (99, 'health', 'read')")


def test_e70_scan_restores_notes_indexed_before_06(env):
    """Bug 0.6.0 (vu en prod) : une note indexée en 0.5 (class_hash NULL, colonnes lues dans les anciennes
    clés) et inchangée sur disque n'était pas relue par le scan incrémental : hash null dans list_notes_index."""
    from kura.services import build_services

    svc = build_services(make_settings(env))
    svc.indexer.scan()
    g = env.files["genki"]
    svc.db.execute("UPDATE notes SET class_hash = NULL, sensitivity = 'personal', mtime = 0")  # état 0.5 + 0005
    svc.indexer.scan()
    row = svc.db.fetchone("SELECT class_hash, sensitivity FROM notes WHERE path = ?", (g,))
    assert row[0] == svc.vault.read(g).class_hash and row[1] == "technical"
    assert svc.db.scalar("SELECT COUNT(*) FROM notes WHERE class_hash IS NULL AND parse_error IS NULL") == 0
