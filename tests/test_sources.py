"""Sources annexes (docs/ECARTS.md E46) : adressage ``source:chemin``, deny by default par source,
lecture seule + default_sensitivity, écriture avec dépôt git dédié."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kura import paths, policy
from kura.check import check_sources
from kura.services import build_services
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app
from tests.vaultgen import init_git


def _docs(env):
    """Source « docs » en lecture seule : Markdown sans front matter + une note classée à la main."""
    root = env.root / "docs"
    (root / "guides").mkdir(parents=True)
    (root / "guides" / "install.md").write_text("# Installer\n\nÉtapes kubernetes.\n")
    (root / "guides" / "secret.md").write_text("---\nsensitivity: finance\n---\nkubernetes budget\n")
    (root / "broken.md").write_text("---\nsensitivity: [\n---\nkubernetes cassé\n")
    (root / "top.md").write_text("---\ntitle: Haut\n---\nkubernetes racine\n")
    (root / ".cache").mkdir()
    (root / ".cache" / "x.md").write_text("caché kubernetes\n")
    return root


def _lab(env):
    """Source « lab » en écriture, avec son propre dépôt git."""
    root = env.root / "lab"
    root.mkdir()
    (root / "carnet.md").write_text("---\nsensitivity: technical\n---\n# Carnet\n\nlabo kubernetes\n")
    init_git(env.root / "lab.git", root)
    return root


def settings_with_sources(env):
    return make_settings(
        env,
        sources=[
            {
                "name": "docs",
                "path": _docs(env),
                "description": "Docs du Mac",
                "default_sensitivity": "technical",
            },
            {"name": "lab", "path": _lab(env), "writable": True, "git_dir": env.root / "lab.git"},
        ],
    )


# --- couche pure -----------------------------------------------------------------------------


def test_split_join_and_patterns():
    assert paths.split_source("a/b.md") == ("vault", "a/b.md")
    assert paths.split_source("docs:a/b.md") == ("docs", "a/b.md")
    assert paths.split_source("vault:a.md") == ("vault", "a.md")
    assert paths.split_source("docs:") == ("docs", "")
    assert paths.split_source("a/b:c.md") == ("vault", "a/b:c.md")  # « : » hors premier composant
    for bad in (":x.md", "C:x.md", "Docs:x.md", "a b:x.md"):
        with pytest.raises(paths.InvalidPath):
            paths.split_source(bad)
    with pytest.raises(paths.InvalidPath):
        paths.split_source(3)
    assert paths.join_source("vault", "a.md") == "a.md" and paths.join_source("docs", "a.md") == "docs:a.md"
    pats = ["Projets/**", "docs:guides/**", "docs:", "Bad:x", "lab:**"]
    assert paths.source_patterns("vault", pats) == ("Projets/**",)
    assert paths.source_patterns("docs", pats) == ("guides/**", "**")


def test_policy_sources_deny_by_default():
    facts = policy.NoteFacts("docs:guides/a.md", True, "technical")
    vault_only = policy.Scope()
    assert vault_only.sources == frozenset({"vault"})
    d = policy.visibility(vault_only, facts)
    assert not d.allowed and "source 'docs'" in d.reason
    both = policy.Scope(sources=frozenset({"vault", "docs"}))
    assert policy.visibility(both, facts).allowed
    # un path_allow sans préfixe ne restreint que le vault principal
    s = policy.Scope(sources=frozenset({"vault", "docs"}), path_allow=("Projets/**",))
    assert policy.visibility(s, facts).allowed
    assert not policy.visibility(s, policy.NoteFacts("Perso/x.md", True, "technical")).allowed
    s = policy.Scope(
        sources=frozenset({"vault", "docs"}), path_allow=("docs:guides/**",), path_deny=("docs:guides/secret*",)
    )
    assert policy.visibility(s, facts).allowed
    assert not policy.visibility(s, policy.NoteFacts("docs:top.md", True, "technical")).allowed
    assert not policy.visibility(s, policy.NoteFacts("docs:guides/Secret.md", True, "technical")).allowed
    # exclusions évaluées dans la source (le préfixe ne masque pas un dossier caché)
    s = policy.Scope(sources=frozenset({"docs"}), exclude=("**/.*",))
    assert not policy.visibility(s, policy.NoteFacts("docs:.git/x.md", True, "technical")).allowed
    assert not policy.visibility(both, policy.NoteFacts("Bad:x.md", True, "technical")).allowed
    # aller-retour JSON (fonction SQL) ; un scope JSON sans « src » = vault seul
    assert policy.Scope.from_json(both.to_json()).sources == both.sources
    legacy = '{"s":["technical"],"a":[],"d":[],"p":null,"r":true,"w":false,"c":false,"x":[]}'
    assert policy.Scope.from_json(legacy).sources == frozenset({"vault"})


def test_config_validation(env):
    root = env.root / "x"
    with pytest.raises(ValidationError, match="réservé"):
        make_settings(env, sources=[{"name": "vault", "path": root}])
    with pytest.raises(ValidationError):
        make_settings(env, sources=[{"name": "Docs", "path": root}])
    with pytest.raises(ValidationError, match="exige git_dir"):
        make_settings(env, sources=[{"name": "lab", "path": root, "writable": True}])
    with pytest.raises(ValidationError, match="déjà utilisé"):
        make_settings(env, sources=[{"name": "lab", "path": root, "writable": True, "git_dir": env.git_dir}])
    with pytest.raises(ValidationError, match="lecture seule"):
        make_settings(
            env,
            sources=[
                {"name": "lab", "path": root, "writable": True, "git_dir": root, "default_sensitivity": "technical"}
            ],
        )
    # E50 : le catalogue est en base ; la config ne vérifie que la forme du nom.
    with pytest.raises(ValidationError, match="default_sensitivity invalide"):
        make_settings(env, sources=[{"name": "docs", "path": root, "default_sensitivity": "Secret!"}])
    with pytest.raises(ValidationError, match="double"):
        make_settings(env, sources=[{"name": "docs", "path": root}, {"name": "docs", "path": root}])
    s = make_settings(env, sources=[{"name": "docs", "path": root, "exclude": ["Brouillons/**"]}])
    assert "Brouillons/**" in s.effective_excludes(source="docs")
    assert "Brouillons/**" not in s.effective_excludes()


# --- index, lecture --------------------------------------------------------------------------


def test_index_and_read_only_source(env):
    svc = build_services(settings_with_sources(env))
    svc.indexer.scan()
    rows = {r[0]: r[1] for r in svc.db.fetchall("SELECT path, sensitivity FROM notes")}
    assert rows["docs:guides/install.md"] == "technical"  # default_sensitivity (sans front matter)
    assert rows["docs:top.md"] == "technical"  # front matter sans sensitivity
    assert rows["docs:guides/secret.md"] == "finance"  # la valeur explicite prime
    assert rows["docs:broken.md"] is None  # front matter invalide : reste non classé
    assert "docs:.cache/x.md" not in rows and "lab:carnet.md" in rows
    assert env.files["genki"] in rows  # vault principal : chemins nus
    nf = svc.vault.read("docs:guides/install.md")
    assert nf.rel == "docs:guides/install.md" and nf.parsed.frontmatter == {"sensitivity": "technical"}
    assert (env.root / "docs/guides/install.md").read_text().startswith("# Installer")  # jamais écrit
    assert svc.vault.is_writable("lab:carnet.md") and not svc.vault.is_writable("docs:top.md")
    assert not svc.vault.is_writable("zzz:x.md")
    for bad in ("zzz:x.md", "docs:absent.md"):
        with pytest.raises(paths.PathNotFound):
            svc.vault.read(bad)
    with pytest.raises(paths.PathNotFound):
        svc.vault.ensure_inbox("zzz")
    with pytest.raises(paths.PathNotFound):  # une Vault refuse le chemin d'une autre source
        svc.vault.primary.resolve("docs:top.md")
    # source démontée : ses notes quittent l'index au scan suivant, le reste est intact
    import shutil

    shutil.rmtree(env.root / "docs")
    svc.indexer.scan()
    assert not svc.db.scalar("SELECT COUNT(*) FROM notes WHERE path LIKE 'docs:%'")
    assert svc.db.scalar("SELECT COUNT(*) FROM notes WHERE path = ?", (env.files["genki"],))
    svc.indexer.index_path("docs:top.md")  # disparue : retirée sans erreur


async def test_mcp_with_sources(env):
    async with running_app(settings_with_sources(env)) as app:
        _, vault_only = make_token(app, "vault@test")
        _, both = make_token(app, "docs@test", sources=["vault", "docs", "lab"], can_write=True, can_create=True)
        async with mcp_client(app, vault_only) as c:
            err, r = await call(c, "read_note", path="docs:guides/install.md")
            assert err and r["error"] == "not_found"
            err, r = await call(c, "search_notes", query="kubernetes")
            assert not err and not any(":" in x["path"] for x in r["results"])
            err, r = await call(c, "whoami")
            assert [s["name"] for s in r["sources"]] == ["vault"]
        async with mcp_client(app, both) as c:
            err, r = await call(c, "whoami")
            assert {s["name"]: s["writable"] for s in r["sources"]} == {"vault": True, "docs": False, "lab": True}
            err, r = await call(c, "search_notes", query="kubernetes", path_prefix="docs:")
            found = {x["path"] for x in r["results"]}
            assert found == {"docs:guides/install.md", "docs:top.md"}, found  # finance / cassé : invisibles
            err, r = await call(c, "list_notes")
            assert "docs:" in r["folders"] and "lab:" in r["folders"]
            assert not any(":" in i["path"] for i in r["items"])
            err, r = await call(c, "list_notes", folder="docs:")
            assert [i["path"] for i in r["items"]] == ["docs:top.md"] and r["folders"] == ["docs:guides"]
            err, r = await call(c, "list_notes", folder="docs:guides", recursive=True)
            assert [i["path"] for i in r["items"]] == ["docs:guides/install.md"]
            err, r = await call(c, "list_notes", folder="Bad:x")
            assert err and r["error"] == "invalid_path"
            # source en lecture seule : refus explicite, fichier intact
            err, d = await call(c, "read_note", path="docs:top.md")
            assert not err
            err, r = await call(c, "append_to_note", path="docs:top.md", content="x", expected_etag=d["etag"])
            assert err and r["error"] == "forbidden" and "lecture seule" in r["message"]
            err, r = await call(c, "flag_conflict", path="docs:top.md", description="contradiction")
            assert not err and r["written_to_note"] is False
            err, r = await call(c, "create_note", title="Essai", content="x", sensitivity="technical", source="docs")
            assert err and r["error"] == "forbidden"
            err, r = await call(c, "create_note", title="Essai", content="x", sensitivity="technical", source="zzz")
            assert err and r["error"] == "invalid_argument"
            # source en écriture : commit dans SON dépôt
            err, d = await call(c, "read_note", path="lab:carnet.md")
            err, r = await call(c, "append_to_note", path="lab:carnet.md", content="ajout", expected_etag=d["etag"])
            assert not err and r["commit"], r
            log = app.state.services.gits["lab"].last_commit()["subject"]
            assert "carnet.md" in log
            err, r = await call(
                c, "create_note", title="Idée labo", content="corps", sensitivity="technical", source="lab"
            )
            assert not err and r["path"] == "lab:0. Inbox-Agents/Idée labo.md" and r["commit"], r
            assert (env.root / "lab" / "0. Inbox-Agents" / "Idée labo.md").is_file()
        svc = app.state.services
        assert set(svc.gits) == {"vault", "lab"}
        sha = r["commit"]
        assert "Idée labo" in app.state.admin.git_show(sha, None)
        assert "Idée labo" in app.state.admin.git_show(sha, "lab:0. Inbox-Agents/Idée labo.md")


def test_check_sources(env):
    text = " | ".join(f.line() for f in check_sources(settings_with_sources(env)))
    assert "source docs" in text and "read-only" in text and "source lab" in text and "git" in text
    assert "monter le dossier en :ro" in text  # docs est inscriptible côté FS : avertissement
    s2 = make_settings(env, sources=[{"name": "gone", "path": env.root / "absent"}])
    assert "introuvable" in " ".join(f.line() for f in check_sources(s2))
