"""Catalogue des catégories (E50) et catégories de dossiers (E53).

Règles (simples, à retenir) :
- Kura est **propriétaire** de la liste : l'admin la crée et la modifie, les agents la lisent
  (outil ``list_categories``). Seul le classifier (capacité Classement) attribue une catégorie.
- Un **libellé** libre et modifiable (« Sécurité Sensible ») ; un **nom technique** figé, écrit dans
  ``sensitivity:`` (« Security-Sensitive »), comparé sans tenir compte de la casse (E60).
- Les droits viennent des rôles (E61). Le niveau (0 à 4) est seulement visuel.
- Une valeur de ``sensitivity`` hors catalogue compte comme « non classée ».
- Pas de renommage : on crée la nouvelle catégorie, on marque l'ancienne « remplacée par » ;
  l'outil de classement migre les notes ; on supprime l'ancienne quand plus rien ne l'utilise.
- La catégorie d'un dossier est héritée par ses sous-dossiers (sauf s'ils en ont une).
- « Jamais exposée aux IA » (E94) : la catégorie n'existe pas pour les jetons (ni nom, ni notes, ni
  dossiers : un dossier qui la porte cache tout son sous-arbre, quelles que soient les catégories en
  dessous). Aucune catégorie ne peut être « remplacée par » elle.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass
from typing import Any

from kura.db import Database
from kura.paths import InvalidPath, join_source, split_source, validate_rel
from kura.policy import resolve_replacements
from kura.util import iso

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,31}$")


def tech_name(text: str) -> str:
    """Nom technique proposé depuis un libellé (E60) : accents retirés, un mot par segment, chaque mot
    avec une majuscule initiale, séparés par des tirets. « sécurité sensible » → « Securite-Sensible »."""
    ascii_ = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_) if w]
    name = "-".join(w[:1].upper() + w[1:].lower() for w in words)
    return name[:32].rstrip("-")


# Niveaux visuels (E50) : libellé et ton de couleur de l'admin.
LEVELS: tuple[tuple[int, str, str], ...] = (
    (0, "Public", ""),
    (1, "Interne", "ok"),
    (2, "Restreint", "accent"),
    (3, "Confidentiel", "warn"),
    (4, "Critique", "err"),
)
LEVEL_LABEL = {n: label for n, label, _ in LEVELS}
LEVEL_TONE = {n: tone for n, _, tone in LEVELS}


class CategoryError(ValueError):
    pass


@dataclass(frozen=True)
class Category:
    name: str
    label: str
    description: str
    level: int
    replaced_by: str | None
    ai_hidden: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "level": self.level,
            "level_label": LEVEL_LABEL.get(self.level, str(self.level)),
            "replaced_by": self.replaced_by,
        }


# E69 : la description définit la catégorie pour le classifier (ce qui y entre, ce qui n'y entre pas).
DESCRIPTION_MAX = 10_000


def _clean_description(text: str) -> str:
    """Fins de ligne normalisées (un navigateur envoie CRLF) et blancs de bord retirés."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


