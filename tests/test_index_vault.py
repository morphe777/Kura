"""Étape 3 : front matter, vault (atomicité, etag), indexeur (chunks, FTS5, rescan)."""

from __future__ import annotations

import os
import time
import unicodedata

import pytest

from kura import frontmatter as fmod
from kura import markdown as md
from kura.alerts import Alerts
from kura.config import BUILTIN_EXCLUDES
from kura.db import Database
from kura.indexer import Indexer
from kura.paths import InvalidPath, PathNotFound
from kura.vault import Vault, etag_of
from tests.vaultgen import GENKI

# --- front matter ---------------------------------------------------------------------


def test_parse_variants():
    assert fmod.parse(GENKI).ok
    # E70 : pas de front matter = front matter vide (note « non classée »), pas une erreur.
    nofm = fmod.parse("pas de fm")
    assert nofm.ok and nofm.frontmatter == {} and not nofm.has_frontmatter and nofm.body == "pas de fm"
    assert fmod.parse("---\ntitle: x\n").error == "front matter non fermé"
    assert "YAML invalide" in fmod.parse("---\ntitle: [x\n---\n").error
    assert fmod.parse("---\n- a\n---\n").error == "front matter n'est pas un dictionnaire"
    assert fmod.parse("---\n---\nbody").frontmatter == {}
    assert fmod.parse("﻿---\na: 1\n---\nb").frontmatter == {"a": 1}
    assert fmod.parse("---\r\na: 1\r\n---\r\nb").frontmatter == {"a": 1}
    # yaml.safe_load : pas d'objet Python arbitraire
    assert not fmod.parse("---\na: !!python/object/apply:os.system ['true']\n---\n").ok


def test_update_preserves_order_unknown_keys_and_comments():
    out = fmod.update_text(GENKI, {"title": "Nouveau", "status": "archived", "tags": ["x", "y"]})
    block, inner, body = fmod.split(out)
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
    assert "# commentaire conservé" in inner
    assert "projects: [genki]" in inner
    assert body == fmod.split(GENKI)[2]
    data = fmod.parse(out).frontmatter
    assert data["title"] == "Nouveau" and data["tags"] == ["x", "y"] and data["custom_key"] == "valeur inconnue"


def test_update_new_key_appended_and_dates():
    import datetime as dt

    out = fmod.update_text(GENKI, {"updated": dt.date(2026, 12, 3), "updated_by": "ava@x"})
    data = fmod.parse(out).frontmatter
    assert data["updated"] == dt.date(2026, 12, 3)
    assert "updated: 2026-12-03" in out
    # E70 : sans front matter, le bloc est créé ; un front matter invalide reste refusé.
    assert fmod.update_text("pas de fm", {"a": 1}) == "---\na: 1\n---\npas de fm"
    with pytest.raises(ValueError):
        fmod.update_text("---\ntitle: [x\n---\n", {"a": 1})
    # Retrait de clés (reprise des anciennes clés, E70).
    out = fmod.update_text(GENKI, {"kura_category": "technical"}, remove=("custom_key",))
    assert "custom_key" not in fmod.parse(out).frontmatter


def test_render_new():
    out = fmod.render_new({"id": "X", "title": "T: deux points", "projects": ["a"]}, "corps")
    p = fmod.parse(out)
    assert p.frontmatter == {"id": "X", "title": "T: deux points", "projects": ["a"]}
    assert p.body == "\ncorps\n"


# --- markdown / chunks ------------------------------------------------------------------


def test_chunks_split_by_h2_d2_kept_with_prose():
    body = fmod.parse(GENKI).body
    chunks = md.make_chunks("g.md", body)
    hp = [c.heading_path for c in chunks]
    assert hp == ["", "Résumé", "Architecture", "À vérifier"]
    arch = chunks[2].text
    assert "```d2" in arch and "## ceci n'est pas un titre" in arch and "Après le diagramme" in arch
    assert "Le schéma ci-dessous" in arch


def test_chunk_id_stable_and_unique():
    body = fmod.parse(GENKI).body
    a = md.make_chunks("g.md", body)
    b = md.make_chunks("g.md", body.replace("Rien pour l'instant.", "Changé."))
    assert a[1].chunk_id == b[1].chunk_id and a[1].text_hash == b[1].text_hash
    assert a[3].chunk_id == b[3].chunk_id and a[3].text_hash != b[3].text_hash
    assert a[1].chunk_id == md.chunk_id("g.md", "Résumé")
    dup = md.make_chunks("d.md", "## Notes\n\nA\n\n## Notes\n\nB\n")
    assert [c.heading_path for c in dup] == ["Notes", "Notes [2]"]
    assert len({c.chunk_id for c in dup}) == 2


