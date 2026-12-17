"""Outils de lecture, visibilité de bout en bout, anti-siphon, audit."""

from __future__ import annotations

import json
import time
import unicodedata

import pytest

from kura import policy
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app

ALL = list(policy.SENSITIVITIES)


async def test_whoami_and_guide(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, sensitivities=["personal"], path_allow=["2. Perso/**"])
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "whoami")
            assert d["rights"] == {"Personal": ["read"]} and d["capabilities"] == {"tree": False, "classify": False}
            assert d["remaining"]["requests_this_minute"] == 59
            # _Agents.md est technical et hors path_allow : get_guide le sert quand même
            err, d = await call(c, "get_guide")
            assert not err and "Cherche avant de créer" in d["content"]
            err, d = await call(c, "read_note", path="_Agents.md")
            assert err and d["error"] == "not_found"


async def test_invisible_and_missing_are_identical(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            outs = []
            for path in (
                env.files["health"],
                "2. Perso/Santé/Inexistant.md",
                env.files["nofm"],
                env.files["badyaml"],
                env.files["unknown_sens"],
                "lien-externe.md",
                "lien-interne.md",
                "finance/Budget.md",
                "3. finance/Budget.md",
            ):
                r = await c.call_tool("read_note", {"path": path})
                outs.append((r.is_error, r.content[0].text))
            assert len(set(outs)) == 1 and outs[0][0] is True
            assert json.loads(outs[0][1]) == {"error": "not_found", "message": "Note introuvable."}
            # timing raisonnable : même ordre de grandeur. Échauffement puis appels alternés (un premier appel
            # plus lent ou une pause de la machine ne pèse plus sur un seul des deux chemins).
            probes = (env.files["health"], "Nope/Inexistant.md")
            for path in probes:
                await c.call_tool("read_note", {"path": path})
            t = [0.0, 0.0]
            for _ in range(10):
                for i, path in enumerate(probes):
                    t0 = time.perf_counter()
                    await c.call_tool("read_note", {"path": path})
                    t[i] += time.perf_counter() - t0
            assert max(t) < 5 * min(t) + 0.05
            r = await c.call_tool("read_note", {"path": "../etc/passwd"})
            assert json.loads(r.content[0].text)["error"] == "invalid_path"


async def test_read_by_id_and_section(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", id="01JE8Z6Q3K7M2V9X4T5R0B1C2D")
            assert not err and d["path"] == env.files["genki"]
            assert d["sections"] == ["Résumé", "Architecture", "À vérifier"]
            assert d["frontmatter"]["custom_key"] == "valeur inconnue"
            err, d = await call(c, "read_note", path=env.files["genki"], section="Résumé")
            assert (
                d["content"].startswith("## Résumé")
                and "kumquat" in d["content"]
                and "Architecture" not in d["content"]
            )
            err, d = await call(c, "read_note", path=env.files["genki"], section="Absente")
            assert err and d["error"] == "invalid_argument"
            err, d = await call(c, "read_note")
            assert err and d["error"] == "invalid_argument"
            err, d = await call(c, "read_note", id="inconnu")
            assert err and d["error"] == "not_found"


async def test_read_size_limit(env):
    big = env.vault / "1. Projects" / "Gros.md"
    big.write_text("---\nkura_category: technical\n---\n## A\n\n" + "x" * 210_000 + "\n## B\n\npetit\n")
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path="1. Projects/Gros.md")
            assert err and d["error"] == "invalid_argument" and "section" in d["message"]
            err, d = await call(c, "read_note", path="1. Projects/Gros.md", section="B")
            assert not err and "petit" in d["content"]


async def test_nfc_nfd_requests(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, sensitivities=ALL)
        async with mcp_client(app, tok) as c:
            got = []
            for form in ("NFC", "NFD"):
                err, d = await call(c, "read_note", path=unicodedata.normalize(form, "Été à Kyōto.md"))
                assert not err
                got.append((d["path"], d["etag"]))
            assert got[0] == got[1]


async def test_search_never_leaks_invisible(env):
    async with running_app(make_settings(env)) as app:
        _, tech = make_token(app, "tech@x")
        _, health = make_token(app, "health@x", sensitivities=["health"])
        async with mcp_client(app, tech) as c:
            err, d = await call(c, "search_notes", query="zorglubine")
            assert not err and d["results"] == []
            err, d = await call(c, "search_notes", query="tournesol", limit=20)
            paths = {r["path"] for r in d["results"]}
            assert env.files["health"] not in paths and env.files["nofm"] not in paths
            assert not any(p.startswith(("Templates", ".obsidian", ".trash", "Excalidraw")) for p in paths)
            assert "lien-externe.md" not in paths
        async with mcp_client(app, health) as c:
            err, d = await call(c, "search_notes", query="zorglubine")
            assert [r["path"] for r in d["results"]] == [env.files["health"]]
            assert d["results"][0]["section"] == "Résultats"


async def test_search_limits_and_escaping(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "search_notes", query="lorem", limit=500)
            assert not err and d["count"] <= 20
            err, d = await call(c, "search_notes", query="tournesol", limit=500)
            assert d["count"] <= 20
            for r in d["results"]:
                assert len(r["snippet"]) <= 300
            err, d = await call(c, "search_notes", query="lorem ipsum")
            assert all(len(r["snippet"]) <= 300 for r in d["results"])
            # opérateurs FTS5 traités comme du texte
            for q in ['"', "NOT", "a OR b", "title:x", "*", "NEAR(a b)", "(", "kum*", "^x"]:
                err, d = await call(c, "search_notes", query=q)
                assert not err or d["error"] == "invalid_argument"
            err, d = await call(c, "search_notes", query="x" * 201)
            assert err and d["error"] == "invalid_argument"
            err, d = await call(c, "search_notes", query="   ")
            assert err and d["error"] == "invalid_argument"
            # accents ignorés
            err, d = await call(c, "search_notes", query="cafe")
            assert any(r["path"] == "Café.md" for r in d["results"])
            # filtres
            err, d = await call(c, "search_notes", query="tournesol", path_prefix="1. Projects/Genki/Notes", limit=3)
            assert d["count"] == 3 and all(r["path"].startswith("1. Projects/Genki/Notes/") for r in d["results"])
            err, d = await call(c, "search_notes", query="REST", type="decision")
            assert [r["path"] for r in d["results"]] == [env.files["genki_adr"]]
            err, d = await call(c, "search_notes", query="outil", project="memento")
            assert {r["path"] for r in d["results"]} == {env.files["memento"]}


async def test_search_visibility_in_sql_not_post_filter(env):
    """Beaucoup de notes invisibles mieux classées : les visibles doivent quand même sortir."""
    for i in range(40):
        p = env.vault / "2. Perso" / "Santé" / f"Masque {i}.md"
        p.write_text("---\nkura_category: health\n---\n" + "aiguille " * 50 + "\n")
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        (env.vault / "Visible.md").write_text("---\nkura_category: technical\n---\nune aiguille\n")
        app.state.services.indexer.scan()
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "search_notes", query="aiguille", limit=5)
            assert [r["path"] for r in d["results"]] == ["Visible.md"]


