"""Résolution des liens internes (docs/ECARTS.md E65), à la manière d'Obsidian, sur l'index de Kura.

Kura **informe**, il ne **répare** pas (docs/COHERENCE.md) : liens entrants d'une note, liens cassés.
Règles (simples) :
- ``[[Nom]]`` vise la note dont le nom de fichier est ``Nom`` (sans tenir compte de la casse) : un
  déplacement qui garde le nom ne casse pas ce lien.
- ``[[dossier/Nom]]`` et ``[texte](dossier/Nom.md)`` visent un chemin : un déplacement les casse.
  Un lien Markdown est d'abord résolu depuis le dossier de la note, puis depuis la racine.
- Les pièces jointes (``![[image.png]]``, ``.pdf``…) ne sont pas vérifiées : Kura n'indexe que les notes.
- Un lien ne sort pas de sa source.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable

from kura.paths import InvalidPath, split_source

_ATTACHMENT_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def strip_md(t: str) -> str:
    return t[:-3] if t.lower().endswith(".md") else t


def is_attachment(target: str) -> bool:
    last = target.rstrip("/").rsplit("/", 1)[-1]
    return bool(_ATTACHMENT_EXT.search(last)) and not last.lower().endswith(".md")


def target_key(target: str) -> str:
    """Clé de recherche d'une cible : dernier composant, minuscules, sans ``.md``."""
    return strip_md(target.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]).strip().lower()


def by_path(target: str, kind: str) -> bool:
    """Le lien désigne-t-il un CHEMIN (cassé par un déplacement) plutôt qu'un nom ?"""
    return kind == "md" or "/" in target


class Resolver:
    """Index des notes (chemins canoniques) pour résoudre les liens d'une source."""

    def __init__(self, note_paths: Iterable[str]) -> None:
        self.stems: dict[tuple[str, str], list[str]] = {}
        self.locals: dict[tuple[str, str], str] = {}
        for path in note_paths:
            try:
                source, local = split_source(path)
            except InvalidPath:
                continue
            nomd = strip_md(local)
            self.stems.setdefault((source, nomd.rsplit("/", 1)[-1].lower()), []).append(path)
            self.locals[(source, nomd.lower())] = path

    def resolve(self, src: str, target: str, kind: str) -> list[str] | None:
        """Notes visées par un lien de ``src`` : liste (vide = lien cassé) ; ``None`` = non vérifié
        (pièce jointe)."""
        t = target.replace("\\", "/").strip()
        if not t:
            return None
        try:
            source, local_src = split_source(src)
        except InvalidPath:
            return None if is_attachment(t) else []
        nomd = strip_md(t)
        # « Projet 2.0 » ressemble à un fichier joint : une note de ce nom l'emporte.
        if is_attachment(t) and (source, target_key(t)) not in self.stems:
            return None
        if not by_path(t, kind):
            return sorted(self.stems.get((source, nomd.lower()), []))
        candidates: list[str] = []
        if kind == "md" or t.startswith(("./", "../")):
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(local_src), nomd))
            if not rel.startswith(".."):
                hit = self.locals.get((source, rel.lower()))
                if hit:
                    candidates.append(hit)
        if not candidates:
            absolute = nomd.lstrip("/")
            hit = self.locals.get((source, absolute.lower()))
            if hit:
                candidates.append(hit)
        if not candidates and kind == "wiki":
            # Chemin partiel Obsidian : « b/Nom » vise « a/b/Nom ».
            suffix = "/" + nomd.lower().lstrip("/")
            stem = nomd.rsplit("/", 1)[-1].lower()
            candidates = [
                p for p in self.stems.get((source, stem), []) if strip_md(split_source(p)[1]).lower().endswith(suffix)
            ]
        return sorted(candidates)

    def retarget(self, src: str, target: str, kind: str, moved: dict[str, str]) -> tuple[str | None, bool]:
        """Nouvelle cible d'un lien de ``src`` quand les notes ``moved`` (ancien → nouveau chemin) sont
        renommées (E82). Renvoie (cible ou ``None`` si rien à changer, lien ambigu laissé tel quel).
        La forme du lien est gardée : nom seul, chemin partiel, chemin complet ou relatif, avec ou sans ``.md``."""
        found = self.resolve(src, target, kind) or []
        hits = [f for f in found if f in moved]
        if not hits:
            return None, False
        source, old = split_source(hits[0])
        new = split_source(moved[hits[0]])[1]
        ext = ".md" if target.lower().endswith(".md") else ""
        new_nomd, old_stem = strip_md(new), strip_md(old).rsplit("/", 1)[-1]
        new_stem = new_nomd.rsplit("/", 1)[-1]
        if not by_path(target, kind):
            if new_stem == old_stem:
                return None, False
            if len(found) > 1:  # plusieurs notes portent l'ancien nom : on ne devine pas
                return None, True
            others = [p for p in self.stems.get((source, new_stem.lower()), []) if p != hits[0]]
            return (new_nomd if others else new_stem) + ext, False
        if len(found) > 1:
            return None, True
        t = target.replace("\\", "/").strip()
        local_src = split_source(src)[1]
        new_src = split_source(moved.get(src, src))[1]
        if kind == "md" or t.startswith(("./", "../")):
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(local_src), strip_md(t)))
            if rel.lower() == strip_md(old).lower():
                out = posixpath.relpath(new_nomd, posixpath.dirname(new_src) or ".")
                if t.startswith("./") and not out.startswith("."):
                    out = "./" + out
                return _changed(target, out + ext)
        lead = "/" if t.startswith("/") else ""
        parts = strip_md(t).strip("/").count("/") + 1
        return _changed(target, lead + "/".join(new_nomd.split("/")[-parts:]) + ext)


def _changed(target: str, new: str) -> tuple[str | None, bool]:
    return (None if new == target else new), False
