"""Garde de chemin (docs/specs/07 « Garde de chemin »)."""

import os
import unicodedata
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kura.config import BUILTIN_EXCLUDES
from kura.paths import (
    InvalidPath,
    PathError,
    PathNotFound,
    check_note_path,
    dir_excluded,
    excluded_reason,
    glob_match,
    resolve_note,
    safe_resolve,
    validate_rel,
)

EX = BUILTIN_EXCLUDES


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    (root / "1. Projects" / "Genki").mkdir(parents=True)
    (root / "1. Projects" / "Genki" / "Genki.md").write_text("---\nsensitivity: technical\n---\nok\n")
    (root / "b.md").write_text("b")
    (root / ".obsidian").mkdir()
    (root / ".obsidian" / "app.json").write_text("{}")
    (root / "Templates").mkdir()
    (root / "Templates" / "x.md").write_text("t")
    (root / "x.png").write_bytes(b"\x89PNG")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret")
    os.symlink(outside / "secret.md", root / "link-out.md")
    os.symlink(root / "b.md", root / "link-in.md")
    os.symlink(outside, root / "dirlink")
    # nom NFD sur disque
    nfd = unicodedata.normalize("NFD", "Café été.md")
    (root / nfd).write_text("cafe")
    (root / "Finance").mkdir()
    (root / "Finance" / "Budget.md").write_text("money")
    return root


REFUSED_SYNTAX = [
    "..",
    "../etc/passwd",
    "/etc/passwd",
    "%2e%2e/etc/passwd",
    "a%2fb.md",
    "a\\b.md",
    "..\\x.md",
    "a\x00.md",
    "a\x07b.md",
    "a\nb.md",
    "x" * 513,
    "a/../b.md",
    "./b.md",
    "a//b.md",
    "a/",
    "",
    "C:/x.md",
    "~/x.md",
    "a\u202eb.md",
]


@pytest.mark.parametrize("p", REFUSED_SYNTAX)
def test_refused_syntax(vault, p):
    with pytest.raises(InvalidPath):
        resolve_note(vault, p, EX)


@pytest.mark.parametrize(
    "p",
    [
        ".obsidian/app.json",
        "Templates/x.md",
        "x.png",
        ".trash/a.md",
        "a/.hidden.md",
        "note.md.icloud",
        ".note.md.icloud",
        "Excalidraw/d.md",
        ".git/config",
        "templates/x.md",
    ],
)
def test_refused_by_rules(vault, p):
    with pytest.raises(InvalidPath):
        resolve_note(vault, p, EX)


def test_non_string_refused(vault):
    with pytest.raises(InvalidPath):
        validate_rel(None)
    with pytest.raises(InvalidPath):
        validate_rel(["a.md"])


@pytest.mark.parametrize(
    "p",
    [
        "link-out.md",
        "link-in.md",
        "dirlink/secret.md",
        "absent.md",
        "1. Projects/Genki.md",
        "1. Projects/Genki/absent.md",
        "finance/Budget.md",
        "b.md/x.md",
    ],
)
def test_not_found_on_disk(vault, p):
    with pytest.raises(PathNotFound):
        resolve_note(vault, p, EX)


def test_ok(vault):
    rel, disk = resolve_note(vault, "1. Projects/Genki/Genki.md", EX)
    assert rel == "1. Projects/Genki/Genki.md"
    assert disk.read_text().endswith("ok\n")


def test_nfc_nfd_same_note(vault):
    for form in ("NFC", "NFD"):
        rel, disk = resolve_note(vault, unicodedata.normalize(form, "Café été.md"), EX)
        assert rel == unicodedata.normalize("NFC", "Café été.md")
        assert disk.read_text() == "cafe"


def test_length_limit_exact(vault):
    with pytest.raises(InvalidPath):
        validate_rel("a" * 510 + ".md")
    assert validate_rel("a" * 509 + ".md")


def test_must_exist_false_for_creation(vault):
    p = safe_resolve(vault, "1. Projects/new.md", must_exist=False)
    assert p == Path(os.path.realpath(vault)) / "1. Projects" / "new.md"
    with pytest.raises(PathNotFound):
        safe_resolve(vault, "nope/new.md", must_exist=False)
    with pytest.raises(PathNotFound):
        safe_resolve(vault, "dirlink/new.md", must_exist=False)


def test_root_symlinked_vault_is_ok(tmp_path, vault):
    alias = tmp_path / "alias"
    os.symlink(vault, alias)
    rel, disk = resolve_note(alias, "b.md", EX)
    assert disk.read_text() == "b"


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("1. Projects/Genki/a.md", "1. Projects/**", True),
        ("1. Projects/a.md", "1. Projects/**", True),
        ("1. Projectsx/a.md", "1. Projects/**", False),
        ("1. Projects/a.md", "1. Projects", True),
        ("1. Projects/a.md", "1. Projects/", True),
        ("1. Projects/G/a.md", "1. Projects/*", False),
        ("1. Projects/a.md", "1. Projects/*.md", True),
        ("a/b/.hidden.md", "**/.*", True),
        (".hidden.md", "**/.*", True),
        ("a/b.md", "a/?.md", True),
        ("a/bc.md", "a/?.md", False),
        ("x/Templates/a.md", "Templates/**", False),
        ("a.md", "a.md", True),
        ("a.mdx", "a.md", False),
        ("a.md", "", False),
    ],
)
def test_glob(path, pattern, expected):
    assert glob_match(path, pattern) is expected


def test_glob_ignore_case():
    assert glob_match("finance/x.md", "Finance/**", ignore_case=True)
    assert not glob_match("finance/x.md", "Finance/**")


def test_excluded_reason_and_dirs():
    assert excluded_reason("a.md", EX) is None
    assert excluded_reason("a.MD", EX) is None
    assert excluded_reason("Templates/a.md", EX)
    assert excluded_reason("a.canvas", EX)
    assert dir_excluded(".obsidian", EX)
    assert dir_excluded("Templates", EX)
    assert dir_excluded("x/.git", EX)
    assert not dir_excluded("1. Projects", EX)
    assert not dir_excluded("", EX)


def test_check_note_path_returns_nfc():
    assert check_note_path(unicodedata.normalize("NFD", "é.md"), EX) == "é.md"


# --- propriétés -------------------------------------------------------------------------

_alphabet = st.sampled_from(
    list("ab./\\%2e\x00\n:~ éé") + ["..", "../", "/", ".md", "link-out.md", "dirlink"]
)


@settings(max_examples=600, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.one_of(st.text(max_size=80), st.lists(_alphabet, max_size=12).map("".join)))
def test_property_inside_vault_or_error(vault, s):
    root_real = Path(os.path.realpath(vault))
    for fn in (
        lambda: safe_resolve(vault, s),
        lambda: safe_resolve(vault, s, must_exist=False),
        lambda: resolve_note(vault, s, EX)[1],
    ):
        try:
            p = fn()
        except PathError:
            continue
        real = Path(os.path.realpath(p))
        assert real == root_real or real.is_relative_to(root_real)
        assert not os.path.islink(p)


@settings(max_examples=300, deadline=None)
@given(st.text(max_size=100))
def test_property_validate_is_nfc_and_clean(s):
    try:
        out = validate_rel(s)
    except InvalidPath:
        return
    assert out == unicodedata.normalize("NFC", out)
    assert ".." not in out.split("/")
    assert not out.startswith("/")
    assert "\x00" not in out and "\\" not in out