class CategoryStore:
    """Catalogue en base, avec un cache des noms invalidé à chaque modification."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._names: frozenset[str] | None = None

    # -- lecture ------------------------------------------------------------------------
    def list(self) -> list[Category]:
        rows = self.db.fetchall(
            "SELECT name, label, description, level, replaced_by, ai_hidden FROM categories ORDER BY level, name"
        )
        return [Category(r[0], r[1], r[2], int(r[3]), r[4], bool(r[5])) for r in rows]

    def exposed(self) -> list[Category]:
        """Catégories que les IA peuvent connaître (E94) : toutes sauf celles jamais exposées."""
        return [c for c in self.list() if not c.ai_hidden]

    def hidden_keys(self) -> frozenset[str]:
        """Clés (minuscules) des catégories jamais exposées aux IA (E94)."""
        return frozenset(str(r[0]).lower() for r in self.db.fetchall("SELECT name FROM categories WHERE ai_hidden"))

    def canonical_exposed(self, value: str) -> str | None:
        """Comme :meth:`canonical`, pour un nom donné par une IA : une catégorie jamais exposée y est
        inconnue (E94), avec le même message qu'un nom hors catalogue."""
        canon = self.canonical(value)
        return None if canon is None or canon.lower() in self.hidden_keys() else canon

    def get(self, name: str) -> Category | None:
        for c in self.list():
            if c.name.lower() == name.lower():
                return c
        return None

    def names(self) -> frozenset[str]:
        """Noms canoniques (casse du catalogue)."""
        with self._lock:
            if self._names is None:
                self._names = frozenset(r[0] for r in self.db.fetchall("SELECT name FROM categories"))
            return self._names

    def replacements(self) -> tuple[tuple[str, str], ...]:
        """Catégories remplacées (E70) : ancienne clé → clé qui fait foi (fin de chaîne)."""
        rows = self.db.fetchall("SELECT name, replaced_by FROM categories")
        return resolve_replacements({str(n).lower(): (str(r).lower() if r else None) for n, r in rows})

    def keys(self) -> frozenset[str]:
        """Clés de comparaison (minuscules) : ce que la politique reçoit dans le Scope."""
        return frozenset(n.lower() for n in self.names())

    def canonical(self, value: str) -> str | None:
        """Nom canonique d'une valeur, quelle que soit sa casse ; None si hors catalogue."""
        low = value.lower()
        for n in self.names():
            if n.lower() == low:
                return n
        return None

    def normalize_names(self) -> int:
        """Reprise 0.5 (E60) : noms techniques en « Title-Case » (« security-sensitive » →
        « Security-Sensitive »). Les notes ne sont pas modifiées : la comparaison ignore la casse.
        Idempotent ; renvoie le nombre de catégories renommées."""
        changed = 0
        with self.db.tx() as conn:
            for (name,) in conn.execute("SELECT name FROM categories").fetchall():
                new = tech_name(name)
                if new == name or new.lower() != name.lower() or not NAME_RE.match(new):
                    continue
                conn.execute("UPDATE categories SET name=? WHERE name=?", (new, name))
                conn.execute("UPDATE categories SET replaced_by=? WHERE replaced_by=?", (new, name))
                conn.execute("UPDATE folder_categories SET category=? WHERE category=?", (new, name))
                changed += 1
        self._invalidate()
        return changed

    def _invalidate(self) -> None:
        with self._lock:
            self._names = None

    def usage(self) -> dict[str, dict[str, int]]:
        """Nombre de notes, de rôles et de dossiers par catégorie (clé : nom canonique)."""
        by_key = {c.lower(): c for c in self.names()}
        out: dict[str, dict[str, int]] = {c: {"notes": 0, "roles": 0, "folders": 0} for c in self.names()}
        for key, n in self.db.fetchall(
            "SELECT lower(sensitivity), COUNT(*) FROM notes WHERE sensitivity IS NOT NULL AND parse_error IS NULL "
            "GROUP BY lower(sensitivity)"
        ):
            if key in by_key:
                out[by_key[key]]["notes"] = int(n)
        for key, n in self.db.fetchall("SELECT category, COUNT(DISTINCT role_id) FROM role_rights GROUP BY category"):
            if key in by_key:
                out[by_key[key]]["roles"] = int(n)
        for name, n in self.db.fetchall("SELECT lower(category), COUNT(*) FROM folder_categories GROUP BY 1"):
            if name in by_key:
                out[by_key[name]]["folders"] = int(n)
        return out

    # -- écriture (admin) ---------------------------------------------------------------
    def _check(self, label: str, description: str, level: int, replaced_by: str | None, name: str) -> None:
        if not label.strip() or len(label) > 64:
            raise CategoryError("libellé requis (64 caractères max)")
        if len(description) > DESCRIPTION_MAX:
            raise CategoryError(f"description : {DESCRIPTION_MAX} caractères max")
        if level not in LEVEL_LABEL:
            raise CategoryError("niveau : 0 à 4")
        if replaced_by is not None:
            if replaced_by.lower() == name.lower():
                raise CategoryError("une catégorie ne peut pas se remplacer elle-même")
            if self.canonical(replaced_by) is None:
                raise CategoryError("« remplacée par » doit viser une catégorie existante")
            if replaced_by.lower() in self.hidden_keys():
                raise CategoryError("« remplacée par » ne peut pas viser une catégorie jamais exposée aux IA")

    def create(self, name: str, label: str, description: str = "", level: int = 1, ai_hidden: bool = False) -> str:
        """Crée une catégorie ; ``name`` vide = nom technique dérivé du libellé. Renvoie le nom."""
        name = name.strip() or tech_name(label)
        if not NAME_RE.match(name):
            raise CategoryError(
                "nom technique invalide : lettres sans accent, chiffres et tirets, 2 à 32 caractères, "
                "commence par une lettre"
            )
        if self.canonical(name) is not None:
            raise CategoryError("cette catégorie existe déjà")
        description = _clean_description(description)
        self._check(label, description, level, None, name)
        now = iso()
        self.db.execute(
            "INSERT INTO categories (name, label, description, level, ai_hidden, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (name, label.strip(), description, level, int(ai_hidden), now, now),
        )
        self._invalidate()
        return name

    def update(
        self,
        name: str,
        label: str,
        description: str,
        level: int,
        replaced_by: str | None,
        ai_hidden: bool | None = None,
    ) -> None:
        """Le libellé, la description, le niveau, « remplacée par » et « jamais exposée aux IA » changent ;
        le nom technique, jamais. ``ai_hidden`` None : inchangé."""
        found = self.canonical(name)
        if found is None:
            raise CategoryError("catégorie inconnue")
        name = found
        description = _clean_description(description)
        self._check(label, description, level, replaced_by, name)
        if replaced_by is not None:
            replaced_by = self.canonical(replaced_by)
        if ai_hidden and self.db.scalar("SELECT 1 FROM categories WHERE replaced_by = ?", (name,)):
            raise CategoryError("une catégorie est « remplacée par » celle-ci : elle ne peut pas être cachée aux IA")
        hidden = (
            int(ai_hidden)
            if ai_hidden is not None
            else int(bool(self.db.scalar("SELECT ai_hidden FROM categories WHERE name = ?", (name,))))
        )
        self.db.execute(
            "UPDATE categories SET label=?, description=?, level=?, replaced_by=?, ai_hidden=?, updated_at=? "
            "WHERE name=?",
            (label.strip(), description, level, replaced_by, hidden, iso(), name),
        )
        self._invalidate()

    def delete(self, name: str) -> None:
        """Refusée tant qu'une note, un rôle, un dossier ou une autre catégorie l'utilise."""
        found = self.canonical(name)
        if found is None:
            raise CategoryError("catégorie inconnue")
        name = found
        u = self.usage().get(name, {})
        used = [
            f"{u[k]} {lbl}"
            for k, lbl in (("notes", "note(s)"), ("roles", "rôle(s)"), ("folders", "dossier(s)"))
            if u.get(k)
        ]
        if self.db.scalar("SELECT 1 FROM categories WHERE replaced_by = ?", (name,)):
            used.append("une catégorie qu'elle remplace")
        if used:
            raise CategoryError(f"catégorie encore utilisée : {', '.join(used)}")
        self.db.execute("DELETE FROM categories WHERE name = ?", (name,))
        self._invalidate()


