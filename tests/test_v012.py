"""Lot 0.12 : dates tenues par Kura pour les notes modifiées hors de Kura (E97), list_changes voit ces
modifications. Un test par règle, l'ID dans le nom. Horloge fixée : dates des fichiers posées par os.utime."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import time

from kura import frontmatter as fmod
from kura import policy
from kura.normalize import normalize
from kura.services import build_services
from kura.util import fm_now
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.test_v05 import note

ALL = {(k, r) for k in ("technical", "personal", "_unclassified") for r in policy.RIGHTS}
T0 = dt.datetime(2026, 12, 31, 22, 45, tzinfo=dt.UTC).timestamp()  # date piège : 31/12 tard le soir
LATER = T0 + 3600  # toutes les notes sont « stables » (STABLE_SECONDS)


def touch(path, ts: float) -> None:
    os.utime(path, (ts, ts))


def data(env, rel: str) -> dict:
    return fmod.parse((env.vault / rel).read_text()).frontmatter


def git_log(env, n: int = 3) -> list[str]:
    out = subprocess.run(
        ["git", f"--git-dir={env.git_dir}", "log", "--format=%an|%s", "-n", str(n)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.splitlines()


def services(env):
    svc = build_services(make_settings(env))
    svc.runtime.validate_and_save({"auto_frontmatter": True})
    for p in env.vault.rglob("*.md"):
        touch(p, T0 - 7200)
    svc.indexer.scan()
    while normalize(svc, now=LATER).done:  # notes du vault de test complétées (kura_id, dates manquantes)
        pass
    return svc


def test_e97_human_edit_sets_updated_once_and_keeps_history(env):
    note(env, "Notes/Humaine.md", "Avant.\n")
    svc = services(env)
    rel = "Notes/Humaine.md"
    assert data(env, rel)["updated"] == dt.date(2026, 11, 2)  # première lecture : rien n'a changé
    p = env.vault / rel
    p.write_text(p.read_text().replace("Avant.", "Après, écrit dans Obsidian."))
    touch(p, T0)
    svc.indexer.scan()
    stats = normalize(svc, now=LATER)
    assert stats.done == [rel] and stats.errors == 0
    d = data(env, rel)
    assert d["updated"] == fm_now(dt.datetime.fromtimestamp(T0, dt.UTC))  # date du fichier, heure locale
    assert d["created"] == dt.date(2026, 11, 1)  # inchangé
    assert fmod.parse(p.read_text()).body == "Après, écrit dans Obsidian.\n"
    log = git_log(env, 2)
    assert log[0].startswith("kura|kura(frontmatter): ") and log[1].endswith("|auto: changements humains")
    human = subprocess.run(
        ["git", f"--git-dir={env.git_dir}", "show", f"HEAD~1:{rel}"], capture_output=True, text=True, check=True
    ).stdout
    assert "écrit dans Obsidian" in human and "updated: 2026-11-02" in human  # version d'avant les dates
    # Pas de boucle : la date posée par Kura n'est pas une modification hors de Kura.
    svc.indexer.scan()
    assert normalize(svc, now=LATER + 600).done == []


def test_e97_kura_only_fields_do_not_count_as_edit(env):
    """Un changement de clé kura_* (classement) ou de date seule n'est pas une modification du contenu."""
    note(env, "Notes/Classee.md", "Corps.\n")
    svc = services(env)
    p = env.vault / "Notes/Classee.md"
    p.write_text(p.read_text().replace("kura_category: technical", "kura_category: personal"))
    touch(p, T0)
    svc.indexer.scan()
    assert normalize(svc, now=LATER).done == []
    assert data(env, "Notes/Classee.md")["updated"] == dt.date(2026, 11, 2)


