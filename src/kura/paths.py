"""Garde de chemin unique (docs/specs/02 « Garde de chemin »).

Toute entrée ``path`` venant d'un agent passe par :func:`validate_rel` (syntaxe, sans I/O) puis
:func:`safe_resolve` (parcours du disque composant par composant, ``lstat`` sur chacun).

Deux familles d'erreurs :
- :class:`InvalidPath` (code ``invalid_path``) : refus décidé **sans regarder le disque**
  (mal formé, exclusion globale, extension ≠ ``.md``). Ne révèle donc rien sur l'existence.
- :class:`PathNotFound` (code ``not_found``) : refus qui dépend du disque (absent, symlink,
  casse différente, type de fichier inattendu). Indiscernable d'une note invisible.

Sources : le vault principal (source ``vault``) garde des chemins nus (``Projets/x.md``) ; une
source annexe préfixe son nom (``docs:guides/x.md``). Le premier composant d'un chemin ne peut
donc contenir ``:`` que pour désigner une source (cf. :func:`split_source`).

Normalisation : NFC des deux côtés (APFS conserve souvent des noms NFD). Le chemin canonique
d'une note est le NFC des noms **réels** des entrées de répertoire ; la correspondance de casse est
exacte, même sur un système de fichiers insensible à la casse (sinon ``finance/x.md`` pourrait
contourner un ``path_deny`` écrit ``Finance/**``).
"""

from __future__ import annotations

import functools
import os
import re
import stat
import unicodedata
from collections.abc import Iterable
from pathlib import Path

MAX_PATH_LEN = 512
NOTE_SUFFIX = ".md"

_PCT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
# Caractères refusés dans un nom de fichier ou de dossier créé par Kura (Obsidian, Windows, liens).
BAD_NAME_RE = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f\x7f]')
_DRIVE = re.compile(r"^[A-Za-z]:")
# Caractères de formatage bidirectionnels / séparateurs de ligne Unicode : refusés.
_FORBIDDEN_FORMAT = frozenset("  ‪‫‬‭‮⁦⁧⁨⁩‎‏﻿")


PRIMARY_SOURCE = "vault"
SOURCE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


class PathError(Exception):
    code = "invalid_path"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidPath(PathError):
    code = "invalid_path"


class PathNotFound(PathError):
    code = "not_found"


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _check_chars(path: str) -> None:
    for ch in path:
        if ch == "\x00":
            raise InvalidPath("octet nul")
        if unicodedata.category(ch) == "Cc" or ch in _FORBIDDEN_FORMAT:
            raise InvalidPath("caractère de contrôle")
        if unicodedata.category(ch) == "Cs":
            raise InvalidPath("caractère invalide")


def validate_rel(path: object, *, allow_empty: bool = False) -> str:
    """Valide la syntaxe d'un chemin relatif au vault et renvoie sa forme NFC.

    Refuse : non-chaîne, vide (sauf ``allow_empty``), > 512 caractères, octet nul, caractères de
    contrôle, ``\\``, chemin absolu (``/x``, ``C:``), séquences ``%xx`` (aucun décodage URL n'est
    fait nulle part : on refuse l'ambiguïté), composants vides, ``.`` ou ``..``.
    """
    if not isinstance(path, str):
        raise InvalidPath("chemin non textuel")
    if path == "":
        if allow_empty:
            return ""
        raise InvalidPath("chemin vide")
    if len(path) > MAX_PATH_LEN:
        raise InvalidPath("chemin trop long")
    _check_chars(path)
    if "\\" in path:
        raise InvalidPath("antislash interdit")
    p = nfc(path)
    if len(p) > MAX_PATH_LEN:
        raise InvalidPath("chemin trop long")
    if p.startswith("/") or p.startswith("~") or _DRIVE.match(p):
        raise InvalidPath("chemin absolu interdit")
    if _PCT_ESCAPE.search(p):
        raise InvalidPath("séquence d'échappement interdite")
    for part in p.split("/"):
        if part in ("", ".", ".."):
            raise InvalidPath("composant de chemin invalide")
    return p


# --- sources -----------------------------------------------------------------------------


def split_source(path: object) -> tuple[str, str]:
    """``docs:a/b.md`` → (``docs``, ``a/b.md``) ; ``a/b.md`` → (``vault``, ``a/b.md``).

    Le reste n'est PAS validé ici (il peut être vide : racine de la source). ``vault:x`` est
    accepté et équivaut à ``x``. Un ``:`` dans le premier composant hors préfixe de source
    valide est refusé (ambigu)."""
    if not isinstance(path, str):
        raise InvalidPath("chemin non textuel")
    first = path.split("/", 1)[0]
    if ":" not in first:
        return PRIMARY_SOURCE, path
    name, rest = path.split(":", 1)
    if not SOURCE_NAME_RE.match(name):
        raise InvalidPath("préfixe de source invalide")
    return name, rest


def join_source(source: str, rel: str) -> str:
    """Chemin canonique : nu pour le vault principal, ``source:rel`` sinon."""
    return rel if source == PRIMARY_SOURCE else f"{source}:{rel}"


def source_patterns(source: str, patterns: Iterable[str]) -> tuple[str, ...]:
    """Globs qui visent ``source``, préfixe retiré (un glob sans préfixe vise le vault principal).
    Un glob au préfixe invalide est ignoré (il ne vise aucune source)."""
    out = []
    for pat in patterns:
        try:
            src, rest = split_source(pat.strip())
        except InvalidPath:
            continue
        if src == source:
            out.append(rest if rest else "**")
    return tuple(out)


# --- globs -------------------------------------------------------------------------------


