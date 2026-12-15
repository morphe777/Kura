"""Cas limites : lignes de jetons corrompues, fichiers non UTF-8 / trop gros, arguments invalides,
échecs git (file d'attente + rejeu), front matter atypique. Complète la couverture des modules
critiques (policy, paths, auth, vault/écriture)."""

from __future__ import annotations

import datetime as dt
import subprocess

import pytest

from kura import auth
from kura import frontmatter as fmod
from kura import vault as vault_mod
from kura.auth import Limits, evaluate, hash_token, ip_in_cidrs, query_has_token
from kura.gitwriter import GitError, GitWriter, parse_ident, token_ident
from kura.operations import Operations, OpError, safe_filename
from kura.services import build_services
from kura.tokens import TokenSpec
from tests.conftest import make_settings
from tests.vaultgen import git

NOW = dt.datetime(2026, 12, 2, 12, 0, tzinfo=dt.UTC)
LIM = Limits(60, 2000, 5_000_000, 150, 15)


def row(**kw):
    base = {
        "id": "t1",
        "name": "n",
        "agent": "a",
        "llm": "",
        "token_hash": "h" * 64,
        "status": "active",
        "expires_at": None,
        "sensitivities": '["technical"]',
        "path_allow": "[]",
        "path_deny": "[]",
        "projects_allow": None,
        "can_read": 1,
        "can_write": 0,
        "can_create": 0,
        "allowed_cidrs": "[]",
        "rate_per_min": None,
        "rate_per_day": None,
        "bytes_per_hour": None,
        "breaker_notes": None,
        "breaker_window_min": None,
    }
    return base | kw


def ev(r, ip="10.0.0.1", trust=False):
    return evaluate(r, "h" * 64, now=NOW, ip=ip, trust_source_ip=trust, default_limits=LIM, excludes=())


# -- auth -------------------------------------------------------------------------------
def test_auth_corrupt_rows_fail_closed():
    assert ev(None).reason == "unknown_token"
    assert ev(row(token_hash="x" * 64)).reason == "hash_mismatch"
    assert ev(row(status="weird")).reason == "invalid_status"
    assert ev(row(status=None)).reason == "invalid_status"
    assert ev(row(expires_at="pas une date")).reason == "invalid_expiry"
    assert ev(row(expires_at="2026-12-02T11:59:59")).reason == "expired"  # naïf = UTC
    assert ev(row(expires_at="2026-12-03T00:00:00Z")).principal is not None
    # listes corrompues → vides ; sans rôle (droits passés à part, E61) → rien de visible
    p = ev(row(path_allow='"x"', allowed_cidrs="nope")).principal
    assert p is not None and not p.scope.grants and p.scope.path_allow == ()
    # quotas invalides → défauts
    p = ev(row(rate_per_min=True, rate_per_day=-5, bytes_per_hour="9")).principal
    assert p.limits == LIM
    assert ev(row(rate_per_min=7)).principal.limits.rate_per_min == 7
    # CIDR du jeton appliqués seulement si l'IP est fiable
    r = row(allowed_cidrs='["198.51.100.0/24"]')
    assert ev(r, ip="10.0.0.1", trust=False).principal is not None
    assert ev(r, ip="10.0.0.1", trust=True).reason == "ip_not_allowed"
    assert ev(r, ip="198.51.100.9", trust=True).principal is not None
    assert ev(r, ip=None, trust=True).reason == "ip_not_allowed"


def test_auth_helpers():
    assert not ip_in_cidrs("pas-une-ip", ["0.0.0.0/0"])
    assert not ip_in_cidrs("10.0.0.1", ["n'importe quoi"])
    assert ip_in_cidrs("10.0.0.1", ["garbage", "10.0.0.0/8"])
    assert ip_in_cidrs("::1", ["::1/128"])
    assert query_has_token("a=1&access_token=abc")
    assert query_has_token("x=KURA_abc")
    assert not query_has_token("")
    assert not query_has_token("page=2")
    assert auth.parse_authorization("Bearer  ") is None
    assert auth.parse_authorization("Basic abc") is None
    assert auth.parse_authorization(None) is None
    tok, h, prefix = auth.generate_token()
    assert auth.parse_authorization(f"Bearer {tok}") == tok
    assert hash_token(tok) == h and len(h) == 64 and tok.startswith("kura_" + prefix)


