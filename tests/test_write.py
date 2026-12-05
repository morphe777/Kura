"""Écriture + git (docs/specs/07 « Écriture »)."""

from __future__ import annotations

import datetime as dt
import re

import pytest

from kura import frontmatter as fmod
from kura.util import parse_fm_date
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.vaultgen import git

RW = {"can_write": True}


def log_entries(env, *args):
    return git(env.git_dir, env.vault, "log", "--format=%H%x1f%an%x1f%ae%x1f%B%x1e", *args)


def files_in(env, sha):
    out = git(env.git_dir, env.vault, "show", "--name-only", "--format=", sha)
    return [x for x in out.splitlines() if x]


async def read(c, path):
    err, d = await call(c, "read_note", path=path)
    assert not err, d
    return d


async def test_edit_note_occurrences_and_etag(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "claude-code@anthropic", **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["genki"])
            err, r = await call(
                c, "edit_note", path=env.files["genki"], old_text="introuvable", new_text="x", expected_etag=d["etag"]
            )
            assert err and r["error"] == "invalid_argument" and "0 fois" in r["message"]
            err, r = await call(
                c, "edit_note", path=env.files["genki"], old_text="Genki", new_text="x", expected_etag=d["etag"]
            )
            assert err and r["error"] == "invalid_argument" and "fois" in r["message"]
            # le front matter n'est jamais touché par edit_note
            err, r = await call(
                c,
                "edit_note",
                path=env.files["genki"],
                old_text="kura_category: technical",
                new_text="kura_category: health",
                expected_etag=d["etag"],
            )
            assert err and r["error"] == "invalid_argument"
            err, r = await call(
                c,
                "edit_note",
                path=env.files["genki"],
                old_text="kumquat",
                new_text="pamplemousse",
                expected_etag=d["etag"],
            )
            assert not err, r
            assert r["etag"] != d["etag"] and len(r["commit"]) == 40
            text = (env.vault / env.files["genki"]).read_text()
            assert "pamplemousse" in text and "kumquat" not in text
            # etag périmé (déjà consommé)
            err, r2 = await call(
                c, "edit_note", path=env.files["genki"], old_text="pamplemousse", new_text="y", expected_etag=d["etag"]
            )
            assert err and r2["error"] == "conflict"
            # etag manquant / invalide
            err, r3 = await call(
                c, "edit_note", path=env.files["genki"], old_text="pamplemousse", new_text="y", expected_etag=""
            )
            assert err and r3["error"] == "conflict"


async def test_conflict_when_human_edits_between_read_and_write(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["memento"])
            p = env.vault / env.files["memento"]
            human = p.read_text() + "\nÉdition humaine dans Obsidian.\n"
            p.write_text(human)
            err, r = await call(
                c, "append_to_note", path=env.files["memento"], content="agent", expected_etag=d["etag"]
            )
            assert err and r["error"] == "conflict"
            assert p.read_text() == human


async def test_frontmatter_preserved_and_server_fields(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "ava@claude", **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["genki"])
            err, r = await call(c, "append_to_note", path=env.files["genki"], content="Ajout.", expected_etag=d["etag"])
            assert not err
        text = (env.vault / env.files["genki"]).read_text()
        _, inner, body = fmod.split(text)
        keys = [line.split(":")[0] for line in inner.splitlines() if line and not line.startswith(" ")]
        assert keys == [
            "kura_id",
            "title",
            "type",
            "domain",
            "kura_category",
            "projects",
            "kura_agent_edit",
            "status",
            "custom_key",
            "created",
            "updated",
            "kura_last_editor",
            "tags",
        ]
        assert "# commentaire conservé" in inner and "projects: [genki]" in inner
        fm = fmod.parse(text).frontmatter
        assert fm["kura_last_editor"] == "ava@claude"
        # E63 : Kura écrit updated au format Obsidian de l'utilisateur, JJ-MM-AAAA HH:mm, heure locale.
        assert re.fullmatch(r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}", fm["updated"])
        assert parse_fm_date(fm["updated"]).date() in {
            dt.datetime.now(dt.UTC).date(),
            dt.datetime.now(dt.UTC).date() - dt.timedelta(days=1),
            dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1),
        }
        assert fm["created"] == dt.date(2026, 11, 1) and fm["kura_category"] == "technical"
        assert body.rstrip().endswith("Ajout.")