# -- catégories de dossiers ---------------------------------------------------------------


def normalize_folder(raw: str) -> str:
    """Chemin canonique d'un dossier ('a/b' ou 'docs:a/b'), sans '/' final. Lève CategoryError."""
    s = raw.strip().rstrip("/")
    try:
        source, local = split_source(s)
        local = validate_rel(local)
    except InvalidPath as e:
        raise CategoryError(f"dossier invalide : {e.reason}") from None
    return join_source(source, local)


def parent_of(folder: str) -> str | None:
    """'a/b' → 'a' ; 'docs:a/b' → 'docs:a' ; 'a' et 'docs:a' → None."""
    if "/" not in folder:
        return None
    return folder.rsplit("/", 1)[0]


def folder_of(note_path: str) -> str:
    """Dossier d'une note ('' pour la racine du vault, 'docs:' pour la racine d'une source)."""
    if "/" in note_path:
        return note_path.rsplit("/", 1)[0]
    return note_path.split(":", 1)[0] + ":" if ":" in note_path else ""


def effective(folder: str, assigned: dict[str, str]) -> tuple[str | None, str | None]:
    """Catégorie effective d'un dossier et dossier qui la porte (lui-même ou l'ancêtre le plus proche)."""
    cur: str | None = folder
    while cur:
        if cur in assigned:
            return assigned[cur], cur
        cur = parent_of(cur)
    return None, None


class FolderStore:
    def __init__(self, db: Database, categories: CategoryStore) -> None:
        self.db = db
        self.categories = categories

    def assigned(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self.db.fetchall("SELECT path, category FROM folder_categories")}

    def hidden_dirs(self) -> tuple[str, ...]:
        """Dossiers qui portent une catégorie jamais exposée aux IA (E94) : tout leur sous-arbre est caché."""
        rows = self.db.fetchall(
            "SELECT f.path FROM folder_categories f JOIN categories c ON lower(c.name) = lower(f.category) "
            "WHERE c.ai_hidden ORDER BY f.path"
        )
        return tuple(str(r[0]) for r in rows)

    def rename(self, old: str, new: str) -> None:
        """Un dossier renommé garde sa catégorie et celles de ses sous-dossiers (E82)."""
        moves = [(p, new + p[len(old) :]) for p in self.assigned() if p == old or p.startswith(old + "/")]
        with self.db.tx() as conn:
            for _src, dst in moves:
                conn.execute("DELETE FROM folder_categories WHERE path = ?", (dst,))
            for src, dst in moves:
                conn.execute("UPDATE folder_categories SET path = ?, updated_at = ? WHERE path = ?", (dst, iso(), src))

    def set_many(self, values: dict[str, str | None]) -> int:
        """Pose (ou retire, valeur vide) la catégorie de dossiers. Renvoie le nombre de changements."""
        current = self.assigned()
        changes = 0
        now = iso()
        with self.db.tx() as conn:
            for raw, cat in values.items():
                path = normalize_folder(raw)
                if cat:
                    canon = self.categories.canonical(cat)
                    if canon is None:
                        raise CategoryError(f"catégorie inconnue : {cat}")
                    cat = canon
                    if current.get(path) != cat:
                        conn.execute(
                            "INSERT INTO folder_categories (path, category, updated_at) VALUES (?,?,?) "
                            "ON CONFLICT(path) "
                            "DO UPDATE SET category=excluded.category, updated_at=excluded.updated_at",
                            (path, cat, now),
                        )
                        changes += 1
                elif path in current:
                    conn.execute("DELETE FROM folder_categories WHERE path = ?", (path,))
                    changes += 1
        return changes
