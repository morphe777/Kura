"""Analyse Markdown minimale et pure : titres hors blocs de code, sections, chunks.

Un bloc clôturé (```…``` ou ~~~…~~~, dont les blocs ``d2``) n'est jamais coupé : un titre à
l'intérieur n'en est pas un, et le bloc reste dans la section (avec sa prose).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")

CHUNK_SPLIT_TOKENS = 1500  # au-delà, une section ## est redécoupée par ###


@dataclass(frozen=True)
class Heading:
    line: int  # index de ligne (0-based) dans le texte
    level: int
    text: str


def lines_keepends(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def headings(text: str) -> list[Heading]:
    out: list[Heading] = []
    fence: str | None = None
    for i, line in enumerate(lines_keepends(text)):
        raw = line.rstrip("\r\n")
        m = _FENCE.match(raw)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and raw.strip() == marker:
                fence = None
            continue
        if fence is not None:
            continue
        h = _HEADING.match(raw)
        if h:
            out.append(Heading(i, len(h.group(1)), h.group(2).strip()))
    return out


def h2_titles(text: str) -> list[str]:
    return [h.text for h in headings(text) if h.level == 2]


@dataclass(frozen=True)
class Section:
    heading: Heading
    start: int  # première ligne du contenu (après le titre)
    end: int  # ligne exclue (prochain titre de niveau <= ou fin)


def find_sections(text: str, title: str, level: int = 2) -> list[Section]:
    hs = headings(text)
    n = len(lines_keepends(text))
    out = []
    for idx, h in enumerate(hs):
        if h.level == level and h.text == title:
            end = n
            for h2 in hs[idx + 1 :]:
                if h2.level <= level:
                    end = h2.line
                    break
            out.append(Section(h, h.line + 1, end))
    return out


def section_text(text: str, sec: Section) -> str:
    lines = lines_keepends(text)
    return "".join(lines[sec.heading.line : sec.end])


def _ensure_nl(s: str) -> str:
    return s if s.endswith("\n") or s == "" else s + "\n"


def replace_section_content(text: str, sec: Section, content: str) -> str:
    lines = lines_keepends(text)
    before = "".join(lines[: sec.start])
    after = "".join(lines[sec.end :])
    before = _ensure_nl(before)
    body = _ensure_nl(content.strip("\n"))
    sep = "\n" if after else ""
    return before + "\n" + body + sep + after if body else before + sep + after


def append_to_section(text: str, sec: Section, content: str) -> str:
    lines = lines_keepends(text)
    head = "".join(lines[: sec.end])
    after = "".join(lines[sec.end :])
    head = _ensure_nl(head.rstrip("\n") + "\n") if head.strip() else head
    addition = _ensure_nl(content.strip("\n"))
    sep = "\n" if after else ""
    return head + "\n" + addition + sep + after


def append_section(text: str, title: str, content: str) -> str:
    base = text.rstrip("\n")
    addition = _ensure_nl(content.strip("\n"))
    prefix = base + "\n\n" if base else ""
    return f"{prefix}## {title}\n\n{addition}"


def append_end(text: str, content: str) -> str:
    base = text.rstrip("\n")
    addition = _ensure_nl(content.strip("\n"))
    return (base + "\n\n" if base else "") + addition


# --- chunks --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    heading_path: str
    ord: int
    text: str
    text_hash: str
    token_estimate: int


def estimate_tokens(s: str) -> int:
    return max(1, len(s) // 4) if s.strip() else 0


def chunk_id(path: str, heading_path: str) -> str:
    return hashlib.sha1((path + "\x1f" + heading_path).encode("utf-8")).hexdigest()  # noqa: S324


def _split(lines: list[str], hs: list[Heading], level: int, offset: int) -> list[tuple[str | None, str]]:
    """Découpe ``lines`` aux titres de niveau ``level`` → [(titre ou None, texte sans le titre)]."""
    parts: list[tuple[str | None, list[str]]] = [(None, [])]
    marks = {h.line - offset: h for h in hs if h.level == level and offset <= h.line < offset + len(lines)}
    for i, line in enumerate(lines):
        if i in marks:
            parts.append((marks[i].text, []))
        else:
            parts[-1][1].append(line)
    return [(t, "".join(ls)) for t, ls in parts]


def make_chunks(path: str, body: str, title: str = "") -> list[Chunk]:
    """Découpe par ``##`` ; une section > ~1 500 tokens est redécoupée par ``###``.

    ``heading_path`` : ``""`` pour le préambule, ``"Titre ##"`` ou ``"Titre ## > Titre ###"``.
    Les titres en double reçoivent un suffixe `` [2]``, `` [3]``… pour garder ``chunk_id`` unique
    (et stable tant que l'ordre des doublons ne change pas)."""
    lines = lines_keepends(body)
    hs = headings(body)
    raw: list[tuple[str, str]] = []
    line_no = 0
    for h2_title, text in _split(lines, hs, 2, 0):
        sec_lines = lines_keepends(text)
        start = line_no + (1 if h2_title is not None else 0)
        line_no = start + len(sec_lines)
        hp = h2_title or ""
        if h2_title is not None and estimate_tokens(text) > CHUNK_SPLIT_TOKENS:
            for h3_title, sub in _split(sec_lines, hs, 3, start):
                raw.append((hp if h3_title is None else f"{hp} > {h3_title}", sub))
        else:
            raw.append((hp, text))
    seen: dict[str, int] = {}
    chunks: list[Chunk] = []
    for hp, text in raw:
        if not text.strip() and hp == "":
            continue
        seen[hp] = seen.get(hp, 0) + 1
        hp_u = hp if seen[hp] == 1 else f"{hp} [{seen[hp]}]"
        t = text.strip("\n")
        chunks.append(
            Chunk(
                chunk_id=chunk_id(path, hp_u),
                heading_path=hp_u,
                ord=len(chunks),
                text=t,
                text_hash=hashlib.sha256(t.encode("utf-8")).hexdigest(),
                token_estimate=estimate_tokens(t),
            )
        )
    return chunks


def first_h1(body: str) -> str | None:
    for h in headings(body):
        if h.level == 1:
            return h.text
    return None


# --- liens (E65) ----------------------------------------------------------------------------

_WIKI = re.compile(r"!?\[\[([^\[\]|#^\n]*)(?:[#^][^\[\]|\n]*)?(?:\|[^\[\]\n]*)?\]\]")
_MDLINK = re.compile(r"!?\[[^\]\n]*\]\((?:<([^>\n]+)>|([^)\s]+))(?:\s+\"[^\"\n]*\")?\)")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _prose_lines(text: str) -> list[str]:
    """Lignes hors blocs de code clôturés, code en ligne retiré."""
    out: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)[0] * 3
            if fence is None:
                fence = mark
                continue
            if mark == fence:
                fence = None
                continue
        if fence is None:
            out.append(_INLINE_CODE.sub("", line))
    return out