async def test_frozen_and_readonly(env):
    async with running_app(make_settings(env)) as app:
        _, rw = make_token(app, "rw@x", **RW)
        _, ro = make_token(app, "ro@x")
        async with mcp_client(app, rw) as c:
            for key in ("frozen", "frozen_str"):
                d = await read(c, env.files[key])
                for tool, args in [
                    ("edit_note", {"old_text": "Gel", "new_text": "x"}),
                    ("replace_section", {"heading": "Résumé", "content": "x"}),
                    ("append_to_note", {"content": "x"}),
                    ("update_frontmatter", {"fields": {"status": "x"}}),
                ]:
                    err, r = await call(c, tool, path=env.files[key], expected_etag=d["etag"], **args)
                    assert err and r["error"] == "forbidden", (tool, r)
            # note invisible : not_found, pas forbidden
            err, r = await call(c, "append_to_note", path=env.files["health"], content="x", expected_etag="0" * 64)
            assert err and r["error"] == "not_found"
            err, r = await call(c, "append_to_note", path="lien-interne.md", content="x", expected_etag="0" * 64)
            assert err and r["error"] == "not_found"
            err, r = await call(c, "append_to_note", path="Templates/Note.md", content="x", expected_etag="0" * 64)
            assert err and r["error"] == "invalid_path"
        async with mcp_client(app, ro) as c:
            d = await read(c, env.files["genki"])
            err, r = await call(c, "append_to_note", path=env.files["genki"], content="x", expected_etag=d["etag"])
            assert err and r["error"] == "forbidden"


async def test_update_frontmatter_rules(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["genki"])
            for k in ("id", "sensitivity", "agent_edit", "created", "updated", "updated_by", "kura_category", "kura_x"):
                err, r = await call(
                    c, "update_frontmatter", path=env.files["genki"], fields={k: "x"}, expected_etag=d["etag"]
                )
                assert err and r["error"] == "forbidden", k
            err, r = await call(
                c, "update_frontmatter", path=env.files["genki"], fields={"bad key": "x"}, expected_etag=d["etag"]
            )
            assert err and r["error"] == "invalid_argument"
            err, r = await call(
                c,
                "update_frontmatter",
                path=env.files["genki"],
                fields={"status": "archived", "projects": ["genki", "memento"], "custom_key": "x", "due": "2026-12-31"},
                expected_etag=d["etag"],
            )
            assert not err, r
        text = (env.vault / env.files["genki"]).read_text()
        assert "projects: [genki, memento]" in text and "status: archived" in text
        assert "kura_category: technical" in text and "custom_key: x" in text and "due: '2026-12-31'" in text


async def test_replace_and_append_sections(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["genki"])
            err, r = await call(
                c,
                "replace_section",
                path=env.files["genki"],
                heading="Résumé",
                content="Nouveau résumé.",
                expected_etag=d["etag"],
            )
            assert not err
            err, r2 = await call(
                c, "replace_section", path=env.files["genki"], heading="Absent", content="x", expected_etag=r["etag"]
            )
            assert err and r2["error"] == "invalid_argument"
            err, r = await call(
                c,
                "append_to_note",
                path=env.files["genki"],
                heading="Liens",
                content="- [[X]]",
                expected_etag=r["etag"],
            )
            assert not err
            err, r = await call(
                c,
                "append_to_note",
                path=env.files["genki"],
                heading="Architecture",
                content="Ajout archi.",
                expected_etag=r["etag"],
            )
            assert not err
            d2 = await read(c, env.files["dups"])
            err, r3 = await call(
                c, "replace_section", path=env.files["dups"], heading="Notes", content="x", expected_etag=d2["etag"]
            )
            assert err and "ambigu" in r3["message"]
        body = fmod.parse((env.vault / env.files["genki"]).read_text()).body
        assert "## Résumé\n\nNouveau résumé.\n\n## Architecture" in body
        assert "kumquat" not in body
        assert body.rstrip().endswith("## Liens\n\n- [[X]]")
        assert "base est SQLite.\n\nAjout archi.\n\n## À vérifier" in body