def test_long_section_split_by_h3():
    body = "## Gros\n\nIntro.\n\n" + "\n\n".join(f"### P{i}\n\n" + "mot " * 2000 for i in range(3))
    chunks = md.make_chunks("l.md", body)
    assert [c.heading_path for c in chunks] == ["Gros", "Gros > P0", "Gros > P1", "Gros > P2"]
    assert md.make_chunks("s.md", "## Court\n\n### Sous\n\ntexte")[0].heading_path == "Court"


def test_sections_ops():
    text = "intro\n\n## A\n\na1\n\n### A1\n\nsub\n\n## B\n\nb\n"
    sec = md.find_sections(text, "A")[0]
    assert md.section_text(text, sec).startswith("## A") and "### A1" in md.section_text(text, sec)
    out = md.replace_section_content(text, sec, "nouveau")
    assert "a1" not in out and "sub" not in out and "## B\n\nb\n" in out and "## A\n\nnouveau\n" in out
    out2 = md.append_to_section(text, md.find_sections(text, "B")[0], "ajout")
    assert out2.endswith("## B\n\nb\n\najout\n")
    assert md.append_section("x\n", "À vérifier", "c").endswith("## À vérifier\n\nc\n")
    assert md.h2_titles(text) == ["A", "B"]


# --- vault ------------------------------------------------------------------------------


def _vault(env):
    return Vault(env.vault, excludes=lambda: BUILTIN_EXCLUDES, inbox_dir=lambda: "0. Inbox-Agents")


def test_read_and_etag(env):
    v = _vault(env)
    nf = v.read(env.files["genki"])
    assert nf.raw_hash == etag_of((env.vault / env.files["genki"]).read_bytes())
    assert nf.facts().category == "technical"
    with pytest.raises(PathNotFound):
        v.read("lien-externe.md")
    with pytest.raises(InvalidPath):
        v.read(".obsidian/workspace.md")


def test_atomic_write_no_tmp_left(env):
    v = _vault(env)
    rel, disk = v.resolve(env.files["genki"])
    v.atomic_write(disk, b"nouveau")
    assert disk.read_bytes() == b"nouveau"
    assert not [p for p in disk.parent.iterdir() if p.name.endswith(".kura.tmp")]


def test_atomic_write_crash_before_replace_keeps_original(env):
    v = _vault(env)
    rel, disk = v.resolve(env.files["genki"])
    original = disk.read_bytes()

    def crash():
        raise RuntimeError("crash simulé")

    with pytest.raises(RuntimeError):
        v.atomic_write(disk, b"jamais", before_replace=crash)
    assert disk.read_bytes() == original
    assert not [p for p in disk.parent.iterdir() if p.name.endswith(".kura.tmp")]


def test_create_exclusive_and_inbox(env):
    v = _vault(env)
    rel, inbox = v.ensure_inbox()
    assert rel == "0. Inbox-Agents"
    p = v.create_exclusive(inbox, "x.md", b"data")
    assert p.read_bytes() == b"data"
    with pytest.raises(FileExistsError):
        v.create_exclusive(inbox, "x.md", b"other")
    assert p.read_bytes() == b"data"


def test_ensure_inbox_creates_nested(env):
    v = Vault(env.vault, excludes=lambda: BUILTIN_EXCLUDES, inbox_dir=lambda: "9. Nouveau/Agents")
    rel, d = v.ensure_inbox()
    assert d.is_dir() and rel == "9. Nouveau/Agents"
    bad = Vault(env.vault, excludes=lambda: BUILTIN_EXCLUDES, inbox_dir=lambda: "Templates/x")
    with pytest.raises(InvalidPath):
        bad.ensure_inbox()