async def test_search_sees_external_change_after_rescan(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            p = env.vault / env.files["memento"]
            p.write_text(p.read_text() + "\nmot-nouveau capybara\n")
            app.state.services.indexer.scan()
            err, d = await call(c, "search_notes", query="capybara")
            assert [r["path"] for r in d["results"]] == [env.files["memento"]]
            # reclassement humain en health : disparaît même avant le rescan suivant
            p.write_text(p.read_text().replace("kura_category: technical", "kura_category: health"))
            err, d = await call(c, "search_notes", query="capybara")
            assert d["results"] == []


async def test_list_notes(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "list_notes")
            assert "2. Perso" not in d["folders"] and "3. Finance" not in d["folders"]
            assert "1. Projects" in d["folders"] and "Templates" not in d["folders"]
            assert {i["path"] for i in d["items"]} >= {"Café.md", "_Agents.md", "XSS.md"}
            assert env.files["nofm"] not in {i["path"] for i in d["items"]}
            err, d = await call(c, "list_notes", folder="2. Perso")
            assert d["items"] == [] and d["folders"] == []
            err, d = await call(c, "list_notes", folder="1. Projects/Genki/Notes", limit=5)
            assert len(d["items"]) == 5 and d["next_cursor"]
            seen = [i["path"] for i in d["items"]]
            while d["next_cursor"]:
                err, d = await call(c, "list_notes", folder="1. Projects/Genki/Notes", limit=5, cursor=d["next_cursor"])
                seen += [i["path"] for i in d["items"]]
            assert len(seen) == len(set(seen)) == 12
            err, d = await call(c, "list_notes", folder="1. Projects", recursive=True, limit=100)
            assert len(d["items"]) >= 17
            err, d = await call(c, "list_notes", folder=".obsidian")
            assert err and d["error"] == "invalid_path"
            err, d = await call(c, "list_notes", folder="../x")
            assert err and d["error"] == "invalid_path"
            err, d = await call(c, "list_notes", cursor="!!!")
            assert err and d["error"] == "invalid_argument"


# --- anti-siphon -------------------------------------------------------------------------


async def test_rate_limit_61st_request(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            for _ in range(60):
                err, d = await call(c, "whoami")
                assert not err
            err, d = await call(c, "whoami")
            assert err and d["error"] == "rate_limited" and 1 <= d["retry_after"] <= 60


async def test_daily_limit_override(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, rate_per_day=3)
        async with mcp_client(app, tok) as c:
            for _ in range(3):
                assert not (await call(c, "whoami"))[0]
            err, d = await call(c, "whoami")
            assert d["error"] == "rate_limited" and d["retry_after"] > 3600


async def test_bytes_quota(env):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, bytes_per_hour=3000)
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path=env.files["genki"])
            assert not err
            refused = False
            for _ in range(5):
                err, d = await call(c, "read_note", path=env.files["genki"])
                if err:
                    assert d["error"] == "rate_limited" and d["retry_after"] >= 1
                    refused = True
                    break
            assert refused


