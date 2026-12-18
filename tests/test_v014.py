"""Lot 0.14 (E99): alert when a change made outside Kura removes lines an agent just wrote, and
index entries whose name exists on disk only under another Unicode form (NFC / NFD) are dropped by the
sweep. One test per rule, the rule ID in the name.

Limit: the Mac disk (APFS) treats NFC and NFD names as the same file; Linux test disks do not. The
"git sees a duplicate as clean" case cannot be reproduced here: the tests check the index cleanup itself."""

from __future__ import annotations

import os
import unicodedata

from kura.gitwriter import _body_lines
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.test_write import RW, read
from tests.vaultgen import git

NFC = unicodedata.normalize("NFC", "Café.md")
NFD = unicodedata.normalize("NFD", "Café.md")


def revert_alerts(svc) -> list[str]:
    return [a["detail"] for a in svc.alerts.open_alerts() if a["kind"] == "git_revert"]


def index(env) -> list[str]:
    return [e for e in git(env.git_dir, env.vault, "ls-files", "-z").split("\x00") if e]


async def agent_append(app, path: str, text: str) -> str:
    _, tok = make_token(app, "ava@x", **RW)
    async with mcp_client(app, tok) as c:
        d = await read(c, path)
        before = d["etag"]
        err, r = await call(c, "append_to_note", path=path, content=text, expected_etag=before)
    assert not err and r["commit"], r
    return r["commit"]


async def test_e99_sweep_alerts_when_agent_lines_disappear(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        path = env.files["memento"]
        disk = env.vault / path
        old = disk.read_text()
        sha = await agent_append(app, path, "Ligne écrite par l'agent.")
        disk.write_text(old)  # a plugin rewrites the note from a copy taken before the agent write
        assert svc.git.sweep()  # the human change is still committed
        [detail] = revert_alerts(svc)
        assert path in detail and "ava@x" in detail and sha[:7] in detail and "1 ligne" in detail
        assert svc.git.sweep() is None and len(revert_alerts(svc)) == 1


async def test_e99_no_alert_when_agent_lines_kept_or_front_matter_moves(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        path = env.files["memento"]
        disk = env.vault / path
        await agent_append(app, path, "Ligne écrite par l'agent.")
        text = disk.read_text()
        assert text.startswith("---\n")
        # front matter changed (a date plugin) + a human line added: nothing lost from the body
        disk.write_text(text.replace("---\n", "---\nupdated: 01-01-2027 00:05\n", 1) + "\nAjout humain.\n")
        assert svc.git.sweep()
        assert revert_alerts(svc) == []


async def test_e99_no_alert_when_last_commit_is_human(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        path = env.files["memento"]
        disk = env.vault / path
        await agent_append(app, path, "Ligne écrite par l'agent.")
        disk.write_text(disk.read_text() + "\nAjout humain.\n")
        assert svc.git.sweep()
        disk.write_text(disk.read_text().replace("Ligne écrite par l'agent.\n", ""))
        assert svc.git.sweep()
        assert revert_alerts(svc) == []  # the human already took over the note: their own edit


async def test_e99_commit_human_alerts_too(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        path = env.files["memento"]
        disk = env.vault / path
        old = disk.read_text()
        await agent_append(app, path, "Ligne écrite par l'agent.")
        disk.write_text(old)
        assert svc.git.commit_human((disk,))  # E97 commit made before Kura dates the note
        assert len(revert_alerts(svc)) == 1


async def test_e99_sweep_drops_index_entry_known_on_disk_only_under_other_form(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        (env.vault / NFC).write_text("Note.\n")
        assert svc.git.sweep()
        assert NFC in index(env)
        os.rename(env.vault / NFC, env.vault / NFD)  # iCloud / Finder gives the name back in NFD
        git(env.git_dir, env.vault, "add", "--", NFD)  # state of the 17-12 sweep: both forms tracked
        assert {NFC, NFD} <= set(index(env))
        assert svc.git._drop_aliases() == [NFC]
        assert svc.git.sweep()
        assert NFD in index(env) and NFC not in index(env)
        assert svc.git._drop_aliases() == []


async def test_e99_two_real_files_and_ascii_names_untouched(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        (env.vault / NFC).write_text("Une.\n")
        (env.vault / NFD).write_text("Deux.\n")  # possible on Linux: two distinct files
        assert svc.git.sweep()
        before = index(env)
        assert {NFC, NFD} <= set(before)
        assert svc.git._drop_aliases() == []
        assert index(env) == before


def test_e99_body_lines_skip_front_matter_and_blank_lines():
    text = "---\ntitle: X\nupdated: 01-01-2027 00:05\n---\n\n# X\n\n  Ligne.  \n"
    assert _body_lines(text) == ["# X", "Ligne."]
    assert _body_lines("Sans front matter.\n---\nfin\n") == ["Sans front matter.", "---", "fin"]


async def test_e99_non_utf8_note_does_not_block_the_sweep(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        path = env.files["memento"]
        disk = env.vault / path
        await agent_append(app, path, "Ligne écrite par l'agent.")
        disk.write_bytes(b"\xff\xfe pas de l'UTF-8\n")
        assert svc.git.sweep()
        assert revert_alerts(svc) == []
