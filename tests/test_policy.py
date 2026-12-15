"""Moteur de politique : matrice (docs/specs/07 « Politique »)."""

import itertools
import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kura import policy as P
from kura.config import BUILTIN_EXCLUDES
from kura.policy import Code, NoteFacts, Scope

from .helpers import legacy_scope

EX = BUILTIN_EXCLUDES

SENS_SETS = [
    frozenset(),
    frozenset({"technical"}),
    frozenset({"technical", "personal"}),
    frozenset(P.SENSITIVITIES),
]
NOTE_SENS = [*P.SENSITIVITIES, None, "public", "Technical", "", 3, ["technical"]]
PATHS = ["1. Projects/Genki/Genki.md", "2. Perso/Santé/x.md", "README.md"]
ALLOWS = [(), ("1. Projects/**",), ("2. Perso",)]
DENIES = [(), ("2. Perso/Santé/**",), ("**/Genki.md",)]
PROJECTS_ALLOW = [None, frozenset({"genki"}), frozenset()]
NOTE_PROJECTS = [None, ["genki"], "genki", ["other"], [1, None]]
RIGHTS = list(itertools.product([True, False], repeat=3))
AGENT_EDIT = [True, False, None, "false", "true", 0, 1]


def expected_visible(sens_set, can_read: bool, scope: Scope, note: NoteFacts) -> bool:
    """Oracle indépendant, écrit à partir du texte de la spec (catégories comparées sans la casse, E60)."""
    if not can_read:
        return False
    if not note.frontmatter_ok:
        return False
    if not (isinstance(note.category, str) and note.category.lower() in P.SENSITIVITIES):
        return False
    if note.category.lower() not in sens_set:
        return False
    path = note.path
    if scope.path_allow:
        ok = False
        for a in scope.path_allow:
            base = a[:-3] if a.endswith("/**") else a
            if path.startswith(base.rstrip("/") + "/"):
                ok = True
        if not ok:
            return False
    for d in scope.path_deny:
        if d == "**/Genki.md" and path.endswith("/Genki.md"):
            return False
        if d.endswith("/**") and path.lower().startswith(d[:-3].lower() + "/"):
            return False
    if scope.projects_allow is not None:
        np = note.projects
        projects = {np} if isinstance(np, str) else {x for x in (np or []) if isinstance(x, str)}
        if not projects & scope.projects_allow:
            return False
    return True


def test_matrix_visibility_and_write():
    n = 0
    for sens_set, ns, path, allow, deny, pa, np, rights in itertools.product(
        SENS_SETS, NOTE_SENS, PATHS, ALLOWS, DENIES, PROJECTS_ALLOW, NOTE_PROJECTS, RIGHTS
    ):
        can_read, can_write, can_create = rights
        scope = legacy_scope(sens_set, allow, deny, pa, can_read, can_write, can_create, EX)
        for ae in (True, False):
            note = NoteFacts(path, True, ns, np, ae)
            vis = P.visibility(scope, note)
            assert vis.allowed is expected_visible(sens_set, can_read, scope, note), (scope, note, vis)
            if not vis.allowed:
                assert vis.code is Code.NOT_FOUND
            w = P.write_access(scope, note)
            assert w.allowed is (vis.allowed and can_write and ae is True)
            if vis.allowed and not w.allowed:
                assert w.code is Code.FORBIDDEN
            if not vis.allowed:
                assert w.code is Code.NOT_FOUND
            n += 1
    assert n > 50_000


@pytest.mark.parametrize("ae", AGENT_EDIT)
def test_agent_edit_values(ae):
    scope = legacy_scope(frozenset(P.SENSITIVITIES), can_write=True, exclude=EX)
    note = NoteFacts("a.md", True, "technical", None, ae)
    assert P.visibility(scope, note).allowed
    w = P.write_access(scope, note)
    assert w.allowed is (ae is True)
    if not w.allowed:
        assert w.code is Code.FORBIDDEN