async def test_circuit_breaker(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        tid, tok = make_token(app, breaker_notes=3)
        async with mcp_client(app, tok) as c:
            for k in ("n01", "n02", "n03"):
                err, d = await call(c, "read_note", path=env.files[k])
                assert not err
            # relire une note déjà lue ne compte pas
            assert not (await call(c, "read_note", path=env.files["n01"]))[0]
            err, d = await call(c, "read_note", path=env.files["n04"])
            assert err and d["error"] == "suspended"
            assert "contenu" not in json.dumps(d)
            with pytest.raises(Exception):
                await c.call_tool("whoami", {})
        row = svc.tokens.get(tid)
        assert row["status"] == "suspended" and row["status_reason"] == "circuit_breaker"
        assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='circuit_breaker' AND token_id=?", (tid,)) == 1


async def test_breaker_search_snippets_count_0_2(env):
    async with running_app(make_settings(env)) as app:
        tid, tok = make_token(app, breaker_notes=2)
        async with mcp_client(app, tok) as c:
            # 10 notes en snippets = 2.0 (≤ seuil)
            err, d = await call(c, "search_notes", query="tournesol", path_prefix="1. Projects/Genki/Notes", limit=10)
            assert not err and d["count"] == 10
            err, d = await call(c, "search_notes", query="tournesol", path_prefix="1. Projects/Genki/Notes", limit=11)
            assert err and d["error"] == "suspended"


async def test_counters_survive_restart(env):
    s = make_settings(env)
    async with running_app(s) as app:
        tid, tok = make_token(app, rate_per_min=3, breaker_notes=2)
        async with mcp_client(app, tok) as c:
            assert not (await call(c, "read_note", path=env.files["n01"]))[0]
            assert not (await call(c, "read_note", path=env.files["n02"]))[0]
    async with running_app(s) as app:
        async with mcp_client(app, tok) as c:
            err, d = await call(c, "read_note", path=env.files["n03"])
            assert err and d["error"] == "suspended"


# --- audit -------------------------------------------------------------------------------


async def test_exactly_one_audit_line_per_tool_call(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        _, tok = make_token(app)
        async with mcp_client(app, tok) as c:
            calls = [
                ("whoami", {}),
                ("read_note", {"path": env.files["genki"]}),
                ("read_note", {"path": env.files["health"]}),
                ("read_note", {"path": 3}),
                ("edit_note", {"path": "x"}),
                ("nope", {}),
                ("search_notes", {"query": "tournesol"}),
                ("list_notes", {}),
            ]
            for tool, args in calls:
                await c.call_tool(tool, args)
        rows = svc.db.fetchall(
            "SELECT tool_or_action, status, args_json, notes_json, bytes_out FROM audit_log "
            "WHERE kind='mcp' ORDER BY id"
        )
        assert [(r[0], r[1]) for r in rows] == [
            ("whoami", "ok"),
            ("read_note", "ok"),
            ("read_note", "not_found"),
            ("read_note", "invalid_argument"),
            ("edit_note", "forbidden"),
            ("nope", "forbidden"),
            ("search_notes", "ok"),
            ("list_notes", "ok"),
        ]
        assert json.loads(rows[1][3]) == [env.files["genki"]] and rows[1][4] > 0
        # pas de contenu de note dans l'audit
        dump = json.dumps([dict(r) for r in svc.db.fetchall("SELECT * FROM audit_log")], ensure_ascii=False)
        for secret in ("kumquat", "zorglubine", "SQLite", "Préambule"):
            assert secret not in dump