def test_walk_excludes_everything_expected(env):
    v = _vault(env)
    ph: list[str] = []
    rels = {r for r, _, _ in v.walk(ph)}
    assert env.files["genki"] in rels and env.files["nfd"] in rels
    assert unicodedata.normalize("NFC", "Été à Kyōto.md") in rels
    for bad in (
        "Templates/Note.md",
        ".obsidian/workspace.md",
        ".trash/Vieux.md",
        "Excalidraw/Dessin.md",
        "1. Projects/Genki/.cachée.md",
        "lien-externe.md",
        "lien-interne.md",
        "lien-dossier/secret.md",
    ):
        assert bad not in rels
    assert not any(r.endswith((".png", ".canvas", ".json")) for r in rels)
    assert ph == ["2. Perso/.Placeholder.md.icloud"]


# --- indexer ----------------------------------------------------------------------------


@pytest.fixture
def indexed(env):
    db = Database(env.data / "kura.db")
    db.migrate()
    v = _vault(env)
    ix = Indexer(db, v, Alerts(db))
    stats = ix.scan()
    return db, v, ix, stats


def test_scan_counts_and_unclassified(env, indexed):
    db, v, ix, stats = indexed
    assert stats.scanned == len(env.files)
    assert 35 <= stats.scanned <= 50
    counts = ix.counts()
    assert counts["notes"] == stats.scanned
    unclassified = {
        r[0]
        for r in db.fetchall(
            "SELECT path FROM notes WHERE parse_error IS NOT NULL OR sensitivity IS NULL OR lower(sensitivity) NOT IN "
            "('technical','security-sensitive','personal','finance','health')"
        )
    }
    # E60 : la casse ne compte plus (« Technical » = Technical) ; case_sens est donc classée.
    assert unclassified == {env.files[k] for k in ("nofm", "badyaml", "unclosed", "fmlist", "unknown_sens", "no_sens")}
    assert counts["unclassified"] == len(unclassified)
    err = db.scalar("SELECT parse_error FROM notes WHERE path = ?", (env.files["badyaml"],))
    assert "YAML invalide" in err
    assert db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='icloud_placeholder'") == 1


def test_fts_diacritics_insensitive(indexed):
    db, *_ = indexed
    rows = db.fetchall(
        "SELECT c.path FROM chunks_fts JOIN chunks c ON c.rid = chunks_fts.rowid WHERE chunks_fts MATCH ?",
        ('"cafe"',),
    )
    assert {r[0] for r in rows} >= {"Café.md"}
    rows = db.fetchall(
        "SELECT c.path FROM chunks_fts JOIN chunks c ON c.rid = chunks_fts.rowid WHERE chunks_fts MATCH ?",
        ('"verifier"',),
    )
    assert rows  # titre "À vérifier" via heading_path


def test_incremental_rescan_external_change(env, indexed):
    db, v, ix, _ = indexed
    p = env.vault / env.files["memento"]
    before = db.scalar("SELECT content_hash FROM notes WHERE path=?", (env.files["memento"],))
    time.sleep(0.01)
    p.write_text(p.read_text() + "\nMot ajouté : ornithorynque.\n")
    os.utime(p, ns=(time.time_ns(), time.time_ns()))
    stats = ix.scan()
    assert stats.updated == 1
    assert db.scalar("SELECT content_hash FROM notes WHERE path=?", (env.files["memento"],)) != before
    rows = db.fetchall("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ?", ('"ornithorynque"',))
    assert len(rows) == 1
    # touch sans changement de contenu → pas de réindexation
    os.utime(p, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    assert ix.scan().updated == 0
    # suppression
    p.unlink()
    assert ix.scan().removed == 1
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE path=?", (env.files["memento"],)) == 0


def test_index_path_and_rebuild(env, indexed):
    db, v, ix, stats = indexed
    ix.index_path("n'existe pas.md")
    ix.index_path(env.files["genki"])
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE path=?", (env.files["genki"],)) == 4
    st = ix.rebuild()
    assert st.updated == stats.scanned
    # FTS cohérent après rebuild
    assert db.fetchall("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ?", ('"kumquat"',))
    db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('integrity-check')")


def test_watcher_optional(env, indexed):
    db, v, ix, _ = indexed
    ix.start_watcher(debounce_s=0.2)
    try:
        p = env.vault / env.files["journal"]
        p.write_text(p.read_text() + "\nmot-watch-xylophone\n")
        for _ in range(50):
            if db.fetchall("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ?", ('"xylophone"',)):
                break
            time.sleep(0.1)
        else:
            pytest.fail("watcher n'a pas réindexé")
    finally:
        ix.stop_watcher()