@functools.lru_cache(maxsize=1024)
def _glob_regex(pattern: str, ignore_case: bool) -> re.Pattern[str]:
    pat = nfc(pattern.strip())
    while pat.startswith("./"):
        pat = pat[2:]
    pat = pat.lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    elif not any(c in pat for c in "*?[") and not pat.lower().endswith(NOTE_SUFFIX):
        # « Dossier » sans joker : le dossier lui-même et tout son contenu.
        pat += "/**"
    i, out = 0, []
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.compile("^" + "".join(out) + "$", flags)


def glob_match(path: str, pattern: str, *, ignore_case: bool = False) -> bool:
    """Glob relatif au vault : ``*`` = dans un segment, ``**`` = n'importe quelle profondeur,
    ``?`` = un caractère. ``dossier/`` ou ``dossier`` (sans joker ni ``.md``) = tout le dossier."""
    if not pattern or not pattern.strip():
        return False
    return _glob_regex(pattern, ignore_case).match(nfc(path)) is not None


def glob_any(path: str, patterns: Iterable[str], *, ignore_case: bool = False) -> bool:
    return any(glob_match(path, p, ignore_case=ignore_case) for p in patterns)


# --- exclusions --------------------------------------------------------------------------


def is_hidden_or_placeholder(rel: str) -> bool:
    parts = rel.split("/")
    return any(p.startswith(".") for p in parts) or rel.lower().endswith(".icloud")


def excluded_reason(rel: str, excludes: Iterable[str]) -> str | None:
    """Raison d'exclusion d'un chemin de NOTE (sans I/O), ou None.

    Les exclusions sont comparées sans tenir compte de la casse (plus conservateur)."""
    if is_hidden_or_placeholder(rel):
        return "fichier caché ou placeholder iCloud"
    if not rel.lower().endswith(NOTE_SUFFIX) or rel.endswith("/" + NOTE_SUFFIX) or rel == NOTE_SUFFIX:
        return "extension différente de .md"
    if glob_any(rel, excludes, ignore_case=True):
        return "exclusion globale"
    return None


def dir_excluded(rel_dir: str, excludes: Iterable[str]) -> bool:
    """Vrai si un DOSSIER est exclu (tout ce qu'il contient l'est)."""
    if rel_dir == "":
        return False
    if any(p.startswith(".") for p in rel_dir.split("/")):
        return True
    probe = rel_dir + "/\x00probe.md"
    return glob_any(probe, excludes, ignore_case=True)


def check_note_path(path: object, excludes: Iterable[str]) -> str:
    """Syntaxe + exclusions pour un chemin de note. Renvoie le chemin NFC canonique."""
    rel = validate_rel(path)
    reason = excluded_reason(rel, excludes)
    if reason:
        raise InvalidPath(reason)
    return rel


# --- résolution sur disque ---------------------------------------------------------------


def _find_entry(dir_path: Path, name_nfc: str) -> str:
    """Nom réel de l'entrée de ``dir_path`` dont le NFC vaut exactement ``name_nfc``."""
    try:
        os.lstat(dir_path / name_nfc)
        direct = True
    except FileNotFoundError:
        direct = False
    except OSError as e:
        raise PathNotFound("inaccessible") from e
    try:
        entries = os.listdir(dir_path)
    except OSError as e:
        raise PathNotFound("inaccessible") from e
    if direct and name_nfc in entries:
        return name_nfc
    matches = [e for e in entries if nfc(e) == name_nfc]
    if len(matches) == 1:
        return matches[0]
    raise PathNotFound("absent")


def safe_resolve(
    root: Path,
    rel: str,
    *,
    must_exist: bool = True,
    expect: str = "file",
) -> Path:
    """Résout ``rel`` (déjà validé par :func:`validate_rel`) sous ``root``.

    - parcours composant par composant, ``lstat`` sur chacun : tout symlink → ``not_found`` ;
    - noms comparés en NFC, casse exacte ;
    - vérification finale ``realpath(candidat)`` ⊂ ``realpath(root)``.

    ``must_exist=False`` : le dernier composant peut être absent (création) ; ses parents
    doivent exister et être de vrais dossiers.
    ``expect`` : ``"file"`` ou ``"dir"`` pour le dernier composant s'il existe.
    """
    rel = validate_rel(rel)
    root_real = Path(os.path.realpath(root))
    current = root_real
    parts = rel.split("/")
    for idx, part in enumerate(parts):
        last = idx == len(parts) - 1
        try:
            actual = _find_entry(current, part)
        except PathNotFound:
            if last and not must_exist:
                current = current / part
                break
            raise
        candidate = current / actual
        try:
            st = os.lstat(candidate)
        except OSError as e:
            raise PathNotFound("absent") from e
        if stat.S_ISLNK(st.st_mode):
            raise PathNotFound("lien symbolique")
        if not last and not stat.S_ISDIR(st.st_mode):
            raise PathNotFound("pas un dossier")
        if last:
            if expect == "file" and not stat.S_ISREG(st.st_mode):
                raise PathNotFound("pas un fichier")
            if expect == "dir" and not stat.S_ISDIR(st.st_mode):
                raise PathNotFound("pas un dossier")
        current = candidate
    real = Path(os.path.realpath(current))
    if real != root_real and not real.is_relative_to(root_real):
        raise PathNotFound("hors du vault")
    return current


def resolve_note(root: Path, path: object, excludes: Iterable[str]) -> tuple[str, Path]:
    """Chemin de note existant : (chemin canonique NFC, chemin disque)."""
    rel = check_note_path(path, excludes)
    disk = safe_resolve(root, rel, must_exist=True, expect="file")
    return rel, disk


def to_rel(root: Path, disk_path: Path) -> str:
    """Chemin disque → chemin relatif canonique (NFC, ``/``)."""
    r = Path(os.path.relpath(disk_path, root))
    return nfc(r.as_posix())