# -- vault --------------------------------------------------------------------------------
def test_vault_non_utf8_and_too_large(env, monkeypatch):
    svc = build_services(make_settings(env))
    (env.vault / "binaire.md").write_bytes(b"---\nsensitivity: technical\n---\n\xff\xfe")
    nf = svc.vault.read("binaire.md")
    assert nf.text is None and nf.parsed.frontmatter is None and "UTF-8" in nf.parsed.error
    assert not nf.facts().frontmatter_ok
    monkeypatch.setattr(vault_mod, "MAX_FILE_BYTES", 10)
    with pytest.raises(vault_mod.FileTooLarge):
        svc.vault.read(env.files["genki"])
    monkeypatch.undo()
    from kura.paths import PathError

    with pytest.raises(PathError):
        svc.vault.read("1. Projects")  # dossier


def test_vault_guide_missing_and_atomic_new_file(env, monkeypatch):
    svc = build_services(make_settings(env, vault={"guide_file": "absent.md"}))
    assert svc.vault.read_guide() is None
    svc2 = build_services(make_settings(env, vault={"guide_file": "../x.md"}))
    assert svc2.vault.read_guide() is None
    target = env.vault / "nouvelle.md"
    svc.vault.atomic_write(target, b"abc")
    assert target.read_bytes() == b"abc" and oct(target.stat().st_mode & 0o777) == "0o644"

    # échec pendant create_exclusive → réservation retirée, aucun temporaire laissé
    def boom(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(svc.vault.primary, "atomic_write", boom)
    with pytest.raises(OSError):
        svc.vault.create_exclusive(env.vault, "reserve.md", b"x")
    assert not (env.vault / "reserve.md").exists()
    assert not list(env.vault.rglob("*.kura.tmp"))


def test_atomic_write_failure_keeps_original(env):
    svc = build_services(make_settings(env))
    target = env.vault / env.files["genki"]
    before = target.read_bytes()

    def fail():
        raise RuntimeError("interruption")

    with pytest.raises(RuntimeError):
        svc.vault.atomic_write(target, b"nouveau", before_replace=fail)
    assert target.read_bytes() == before
    assert not list(target.parent.glob("*.kura.tmp"))


# -- front matter ---------------------------------------------------------------------------
def test_frontmatter_edge_cases():
    p = fmod.parse("﻿---\nkura_category: technical\n---\ncorps")
    assert p.frontmatter["kura_category"] == "technical"
    assert fmod.parse("---\n1: a\n---\n").frontmatter is None  # clés non textuelles
    assert fmod.parse("---\n- a\n- b\n---\n").frontmatter is None
    assert fmod.jsonable(b"\x00") == "<binary>"
    crlf = "---\r\nsensitivity: technical\r\ntitle: T\r\n---\r\nCorps\r\n"
    out = fmod.update_text(crlf, {"status": "draft"})
    assert "\r\nstatus: draft\r\n" in out and fmod.parse(out).frontmatter["status"] == "draft"
    # E70 : sans front matter, le bloc est créé ; le corps se remplace tel quel.
    assert fmod.update_text("pas de front matter", {"status": "x"}).startswith("---\nstatus: x\n---\n")
    assert fmod.replace_body("pas de front matter", "x") == "x"
    with pytest.raises(ValueError):
        fmod.replace_body("---\ntitle: [x\n---\n", "x")
    assert fmod.replace_body("---\na: b\n---\nold", "new").endswith("new")
    new = fmod.render_new({"title": "T"}, "corps sans saut final")
    assert new.endswith("corps sans saut final\n") and new.startswith("---\n")


# -- opérations : validation des arguments -------------------------------------------------
def principal(svc, **spec):
    from .helpers import legacy_grants

    name = spec.pop("name", "edge@test")
    sens = spec.pop("sensitivities", ["technical", "personal"])
    rid = svc.roles.create(f"r-{name}", "", set(), legacy_grants(sens, True, True, True))
    tid, plain = svc.tokens.create(TokenSpec(name=name, agent="edge", roles=[rid], **spec))
    out = evaluate(
        svc.tokens.get(tid),
        hash_token(plain),
        now=dt.datetime.now(dt.UTC),
        ip=None,
        trust_source_ip=False,
        default_limits=svc.runtime.default_limits(),
        excludes=svc.runtime.excludes(),
        **svc.access(tid),
    )
    return out.principal


def code(fn, *a, **k):
    with pytest.raises(OpError) as e:
        fn(*a, **k)
    return e.value.code, e.value.message


def test_operations_argument_validation(env, monkeypatch):
    svc = build_services(make_settings(env))
    svc.indexer.scan()
    ops = Operations(svc)
    p = principal(svc)
    genki = env.files["genki"]
    etag = ops.read_note(p, path=genki).data["etag"]
    assert code(ops.search_notes, p, query="")[0] == "invalid_argument"
    assert code(ops.search_notes, p, query=12)[0] == "invalid_argument"
    assert code(ops.search_notes, p, query="a\x00b")[0] == "invalid_argument"
    assert code(ops.search_notes, p, query="x", limit="10")[0] == "invalid_argument"
    assert code(ops.search_notes, p, query="x", limit=True)[0] == "invalid_argument"
    assert code(ops.search_notes, p, query="***")[0] == "invalid_argument"  # aucun terme exploitable
    assert ops.search_notes(p, query="genki", limit=None).data["count"] >= 1
    assert code(ops.list_notes, p, folder="", recursive="oui")[0] == "invalid_argument"
    assert code(ops.read_note, p)[0] == "invalid_argument"
    assert code(ops.read_note, p, path=genki, id="x")[0] == "invalid_argument"
    assert code(ops.replace_section, p, genki, "a\nb", "x", etag, "r")[0] == "invalid_argument"
    assert code(ops.replace_section, p, genki, "   ", "x", etag, "r")[0] == "invalid_argument"
    assert code(ops.append_to_note, p, genki, "x", etag, "## ", "r")[0] == "invalid_argument"
    assert code(ops.update_frontmatter, p, genki, ["status"], etag, "r")[0] == "invalid_argument"
    assert code(ops.update_frontmatter, p, genki, {"id": "autre"}, etag, "r")[0] == "forbidden"
    assert code(ops.edit_note, p, genki, "x", "y", "pas-un-etag", "r")[0] == "conflict"
    d = ops.read_note(p, path=env.files["dups"]).data
    c, msg = code(ops.replace_section, p, env.files["dups"], "Notes", "x", d["etag"], "r")
    assert c == "invalid_argument" and "ambigu" in msg
    # taille maximale d'une note après écriture
    import kura.operations as opmod

    monkeypatch.setattr(opmod, "MAX_NOTE_BYTES", 2000)
    c, msg = code(ops.append_to_note, p, genki, "x" * 3000, etag, None, "r2")
    assert c == "invalid_argument" and "taille maximale" in msg


def test_create_note_validation_and_domain(env):
    svc = build_services(make_settings(env))
    svc.indexer.scan()
    ops = Operations(svc)
    p = principal(svc)

    def create(**kw):
        base = {
            "title": "Titre",
            "content": "corps",
            "type": "note",
            "projects": None,
            "domain": None,
            "tags": None,
            "request_id": "r",
        }
        return ops.create_note(p, **(base | kw))

    assert code(create, title="")[0] == "invalid_argument"
    assert code(create, title="a\nb")[0] == "invalid_argument"
    assert code(create, type="roman")[0] == "invalid_argument"
    assert code(create, domain="a\nb")[0] == "invalid_argument"  # E92 : domaine libre, sur une ligne
    # E70 : un agent ne choisit pas la catégorie ; clés libres acceptées, kura_* et champs nommés refusés.
    assert code(create, frontmatter={"kura_category": "health"})[0] == "forbidden"
    assert code(create, frontmatter={"created": "x"})[0] == "forbidden"
    assert code(create, frontmatter={"type": "note"})[0] == "invalid_argument"
    assert code(create, frontmatter=["x"])[0] == "invalid_argument"
    r = create(title="Avec domaine", domain="cuisine", tags=["a"], projects=None)
    path = r.data["path"]
    assert path.startswith("0. Inbox-Agents/")
    nf = svc.vault.read(path)
    assert nf.parsed.frontmatter["domain"] == "cuisine" and nf.parsed.frontmatter["kura_agent_edit"] is True
    # noms de fichiers sûrs
    assert safe_filename("../../etc/passwd") == "etc passwd"
    assert safe_filename("   ") == "note"
    assert safe_filename("a" * 300) == "a" * 100
    # collision de titres : suffixes, puis refus
    for _ in range(3):
        create(title="Doublon")
    assert len(list((env.vault / "0. Inbox-Agents").glob("Doublon*.md"))) == 3


# -- git ------------------------------------------------------------------------------------
def test_git_identity_helpers():
    assert parse_ident("kura <kura@localhost>") == ("kura", "kura@localhost")
    with pytest.raises(ValueError):
        parse_ident("sans email")
    assert token_ident("Ava@Claude Sonnet") == ("Ava@Claude Sonnet", "ava-claude-sonnet@kura.local")
    assert token_ident("a<b>\nc")[0] == "abc"


def test_git_disabled_and_errors(env):
    s = make_settings(env, git={"enabled": False})
    svc = build_services(s)
    assert (
        svc.git.commit_path(env.vault / env.files["genki"], token_name="x", token_id="t", tool="t", request_id="r")
        is None
    )
    assert svc.git.sweep() is None and svc.git.retry_pending() == 0 and svc.git.last_commit() is None
    assert svc.git.check() == (True, "git désactivé")
    svc = build_services(make_settings(env))
    with pytest.raises(GitError):
        svc.git.commit_path(env.root / "outside" / "x.md", token_name="x", token_id="t", tool="t", request_id="r")
    with pytest.raises(GitError):
        svc.git.show("pas-un-sha")
    # rien à commiter
    assert (
        svc.git.commit_path(env.vault / env.files["genki"], token_name="x", token_id="t", tool="t", request_id="r")
        is None
    )
    assert svc.git.sweep() is None
    # remote configuré → avertissement
    git(env.git_dir, env.vault, "remote", "add", "origin", "https://exemple.invalid/x.git")
    ok, detail = svc.git.check()
    assert ok and "remote" in detail
    # dépôt cassé
    bad = GitWriter(
        s.git.model_copy(update={"enabled": True, "git_dir": env.root / "absent.git"}),
        env.vault,
        env.data / "g.lock",
        None,
        None,
    )
    assert bad.check()[0] is False
    assert bad.last_commit() is None


def test_git_failure_queued_then_replayed(env, monkeypatch):
    svc = build_services(make_settings(env))
    target = env.vault / env.files["genki"]
    target.write_text(target.read_text() + "\nmodif\n")
    real_run = svc.git._run

    def failing(*args, **kw):
        if args and args[0] == "commit":
            raise GitError("git commit a échoué (simulé)")
        return real_run(*args, **kw)

    monkeypatch.setattr(svc.git, "_run", failing)
    sha, warning = svc.git.commit_agent_write(
        target, token_name="a@b", token_id="t1", tool="edit_note", request_id="req1"
    )
    assert sha is None and "échec" in warning
    assert svc.db.scalar("SELECT COUNT(*) FROM git_pending") == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='git_failure'") == 1
    before = svc.db.scalar("SELECT attempts FROM git_pending")
    assert svc.git.retry_pending() == 0
    assert svc.db.scalar("SELECT attempts FROM git_pending") == before + 1
    monkeypatch.setattr(svc.git, "_run", real_run)
    assert svc.git.retry_pending() == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM git_pending") == 0
    log = git(env.git_dir, env.vault, "log", "-1", "--format=%an|%B")
    assert log.startswith("a@b|") and "KB-Request-Id: req1" in log
    # fichier disparu entre-temps : l'entrée est purgée sans commit
    svc.db.execute(
        "INSERT INTO git_pending (ts, path, token_id, token_name, tool, request_id, last_error) "
        "VALUES ('x','disparu.md','t','n','edit_note','r','e')"
    )
    assert svc.git.retry_pending() == 1


def test_git_timeout_is_error(env, monkeypatch):
    svc = build_services(make_settings(env))

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(GitError):
        svc.git._run("status")


def test_heading_prefix_normalization(env):
    from kura.operations import _heading_text

    assert _heading_text("## Notes") == "Notes"
    assert _heading_text("##Notes") == "Notes"
    assert _heading_text("Notes") == "Notes"
    assert _heading_text("## ") == "" and _heading_text("##") == ""
    assert _heading_text("### Sous") == "### Sous"
    svc = build_services(make_settings(env))
    svc.indexer.scan()
    ops = Operations(svc)
    p = principal(svc)
    etag = ops.read_note(p, path=env.files["genki"]).data["etag"]
    for h in ("##", "## ", "  ##  "):
        assert code(ops.append_to_note, p, env.files["genki"], "x", etag, h, "r")[0] == "invalid_argument"
        assert code(ops.replace_section, p, env.files["genki"], h, "x", etag, "r")[0] == "invalid_argument"
    assert "## ##" not in (env.vault / env.files["genki"]).read_text()