@pytest.mark.parametrize("fm_ok", [False])
@pytest.mark.parametrize("sens", P.SENSITIVITIES)
def test_invalid_frontmatter_invisible_everywhere(fm_ok, sens):
    scope = legacy_scope(frozenset(P.SENSITIVITIES), can_write=True, can_create=True, exclude=EX)
    note = NoteFacts("a.md", fm_ok, sens, None, True, parse_error="YAML invalide")
    d = P.visibility(scope, note)
    assert not d.allowed and d.code is Code.NOT_FOUND and "invalide" in d.reason


@pytest.mark.parametrize("path", [".obsidian/x.md", "Templates/a.md", "a/.b.md", "a.png", "x.md.icloud"])
def test_excluded_paths_invisible(path):
    scope = legacy_scope(frozenset(P.SENSITIVITIES), exclude=EX)
    assert not P.visibility(scope, NoteFacts(path, True, "technical")).allowed


def test_path_deny_case_insensitive_allow_case_sensitive():
    scope = legacy_scope(frozenset(P.SENSITIVITIES), path_allow=("Work/**",), path_deny=("Work/Secret/**",), exclude=EX)
    assert P.visibility(scope, NoteFacts("Work/a.md", True, "technical")).allowed
    assert not P.visibility(scope, NoteFacts("work/a.md", True, "technical")).allowed
    assert not P.visibility(scope, NoteFacts("Work/secret/a.md", True, "technical")).allowed


def test_frontmatter_update_rules():
    assert P.frontmatter_update({"title": "x", "tags": ["a"]}).allowed
    for k in P.PROTECTED_FIELDS:
        d = P.frontmatter_update({k: "x"})
        assert d.code is Code.FORBIDDEN
    assert P.frontmatter_update({}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"type": "weird"}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"domain": "tech"}).allowed
    assert P.frontmatter_update({"projects": "genki"}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"title": "a\nb"}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"title": 3}).code is Code.INVALID_ARGUMENT
    # champ protégé + inconnu : protégé l'emporte
    assert P.frontmatter_update({"sensitivity": "technical", "foo": 1}).code is Code.FORBIDDEN
    # champs protégés en plus (administration)
    assert P.frontmatter_update({"status": "x"}, ["status"]).code is Code.FORBIDDEN


def test_e70_free_frontmatter_and_kura_prefix_protected():
    """E70 : clés libres acceptées (Todo, projet…), toute clé kura_* refusée, quelle que soit la casse."""
    assert P.frontmatter_update({"due": "2026-12-31", "priority": 2, "done": False, "steps": ["a", 1]}).allowed
    assert P.frontmatter_update({"summary": "x"}).allowed
    for k in ("kura_category", "kura_author", "KURA_x", "kura_new_key", "created", "updated", "id", "agent_edit"):
        assert P.frontmatter_update({k: "x"}).code is Code.FORBIDDEN, k
    assert P.frontmatter_update({"bad key": 1}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"_x": 1}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"x": {"nested": 1}}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"x": [[1]]}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({"x": "a" * 501}).code is Code.INVALID_ARGUMENT
    assert P.frontmatter_update({f"k{i}": 1 for i in range(51)}).code is Code.INVALID_ARGUMENT
    assert P.public_frontmatter({"kura_id": "x", "Kura_Category": "y", "title": "t"}) == {"title": "t"}


def test_e70_replaced_category_new_one_decides():
    """E70 : une catégorie remplacée → la nouvelle fait foi ; chaîne suivie ; boucle → non classée."""
    rep = P.resolve_replacements({"aa": "bb", "bb": "cc", "cc": None, "xx": "yy", "yy": "xx", "zz": None})
    assert dict(rep) == {"aa": "cc", "bb": "cc", "xx": P.UNCLASSIFIED, "yy": P.UNCLASSIFIED}
    cat = frozenset({"aa", "bb", "cc", "xx", "yy"})
    scope = Scope(grants=frozenset({("cc", "read")}), catalog=cat, replaced=rep)
    assert P.visibility(scope, NoteFacts("n.md", True, "AA")).allowed
    assert P.note_key(scope, "bb") == "cc"
    old_reader = Scope(grants=frozenset({("aa", "read")}), catalog=cat, replaced=rep)
    assert not P.visibility(old_reader, NoteFacts("n.md", True, "aa")).allowed
    assert P.note_key(scope, "xx") == P.UNCLASSIFIED
    assert Scope.from_json(scope.to_json()) == scope


