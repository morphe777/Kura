"""Lot 0.6 (docs/ECARTS.md E70) : front matter kura_*, classifier local. Un test par règle, l'ID dans le nom."""

from __future__ import annotations

from kura import frontmatter as fmod
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, running_app

TECH_RW = {("technical", "read"), ("technical", "write")}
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
