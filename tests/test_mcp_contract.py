"""Non-régression du **contrat MCP** (E77) : Classy et les autres agents en dépendent.

L'instantané ``tests/contract/mcp_contract.json`` a été pris sur la 0.7.0, avant le front séparé. Il fige :
- les instructions du serveur et ses capacités ;
- pour chaque profil (les 4 rôles standard + un rôle « tout sauf Classement ») : la liste des outils MCP
  (nom, description, schémas d'entrée et de sortie, annotations) et le catalogue REST ``/api/v1/tools`` ;
- la **forme** (clés et types) des réponses d'un parcours d'appels, et les erreurs exactes (code + message).

Toute différence fait échouer le test. Une évolution VOULUE du contrat se régénère explicitement :
``UPDATE_MCP_CONTRACT=1 uv run pytest tests/test_mcp_contract.py`` (puis relire le diff de l'instantané).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from kura import policy
from kura.tokens import TokenSpec
from tests.conftest import make_settings
from tests.helpers import call, http, mcp_client, running_app
from tests.vaultgen import fm

SNAPSHOT = Path(__file__).parent / "contract" / "mcp_contract.json"
PROFILES = ("Classifier", "Lecteur", "Rédacteur", "Rangement", "Tout")


def shape(v: Any) -> Any:
    """Forme d'une valeur JSON : clés et types, sans les valeurs (dates, etags, identifiants varient)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        seen: dict[str, Any] = {}
        for x in v:
            s = shape(x)
            seen.setdefault(json.dumps(s, sort_keys=True, ensure_ascii=False), s)
        return [seen[k] for k in sorted(seen)]
    if v is None:
        return "null"
    return type(v).__name__


def tool_dump(t: Any) -> dict[str, Any]:
    return t.model_dump(mode="json", by_alias=True, exclude_none=True)


def make_profiles(svc: Any) -> dict[str, str]:
    """Un jeton par profil ; « Tout » = chaque droit sur chaque catégorie et « Non classée » + Arborescence."""
    roles = {r.name: r.id for r in svc.roles.list()}
    keys = [c.name.lower() for c in svc.categories.list()] + [policy.UNCLASSIFIED]
    grants = {(k, r) for k in keys for r in policy.RIGHTS}
    roles["Tout"] = svc.roles.create("Tout", "tous les droits", {"tree"}, grants)
    out = {}
    for i, name in enumerate(PROFILES):
        _tid, plain = svc.tokens.create(TokenSpec(name=f"contrat-{i}", agent="contrat", roles=[roles[name]]))
        out[name] = plain
    return out