def test_create_access():
    """E61 : la création se juge sur la catégorie que la note AURA (celle de son dossier, ou non classée)."""
    s = legacy_scope(frozenset({"technical"}), can_create=True, exclude=EX)
    assert P.create_access(s, "technical").allowed
    assert P.create_access(s, "health").code is Code.FORBIDDEN
    assert P.create_access(s, P.UNCLASSIFIED).code is Code.FORBIDDEN
    assert P.create_access(legacy_scope(frozenset({"technical"}), exclude=EX), "technical").code is Code.FORBIDDEN


def test_tools_by_rights():
    ro = legacy_scope(can_read=True, exclude=EX)
    assert P.allowed_tools(ro) == P.ALWAYS_TOOLS | P.READ_TOOLS
    rw = legacy_scope(can_read=True, can_write=True, exclude=EX)
    assert P.WRITE_TOOLS <= P.allowed_tools(rw)
    assert "create_note" not in P.allowed_tools(rw)
    c = legacy_scope(can_read=False, can_create=True, exclude=EX)
    assert P.allowed_tools(c) == P.ALWAYS_TOOLS | {"create_note"}
    # écriture sans lecture : pas d'outil d'écriture (on ne modifie pas ce qu'on ne voit pas)
    assert not P.WRITE_TOOLS & P.allowed_tools(legacy_scope(can_read=False, can_write=True, exclude=EX))
    assert P.tool_access(ro, "edit_note").code is Code.FORBIDDEN
    assert P.tool_access(ro, "delete_note").code is Code.FORBIDDEN
    assert P.tool_access(ro, "read_note").allowed
    both = legacy_scope(can_read=True, can_create=True, exclude=EX)
    assert not P.PROJECT_TOOLS & P.allowed_tools(both)  # E84 : il faut aussi l'Arborescence
    tree = legacy_scope(can_read=True, can_create=True, caps={"tree"}, exclude=EX)
    assert P.PROJECT_TOOLS <= P.allowed_tools(tree)
    # renommer = droit Déplacement (E82, révise E64)
    assert "rename_note" in P.MOVE_TOOLS and P.tool_access(ro, "rename_note").code is Code.FORBIDDEN


def test_scope_json_roundtrip():
    s = legacy_scope(frozenset({"technical", "health"}), ("a/**",), ("b",), frozenset({"x"}), True, True, False, EX)
    assert Scope.from_json(s.to_json()) == s
    s2 = legacy_scope(exclude=EX, caps=frozenset({"tree"}))
    assert Scope.from_json(s2.to_json()) == s2


def test_sql_functions_match_python():
    s = legacy_scope(frozenset({"technical"}), projects_allow=frozenset({"genki"}), can_write=True, exclude=EX)
    sj = s.to_json()
    assert P.sql_visible(sj, "a.md", 1, "technical", json.dumps(["genki"]), "true") == 1
    assert P.sql_visible(sj, "a.md", 1, "technical", json.dumps(["x"]), "true") == 0
    assert P.sql_visible(sj, "a.md", 0, "technical", json.dumps(["genki"]), "true") == 0
    assert P.sql_writable(sj, "a.md", 1, "technical", json.dumps(["genki"]), "false") == 0
    assert P.sql_writable(sj, "a.md", 1, "technical", json.dumps(["genki"]), "true") == 1
    assert P.sql_visible("not json", "a.md", 1, "technical", None, None) == 0
    assert P.sql_writable("{}", "a.md", 1, "technical", None, None) == 0


@given(
    sens=st.one_of(st.none(), st.text(max_size=20), st.sampled_from(P.SENSITIVITIES), st.integers()),
    path=st.text(min_size=1, max_size=40),
)
def test_property_unknown_sensitivity_never_visible(sens, path):
    scope = legacy_scope(frozenset(P.SENSITIVITIES), exclude=EX)
    d = P.visibility(scope, NoteFacts(path, True, sens))
    if d.allowed:
        assert isinstance(sens, str) and sens.lower() in P.SENSITIVITIES