def test_e97_missing_dates_set_and_templates_left_alone(env):
    rel = "Notes/Sans dates.md"
    (env.vault / "Notes").mkdir(parents=True, exist_ok=True)
    (env.vault / rel).write_text("---\ntitle: Sans dates\n---\nCorps.\n")
    tpl = env.vault / "9. System/Templates/Modèle.md"
    tpl.parent.mkdir(parents=True, exist_ok=True)
    tpl.write_text("---\ntitle: Modèle\n---\nGabarit.\n")
    svc = build_services(make_settings(env))
    svc.runtime.validate_and_save({"auto_frontmatter": True})
    touch(env.vault / rel, T0)
    touch(tpl, T0)
    svc.indexer.scan()
    while normalize(svc, now=LATER).done:
        pass
    when = fm_now(dt.datetime.fromtimestamp(T0, dt.UTC))
    d = data(env, rel)
    assert d["created"] == when and d["updated"] == when
    t = fmod.parse(tpl.read_text()).frontmatter
    assert "created" not in t and "updated" not in t  # une date de modèle serait recopiée partout


def test_e97_switch_off_writes_nothing(env):
    note(env, "Notes/Off.md", "Avant.\n")
    svc = services(env)
    svc.runtime.validate_and_save({"auto_frontmatter": False})
    p = env.vault / "Notes/Off.md"
    p.write_text(p.read_text().replace("Avant.", "Après."))
    touch(p, T0)
    svc.indexer.scan()
    assert normalize(svc, now=LATER).done == []
    assert data(env, "Notes/Off.md")["updated"] == dt.date(2026, 11, 2)


async def test_e97_agent_write_is_not_dated_again(env):
    note(env, "Notes/Agent.md", "## Faits\n\n- un\n")
    svc = services(env)
    async with running_app(make_settings(env)) as app:
        app.state.services.indexer.scan()
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path="Notes/Agent.md")
            assert not err
            err, d = await call(
                c, "append_to_note", path="Notes/Agent.md", content="- deux", heading="Faits", expected_etag=d["etag"]
            )
            assert not err, d
    before = (env.vault / "Notes/Agent.md").read_text()
    svc.indexer.scan()
    assert normalize(svc, now=time.time() + 3600).done == []
    assert (env.vault / "Notes/Agent.md").read_text() == before


async def test_e97_list_changes_sees_edit_made_outside_kura(env):
    """Interrupteur coupé (ou source en lecture seule) : updated reste ancien, la modification est vue."""
    note(env, "Notes/Vue.md", "Avant.\n")
    note(env, "Notes/Classee2.md", "Corps.\n")
    for f in env.vault.rglob("*.md"):  # notes connues depuis 10 jours
        touch(f, time.time() - 10 * 86400)
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        svc.indexer.scan()
        p = env.vault / "Notes/Vue.md"
        p.write_text(p.read_text().replace("Avant.", "Après."))
        q = env.vault / "Notes/Classee2.md"
        q.write_text(q.read_text().replace("kura_category: technical", "kura_category: personal"))
        svc.indexer.scan()
        _, tok = make_token(app, grants=ALL)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "list_changes", hours=24)
    assert not err, d
    paths = {n["path"]: n for n in d["notes"]}
    assert "Notes/Vue.md" in paths and paths["Notes/Vue.md"]["change"] == "modified"
    assert "Notes/Classee2.md" not in paths  # un classement n'est pas une modification


def test_e97_read_only_sources_never_fill_the_batch(env, monkeypatch):
    """Les notes d'une source en lecture seule (sans dates) ne sont jamais choisies ; une source annexe
    inscriptible est datée comme le vault, avec son propre dépôt git."""
    from kura import normalize as nmod
    from tests.test_sources import settings_with_sources

    monkeypatch.setattr(nmod, "BATCH", 1)  # lot de 1 : une note en lecture seule bloquerait tout
    settings = settings_with_sources(env)
    for i in range(8):  # plus de notes en lecture seule que la requête n'en prend (4 × BATCH)
        (env.root / "docs" / f"extra{i}.md").write_text(f"# Extra {i}\n")
    svc = build_services(settings)
    svc.runtime.validate_and_save({"auto_frontmatter": True})
    for p in env.root.rglob("*.md"):
        touch(p, T0)
    svc.indexer.scan()
    done: list[str] = []
    while d := normalize(svc, now=LATER).done:
        done += d
    assert not any(p.startswith("docs:") for p in done)
    assert "lab:carnet.md" in done
    assert "created" in fmod.parse((env.root / "lab" / "carnet.md").read_text()).frontmatter