async def test_create_note(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, "ava@llm", sensitivities=["technical", "personal"], can_create=True)
        async with mcp_client(app, tok) as c:
            # E62, E70 : un agent ne choisit pas la catégorie ; l'Inbox n'en a pas → note non classée.
            err, r = await call(c, "create_note", title="x", content="y", frontmatter={"kura_category": "personal"})
            assert err and r["error"] == "forbidden"
            err, r = await call(
                c,
                "create_note",
                title="Idée : réseau/VLAN",
                content="Corps.",
                projects=["genki"],
                tags=["idee"],
                frontmatter={"priority": 2},
            )
            assert not err, r
            assert r["path"] == "0. Inbox-Agents/Idée réseau VLAN.md" and len(r["id"]) == 26
            err, r2 = await call(c, "create_note", title="Idée : réseau/VLAN", content="Encore.")
            assert r2["path"] == "0. Inbox-Agents/Idée réseau VLAN-2.md"
            err, r3 = await call(c, "create_note", title="../../etc/passwd", content="x")
            assert not err and r3["path"].startswith("0. Inbox-Agents/") and ".." not in r3["path"]
            err, r4 = await call(c, "create_note", title=".cachée", content="x")
            assert not err and r4["path"] == "0. Inbox-Agents/cachée.md"
        fm = fmod.parse((env.vault / r["path"]).read_text()).frontmatter
        # E70 : champs de l'utilisateur, puis dates Obsidian, puis le bloc kura_* (kura_author : ai).
        assert list(fm) == [
            "title",
            "type",
            "projects",
            "status",
            "tags",
            "priority",
            "created",
            "updated",
            "kura_id",
            "kura_agent_edit",
            "kura_author",
            "kura_last_editor",
        ]
        assert fm["kura_agent_edit"] is True and fm["kura_last_editor"] == "ava@llm" and fm["kura_author"] == "ai"
        assert "kura_category" not in fm
        assert files_in(env, r["commit"]) == [r["path"]]
        # visible immédiatement (réindexation synchrone)
        assert app.state.services.db.scalar("SELECT COUNT(*) FROM notes WHERE path=?", (r["path"],)) == 1


async def test_create_respects_projects_allow_and_inbox_scope(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, projects_allow=["genki"], can_create=True)
        _, tok2 = make_token(app, "scoped@x", path_allow=["1. Projects/**"], can_create=True)
        async with mcp_client(app, tok) as c:
            err, r = await call(c, "create_note", title="t", content="c")
            assert err and r["error"] == "invalid_argument"
            err, r = await call(c, "create_note", title="t", content="c", projects=["genki"])
            assert not err
        async with mcp_client(app, tok2) as c:
            err, r = await call(c, "create_note", title="t", content="c")
            assert err and r["error"] == "forbidden"


async def test_no_tmp_left_after_writes(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, **RW, can_create=True)
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["memento"])
            await call(c, "append_to_note", path=env.files["memento"], content="x", expected_etag=d["etag"])
            await call(c, "create_note", title="T", content="c")
    assert not list(env.vault.rglob("*.kura.tmp"))


async def test_git_commit_only_the_file_author_trailers(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app, "claude-code@anthropic", **RW)
        # changement « humain » non commité dans un autre fichier
        human = env.vault / env.files["journal"]
        human.write_text(human.read_text() + "\nhumain\n")
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["genki"])
            err, r = await call(
                c, "edit_note", path=env.files["genki"], old_text="kumquat", new_text="kiwi", expected_etag=d["etag"]
            )
            sha = r["commit"]
            d = await read(c, env.files["genki"])
            err, r2 = await call(c, "append_to_note", path=env.files["genki"], content="x", expected_etag=d["etag"])
        assert files_in(env, sha) == [env.files["genki"]]
        assert r2["commit"] != sha
        status = git(env.git_dir, env.vault, "status", "--porcelain")
        assert env.files["journal"] in status
        sha_, an, ae, body = log_entries(env, "-1", sha).strip("\x1e\n").split("\x1f")
        assert an == "claude-code@anthropic" and ae == "claude-code-anthropic@kura.local"
        assert body.startswith(f"kura(edit_note): {env.files['genki']}")
        assert f"KB-Token-Id: {tid}" in body and "KB-Tool: edit_note" in body and "KB-Request-Id: " in body
        committer = git(env.git_dir, env.vault, "log", "-1", "--format=%cn <%ce>", sha).strip()
        assert committer == "kura <kura@localhost>"
        # un commit par écriture
        count = git(env.git_dir, env.vault, "rev-list", "--count", "HEAD").strip()
        assert count == "3"
        audit = app.state.services.db.scalar("SELECT commit_sha FROM audit_log WHERE tool_or_action='edit_note'")
        assert audit == sha