async def journey(app: Any, env: Any, toks: dict[str, str]) -> dict[str, Any]:
    """Parcours d'appels déterministe ; on garde la forme de chaque réponse (et l'erreur exacte si erreur)."""
    steps: dict[str, Any] = {}

    async def step(c: Any, label: str, tool: str, **args: Any) -> dict[str, Any]:
        err, d = await call(c, tool, **args)
        steps[label] = {"is_error": err, "shape": shape(d)}
        if err:
            steps[label]["error"] = {"error": d.get("error"), "message": d.get("message")}
        return d

    genki = env.files["genki"]
    async with mcp_client(app, toks["Lecteur"]) as c:
        await step(c, "lecteur.whoami", "whoami")
        await step(c, "lecteur.get_coherence_rules", "get_coherence_rules")
        await step(c, "lecteur.get_guide", "get_guide")
        await step(c, "lecteur.list_categories", "list_categories")
        await step(c, "lecteur.list_folders", "list_folders")
        await step(c, "lecteur.search_notes", "search_notes", query="tournesol")
        await step(c, "lecteur.search_archives", "search_archives", query="tournesol")
        await step(c, "lecteur.list_notes", "list_notes", folder="1. Projects/Genki", recursive=True, limit=5)
        await step(c, "lecteur.read_note", "read_note", path=genki)
        await step(c, "lecteur.read_note.section", "read_note", path=env.files["genki_adr"], section="Décision")
        await step(c, "lecteur.read_note.missing", "read_note", path="Nope/Inexistant.md")
        await step(c, "lecteur.read_note.invisible", "read_note", path=env.files["health"])
        await step(c, "lecteur.list_changes", "list_changes", hours=24)
        await step(c, "lecteur.backlinks", "backlinks", path=genki)
        await step(c, "lecteur.broken_links", "broken_links")
        await step(
            c, "lecteur.edit_note.absent", "edit_note", path=genki, old_text="a", new_text="b", expected_etag="x"
        )

    async with mcp_client(app, toks["Rédacteur"]) as c:
        d = await step(c, "redacteur.create_note", "create_note", title="Contrat", content="## A\n\nTexte.\n",
                       folder="1. Projects/Genki")  # fmt: skip
        await step(c, "redacteur.read_note.created_unclassified", "read_note", path=d.get("path", ""))
        path = env.files["memento"]
        d = await step(c, "redacteur.read_note", "read_note", path=path)
        etag = d.get("etag", "")
        d = await step(c, "redacteur.edit_note", "edit_note", path=path, old_text="outil de mémoire", new_text="outil",
                       expected_etag=etag)  # fmt: skip
        etag = d.get("etag", etag)
        await step(c, "redacteur.edit_note.stale", "edit_note", path=path, old_text="Mot", new_text="X",
                   expected_etag="0" * 16)  # fmt: skip
        d = await step(c, "redacteur.replace_section", "replace_section", path=path, heading="Résumé", content="Neuf.\n",
                       expected_etag=etag)  # fmt: skip
        etag = d.get("etag", etag)
        d = await step(c, "redacteur.append_to_note", "append_to_note", path=path, content="Fin.\n",
                       expected_etag=etag)  # fmt: skip
        etag = d.get("etag", etag)
        d = await step(c, "redacteur.update_frontmatter", "update_frontmatter", path=path, fields={"status": "draft"},
                   expected_etag=etag)  # fmt: skip
        etag = d.get("etag", etag)
        await step(c, "redacteur.update_frontmatter.kura", "update_frontmatter", path=path,
                   fields={"kura_category": "Finance"}, expected_etag=etag)  # fmt: skip
        await step(c, "redacteur.flag_conflict", "flag_conflict", path=path, description="Contradiction.")

    async with mcp_client(app, toks["Rangement"]) as c:
        d = await step(c, "rangement.read_note", "read_note", path=env.files["n01"])
        await step(c, "rangement.move_note", "move_note", path=env.files["n01"], folder="1. Projects/Memento",
                   expected_etag=d.get("etag", ""))  # fmt: skip

    async with mcp_client(app, toks["Tout"]) as c:
        d = await step(c, "tout.read_note", "read_note", path=env.files["n02"])
        await step(c, "tout.delete_note", "delete_note", path=env.files["n02"], expected_etag=d.get("etag", ""))

        # Lot 0.9 (E82, E84, E87, E88)
        for suffix in ("Page principale", "Décisions", "Journal"):
            tpl = env.vault / "9. System/Templates" / f"Modèle - Projet - {suffix}.md"
            tpl.parent.mkdir(parents=True, exist_ok=True)
            tpl.write_text(fm("technical", title="M") + "# {{name}}\n", encoding="utf-8")
        await step(c, "tout.get_template", "get_template", name="Modèle - Projet - Journal")
        await step(c, "tout.create_project", "create_project", domain="tech", name="Essai", areas=["Santé"])
        await step(c, "tout.list_projects", "list_projects")
        await step(c, "tout.rename_note", "rename_note", path=env.files["n03"], new_title="Note renommée")
        await step(c, "tout.rename_folder", "rename_folder", path="1. Projects/tech/Essai", new_name="Essai 2")
        await step(c, "tout.git_status", "git_status")

    async with mcp_client(app, toks["Classifier"]) as c:
        d = await step(c, "classifier.list_notes_index", "list_notes_index", limit=3)
        d = await step(c, "classifier.read_note", "read_note", path=env.files["nofm"])
        await step(c, "classifier.set_classification", "set_classification", path=env.files["nofm"],
                   category="Technical", confidence=0.9, source="classifier",
                   expected_hash=d.get("hash", ""))  # fmt: skip
        await step(c, "classifier.set_classification.stale", "set_classification", path=env.files["cafe"],
                   category="Technical", confidence=0.9, source="classifier", expected_hash="0" * 64)  # fmt: skip
        await step(c, "classifier.set_folder_category", "set_folder_category", folder="1. Projects/Memento",
                   category="Technical")  # fmt: skip
    return steps


async def current_contract(env: Any) -> dict[str, Any]:
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        toks = make_profiles(svc)
        out: dict[str, Any] = {"profiles": {}}
        for name, tok in toks.items():
            async with mcp_client(app, tok) as c:
                tools = sorted((tool_dump(t) for t in (await c.list_tools()).tools), key=lambda t: t["name"])
                if name == "Classifier":
                    out["instructions"] = c.instructions
                    out["capabilities"] = c.server_capabilities.model_dump(mode="json", exclude_none=True)
            async with http(app, tok) as h:
                r = await h.get("/api/v1/tools")
                rest = r.json()
                rest["server"] = rest["server"].split(" ")[0]  # « kura X.Y.Z » : la version change à chaque livraison
            out["profiles"][name] = {"mcp_tools": tools, "rest_catalog": rest}
        out["journey"] = await journey(app, env, toks)
        return out


async def test_e77_mcp_contract_unchanged(env):
    got = await current_contract(env)
    if os.environ.get("UPDATE_MCP_CONTRACT") == "1":
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(got, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    want = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    # Comparaison section par section : un échec dit où le contrat a bougé.
    assert got.get("instructions") == want["instructions"]
    assert got.get("capabilities") == want["capabilities"]
    for name in PROFILES:
        g, w = got["profiles"][name], want["profiles"][name]
        assert [t["name"] for t in g["mcp_tools"]] == [t["name"] for t in w["mcp_tools"]], name
        for gt, wt in zip(g["mcp_tools"], w["mcp_tools"], strict=True):
            assert gt == wt, f"{name}: outil {gt['name']}"
        assert g["rest_catalog"] == w["rest_catalog"], name
    assert sorted(got["journey"]) == sorted(want["journey"])
    for label, w in want["journey"].items():
        assert got["journey"][label] == w, label


def test_e77_contract_snapshot_covers_every_tool():
    want = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    from kura.api import TOOLS

    listed = {t["name"] for p in want["profiles"].values() for t in p["mcp_tools"]}
    assert listed == {t.name for t in TOOLS}
    called = {k.split(".")[1] for k in want["journey"]}
    assert called == {t.name for t in TOOLS}
