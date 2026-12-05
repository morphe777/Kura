"""Front matter YAML : lecture sûre (``yaml.safe_load``) et écriture round-trip (``ruamel.yaml``).

L'écriture préserve l'ordre des clés, les clés inconnues, les commentaires et le style des
listes ; le corps de la note n'est jamais réécrit par ce module.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
from dataclasses import dataclass
from typing import Any

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

_FM_RE = re.compile(
    r"\A(?P<open>---[ \t]*\r?\n)(?P<yaml>.*?)(?P<close>(?:(?<=\n)|\A)(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z))",
    re.DOTALL,
)


@dataclass
class ParsedNote:
    has_frontmatter: bool
    frontmatter: dict[str, Any] | None  # None si invalide ; {} si absent (E70)
    error: str | None
    fm_block: str  # texte exact du bloc (délimiteurs compris), "" si absent
    fm_yaml: str  # YAML brut entre les délimiteurs
    body: str

    @property
    def ok(self) -> bool:
        return self.frontmatter is not None and self.error is None


def split(text: str) -> tuple[str, str, str]:
    """(bloc complet, yaml interne, corps). Bloc vide si pas de front matter."""
    if text.startswith("﻿"):
        text = text[1:]
    m = _FM_RE.match(text)
    if not m:
        return "", "", text
    return m.group(0), m.group("yaml"), text[m.end() :]


def parse(text: str) -> ParsedNote:
    if text.startswith("﻿"):
        text = text[1:]
    if not text.startswith("---"):
        # Pas de front matter (note écrite à la main dans Obsidian) : équivaut à un front matter vide,
        # donc « non classée » (E70). Kura le crée à la première écriture.
        return ParsedNote(False, {}, None, "", "", text)
    block, inner, body = split(text)
    if not block:
        return ParsedNote(True, None, "front matter non fermé", "", "", text)
    try:
        data = yaml.safe_load(inner) if inner.strip() else {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (ligne {mark.line + 2})" if mark is not None else ""
        return ParsedNote(True, None, f"YAML invalide{where}", block, inner, body)
    if not isinstance(data, dict):
        return ParsedNote(True, None, "front matter n'est pas un dictionnaire", block, inner, body)
    if not all(isinstance(k, str) for k in data):
        return ParsedNote(True, None, "clés non textuelles", block, inner, body)
    return ParsedNote(True, data, None, block, inner, body)


def jsonable(value: Any) -> Any:
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    if isinstance(value, bytes):
        return "<binary>"
    return value


def content_hash(frontmatter: dict[str, Any], body: str) -> str:
    """Empreinte du contenu pour le classifier (E70) : SHA-256 du front matter SANS les clés ``kura_*``,
    normalisé (JSON trié), puis du corps. Poser le classement ne la change donc pas ; toute autre
    modification (corps, clé libre, dates) la change."""
    kept = {k: v for k, v in frontmatter.items() if not str(k).lower().startswith("kura_")}
    canon = json.dumps(jsonable(kept), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    h = hashlib.sha256(canon.encode("utf-8"))
    h.update(b"\n\x00\n")
    h.update(body.encode("utf-8"))
    return h.hexdigest()


def _rt_yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _newline_of(block: str) -> str:
    return "\r\n" if "\r\n" in block else "\n"


def _rt_value(old: Any, new: Any) -> Any:
    if isinstance(new, list):
        seq = CommentedSeq(new)
        if (isinstance(old, CommentedSeq) and old.fa.flow_style()) or not isinstance(old, CommentedSeq):
            seq.fa.set_flow_style()
        return seq
    return new


def update_text(text: str, updates: dict[str, Any], remove: tuple[str, ...] = ()) -> str:
    """Renvoie ``text`` avec les clés ``updates`` posées dans le front matter (round-trip).

    ``remove`` : clés retirées. Sans front matter, le bloc est créé (E70). Lève ``ValueError`` si le
    front matter est invalide (une note invisible n'est de toute façon jamais modifiable)."""
    parsed = parse(text)
    if not parsed.ok:
        raise ValueError("front matter invalide")
    y = _rt_yaml()
    data = y.load(parsed.fm_yaml) if parsed.fm_yaml.strip() else CommentedMap()
    if data is None:
        data = CommentedMap()
    if not isinstance(data, CommentedMap):
        raise ValueError("front matter n'est pas un dictionnaire")
    for k in remove:
        data.pop(k, None)
    for k, v in updates.items():
        data[k] = _rt_value(data.get(k), v)
    buf = io.StringIO()
    y.dump(data, buf)
    nl = _newline_of(parsed.fm_block)
    inner = buf.getvalue()
    if nl == "\r\n":
        inner = inner.replace("\r\n", "\n").replace("\n", "\r\n")
    new_block = f"---{nl}{inner}---{nl}"
    result = new_block + parsed.body
    # Garde-fou : la relecture sûre doit redonner exactement les valeurs posées.
    check = parse(result)
    if not check.ok or check.frontmatter is None:
        raise ValueError("sérialisation du front matter invalide")
    for k, v in updates.items():
        if jsonable(check.frontmatter.get(k)) != jsonable(v):
            raise ValueError(f"sérialisation incohérente pour {k}")
    if any(k in check.frontmatter for k in remove if k not in updates):
        raise ValueError("clé non retirée")
    return result


def replace_body(text: str, new_body: str) -> str:
    parsed = parse(text)
    if not parsed.ok:
        raise ValueError("front matter absent ou invalide")
    return parsed.fm_block + new_body


def render_new(fields: dict[str, Any], body: str) -> str:
    """Nouvelle note : front matter dans l'ordre donné + corps."""
    y = _rt_yaml()
    data = CommentedMap()
    for k, v in fields.items():
        data[k] = _rt_value(None, v)
    buf = io.StringIO()
    y.dump(data, buf)
    if body and not body.startswith("\n"):
        body = "\n" + body
    if body and not body.endswith("\n"):
        body += "\n"
    return f"---\n{buf.getvalue()}---\n{body}"