async def test_git_failure_keeps_write_warns_alerts_and_retries(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app, "ava@x", **RW)
        lock = env.git_dir / "index.lock"
        lock.write_text("")
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["memento"])
            err, r = await call(
                c, "append_to_note", path=env.files["memento"], content="malgré git", expected_etag=d["etag"]
            )
        assert not err and r["commit"] is None and "git" in r["warning"]
        assert "malgré git" in (env.vault / env.files["memento"]).read_text()
        assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='git_failure'") == 1
        assert svc.db.scalar("SELECT COUNT(*) FROM git_pending") == 1
        lock.unlink()
        # balayage : le commit en attente est rejoué avec l'auteur agent AVANT le commit humain
        human = env.vault / env.files["journal"]
        human.write_text(human.read_text() + "\nhumain\n")
        svc.git.sweep()
        assert svc.db.scalar("SELECT COUNT(*) FROM git_pending") == 0
        log = log_entries(env, "-2")
        entries = [e.strip("\n").split("\x1f") for e in log.split("\x1e") if e.strip()]
        assert entries[0][1] == "mehdi" and entries[0][3].startswith("auto: changements humains")
        assert entries[1][1] == "ava@x" and entries[1][3].startswith("kura(append_to_note)")
        assert files_in(env, entries[1][0]) == [env.files["memento"]]


async def test_sweep_human_changes_only(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app, **RW)
        assert svc.git.sweep() is None  # rien à commiter
        async with mcp_client(app, tok) as c:
            d = await read(c, env.files["memento"])
            await call(c, "append_to_note", path=env.files["memento"], content="agent", expected_etag=d["etag"])
        head = git(env.git_dir, env.vault, "rev-parse", "HEAD").strip()
        assert svc.git.sweep() is None  # le changement d'agent est déjà commité
        assert git(env.git_dir, env.vault, "rev-parse", "HEAD").strip() == head
        (env.vault / "Nouvelle humaine.md").write_text("x")
        sha = svc.git.sweep()
        assert sha and git(env.git_dir, env.vault, "log", "-1", "--format=%an", sha).strip() == "mehdi"
        assert files_in(env, sha) == ["Nouvelle humaine.md"]


async def test_flag_conflict(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app, "ava@x", **RW)
        async with mcp_client(app, tok) as c:
            err, r = await call(
                c,
                "flag_conflict",
                path=env.files["genki"],
                description="La base est PostgreSQL\nselon l'autre note.",
                evidence=env.files["n01"],
            )
            assert not err and r["written_to_note"] is True and r["commit"]
            err, r2 = await call(c, "flag_conflict", path=env.files["frozen"], description="Contradiction.")
            assert not err and r2["written_to_note"] is False and r2["commit"] is None
            err, r3 = await call(c, "flag_conflict", path=env.files["health"], description="x")
            assert err and r3["error"] == "not_found"
            err, r4 = await call(c, "flag_conflict", path=env.files["memento"], description="Sans section.")
            assert not err
        body = fmod.parse((env.vault / env.files["genki"]).read_text()).body
        assert re.search(
            r"## À vérifier\n\nRien pour l'instant\.\n\n> \[!warning\] Conflit signalé par ava@x le "
            r"\d{2}-\d{2}-\d{4} \d{2}:\d{2} : La base est PostgreSQL selon l'autre note\.",
            body,
        )
        assert "Conflit" not in (env.vault / env.files["frozen"]).read_text()
        assert "## À vérifier\n\n> [!warning]" in (env.vault / env.files["memento"]).read_text()
        rows = svc.db.fetchall("SELECT path, written_to_note, status, evidence FROM conflicts ORDER BY id")
        assert [(r[0], r[1], r[2]) for r in rows] == [
            (env.files["genki"], 1, "open"),
            (env.files["frozen"], 0, "open"),
            (env.files["memento"], 1, "open"),
        ]
        assert rows[0][3] == env.files["n01"]


async def test_readonly_token_cannot_write_via_flag_conflict(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        before = (env.vault / env.files["genki"]).read_text()
        async with mcp_client(app, tok) as c:
            err, r = await call(c, "flag_conflict", path=env.files["genki"], description="x")
            assert not err and r["written_to_note"] is False
        assert (env.vault / env.files["genki"]).read_text() == before


@pytest.mark.parametrize("name", ["a*.md", "[x].md", "d/:(top)x.md"])
async def test_git_literal_pathspecs(env, name):
    # « : » en tête de chemin désigne une source (docs:…) : la magie git est testée plus bas.
    (env.vault / name).parent.mkdir(exist_ok=True)
    (env.vault / name).write_text("---\nkura_category: technical\n---\ncorps\n")
    (env.vault / "autre.md").write_text("---\nkura_category: technical\n---\nautre\n")
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, **RW)
        async with mcp_client(app, tok) as c:
            d = await read(c, name)
            err, r = await call(c, "append_to_note", path=name, content="x", expected_etag=d["etag"])
            assert not err and r["commit"]
        assert files_in(env, r["commit"]) == [name]