def extract_links(text: str) -> list[tuple[str, str]]:
    """Liens internes d'une note : ``(cible, type)`` avec type ``wiki`` (``[[Note#titre|alias]]``) ou
    ``md`` (``[texte](dossier/Note.md)``). Les URL externes et les ancres seules sont ignorées."""
    from urllib.parse import unquote

    out: list[tuple[str, str]] = []
    for line in _prose_lines(text):
        for m in _WIKI.finditer(line):
            target = m.group(1).strip().rstrip("\\")  # « [[Note\|alias]] » dans un tableau
            if target:
                out.append((target, "wiki"))
        for m in _MDLINK.finditer(line):
            raw = (m.group(1) or m.group(2) or "").strip()
            if not raw or raw.startswith("#") or _SCHEME.match(raw):
                continue
            target = unquote(raw.split("#", 1)[0]).strip()
            if target:
                out.append((target, "md"))
    return out


def frontmatter_links(value: object) -> list[tuple[str, str]]:
    """``[[liens]]`` des valeurs du front matter (texte, listes, dictionnaires imbriqués)."""
    if isinstance(value, str):
        return [(t, k) for t, k in extract_links(value) if k == "wiki"]
    if isinstance(value, dict):
        return [x for v in value.values() for x in frontmatter_links(v)]
    if isinstance(value, list | tuple):
        return [x for v in value for x in frontmatter_links(v)]
    return []


def rewrite_links(text: str, retarget: Callable[[str, str], str | None]) -> str:
    """``text`` avec les cibles changées par ``retarget(cible, type)`` (``None`` = lien gardé). Ancre,
    alias et le reste du texte sont intacts ; les blocs et le code en ligne ne sont pas touchés (E82)."""
    from urllib.parse import quote, unquote

    def wiki(m: re.Match[str]) -> str:
        raw = m.group(1)
        target = raw.strip().rstrip("\\")
        new = retarget(target, "wiki") if target else None
        if new is None:
            return m.group(0)
        a, b = m.start(1) - m.start(), m.end(1) - m.start()
        return m.group(0)[:a] + raw.replace(target, new, 1) + m.group(0)[b:]

    def mdlink(m: re.Match[str]) -> str:
        g = 1 if m.group(1) else 2
        raw = m.group(g) or ""
        if not raw.strip() or raw.startswith("#") or _SCHEME.match(raw.strip()):
            return m.group(0)
        path, sep, anchor = raw.partition("#")
        new = retarget(unquote(path).strip(), "md")
        if new is None:
            return m.group(0)
        a, b = m.start(g) - m.start(), m.end(g) - m.start()
        return m.group(0)[:a] + quote(new, safe="/") + sep + anchor + m.group(0)[b:]

    out: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        f = _FENCE.match(line)
        if f:
            mark = f.group(1)[0] * 3
            fence = mark if fence is None else (None if mark == fence else fence)
            out.append(line)
            continue
        if fence is None:
            for rx, fn in ((_WIKI, wiki), (_MDLINK, mdlink)):
                code = [c.span() for c in _INLINE_CODE.finditer(line)]

                def outside(
                    m: re.Match[str],
                    fn: Callable[[re.Match[str]], str] = fn,
                    code: list[tuple[int, int]] = code,
                ) -> str:
                    return m.group(0) if any(a <= m.start() < b for a, b in code) else fn(m)

                line = rx.sub(outside, line)
        out.append(line)
    return "".join(out)
