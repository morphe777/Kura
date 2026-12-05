"""Rôles (docs/ECARTS.md E61) : ce qu'un jeton a le droit de faire, catégorie par catégorie.

Règles (simples, à retenir) :
- Un rôle = une matrice **catégorie × droits** (Lecture, Écriture du corps, Métadonnées du front
  matter, Création, Déplacement, Suppression) + des **capacités** (Arborescence : créer des
  sous-dossiers ; Classement : poser le classement). La ligne « Non classée » couvre les notes sans
  catégorie (ou hors catalogue).
- Classement (E70) : lit toutes les catégories, n'a aucun autre droit (rôle et jeton dédiés).
- Un jeton porte **un ou plusieurs rôles** : ses droits sont l'**union** de ses rôles.
- Écriture, Métadonnées, Déplacement et Suppression **impliquent la Lecture** de la même catégorie : elle est
  ajoutée à l'enregistrement (une note invisible n'est jamais touchée).
- Un rôle utilisé par un jeton actif ne se supprime pas.
"""

from __future__ import annotations

import builtins
import json
from dataclasses import dataclass, field
from typing import Any

from kura.categories import CategoryStore
from kura.db import Database
from kura.policy import CAPS, RIGHTS, UNCLASSIFIED, Grant
from kura.util import iso

RIGHT_LABEL = {
    "read": "Lecture",
    "write": "Écriture",
    "meta": "Métadonnées",
    "create": "Création",
    "move": "Déplacement",
    "delete": "Suppression",
}
RIGHT_SHORT = {"read": "L", "write": "É", "meta": "M", "create": "C", "move": "D", "delete": "S"}
CAP_LABEL = {"tree": "Arborescence", "classify": "Classement"}
IMPLIES_READ = frozenset({"write", "meta", "move", "delete"})
CLASSIFIER_ONLY_RULE = (
    "Classement : rôle dédié, sans autre droit que la Lecture (le classifier lit tout et n'écrit que le classement)"
)


class RoleError(ValueError):
    pass


@dataclass
class Role:
    id: int
    name: str
    description: str
    caps: frozenset[str]
    grants: frozenset[Grant] = frozenset()
    tokens: list[str] = field(default_factory=list)

    def rights_of(self, key: str) -> list[str]:
        return [r for r in RIGHTS if (key, r) in self.grants]


def normalize_grants(grants: set[Grant]) -> frozenset[Grant]:
    """Ajoute la Lecture là où Écriture, Déplacement ou Suppression sont donnés."""
    out = set(grants)
    for key, right in grants:
        if right in IMPLIES_READ:
            out.add((key, "read"))
    return frozenset(out)


class RoleStore:
    def __init__(self, db: Database, categories: CategoryStore) -> None:
        self.db = db
        self.categories = categories

    # -- lecture ------------------------------------------------------------------------
    def list(self) -> list[Role]:
        roles = {
            r[0]: Role(int(r[0]), r[1], r[2], frozenset(json.loads(r[3] or "[]")))
            for r in self.db.fetchall("SELECT id, name, description, caps FROM roles ORDER BY name")
        }
        grants: dict[int, set[Grant]] = {}
        for rid, key, right in self.db.fetchall('SELECT role_id, category, "right" FROM role_rights'):
            grants.setdefault(int(rid), set()).add((str(key), str(right)))
        for rid, tname in self.db.fetchall(
            "SELECT tr.role_id, t.name FROM token_roles tr JOIN tokens t ON t.id = tr.token_id "
            "WHERE t.status <> 'revoked' ORDER BY t.name"
        ):
            if rid in roles:
                roles[rid].tokens.append(str(tname))
        for rid, role in roles.items():
            role.grants = frozenset(grants.get(rid, set()))
        return list(roles.values())

    def get(self, role_id: int) -> Role | None:
        for r in self.list():
            if r.id == role_id:
                return r
        return None

    def of_token(self, token_id: str) -> builtins.list[int]:
        return [int(r[0]) for r in self.db.fetchall("SELECT role_id FROM token_roles WHERE token_id=?", (token_id,))]

    def access(self, token_id: str) -> tuple[frozenset[Grant], frozenset[str]]:
        """Droits effectifs d'un jeton : union des droits et des capacités de ses rôles."""
        grants = frozenset(
            (str(k), str(r))
            for k, r in self.db.fetchall(
                'SELECT DISTINCT rr.category, rr."right" FROM token_roles tr '
                "JOIN role_rights rr ON rr.role_id = tr.role_id WHERE tr.token_id = ?",
                (token_id,),
            )
        )
        caps: set[str] = set()
        for (raw,) in self.db.fetchall(
            "SELECT r.caps FROM token_roles tr JOIN roles r ON r.id = tr.role_id WHERE tr.token_id = ?", (token_id,)
        ):
            caps |= {c for c in json.loads(raw or "[]") if c in CAPS}
        return grants, frozenset(caps)

    # -- écriture (admin) ---------------------------------------------------------------
    def _check(self, name: str, description: str, caps: set[str], grants: set[Grant]) -> frozenset[Grant]:
        if not name.strip() or len(name) > 64:
            raise RoleError("nom requis (64 caractères max)")
        if len(description) > 500:
            raise RoleError("description : 500 caractères max")
        bad_caps = caps - set(CAPS)
        if bad_caps:
            raise RoleError(f"capacité inconnue : {', '.join(sorted(bad_caps))}")
        if "classify" in caps and (caps - {"classify"} or any(r != "read" for _k, r in grants)):
            raise RoleError(CLASSIFIER_ONLY_RULE)
        keys = self.categories.keys() | {UNCLASSIFIED}
        for key, right in grants:
            if key not in keys:
                raise RoleError(f"catégorie inconnue : {key}")
            if right not in RIGHTS:
                raise RoleError(f"droit inconnu : {right}")
        return normalize_grants(grants)

    def _write_grants(self, conn: Any, role_id: int, grants: frozenset[Grant]) -> None:
        conn.execute("DELETE FROM role_rights WHERE role_id=?", (role_id,))
        conn.executemany(
            'INSERT INTO role_rights (role_id, category, "right") VALUES (?,?,?)',
            [(role_id, k, r) for k, r in sorted(grants)],
        )

    def create(self, name: str, description: str, caps: set[str], grants: set[Grant]) -> int:
        g = self._check(name, description, caps, grants)
        now = iso()
        with self.db.tx() as conn:
            if conn.execute("SELECT 1 FROM roles WHERE lower(name)=lower(?)", (name.strip(),)).fetchone():
                raise RoleError("un rôle porte déjà ce nom")
            cur = conn.execute(
                "INSERT INTO roles (name, description, caps, created_at, updated_at) VALUES (?,?,?,?,?)",
                (name.strip(), description.strip(), json.dumps(sorted(caps)), now, now),
            )
            rid = int(cur.lastrowid or 0)
            self._write_grants(conn, rid, g)
        return rid

    def update(self, role_id: int, name: str, description: str, caps: set[str], grants: set[Grant]) -> None:
        g = self._check(name, description, caps, grants)
        with self.db.tx() as conn:
            if conn.execute(
                "SELECT 1 FROM roles WHERE lower(name)=lower(?) AND id<>?", (name.strip(), role_id)
            ).fetchone():
                raise RoleError("un rôle porte déjà ce nom")
            cur = conn.execute(
                "UPDATE roles SET name=?, description=?, caps=?, updated_at=? WHERE id=?",
                (name.strip(), description.strip(), json.dumps(sorted(caps)), iso(), role_id),
            )
            if cur.rowcount != 1:
                raise RoleError("rôle introuvable")
            self._write_grants(conn, role_id, g)

    def delete(self, role_id: int) -> None:
        role = self.get(role_id)
        if role is None:
            raise RoleError("rôle introuvable")
        if role.tokens:
            raise RoleError(f"rôle encore porté par {len(role.tokens)} jeton(s) : {', '.join(role.tokens)}")
        with self.db.tx() as conn:
            conn.execute("DELETE FROM token_roles WHERE role_id=?", (role_id,))
            conn.execute("DELETE FROM role_rights WHERE role_id=?", (role_id,))
            conn.execute("DELETE FROM roles WHERE id=?", (role_id,))

    def set_token_roles(self, token_id: str, role_ids: builtins.list[int]) -> None:
        known = {r.id for r in self.list()}
        bad = [r for r in role_ids if r not in known]
        if bad:
            raise RoleError("rôle inconnu")
        with self.db.tx() as conn:
            conn.execute("DELETE FROM token_roles WHERE token_id=?", (token_id,))
            conn.executemany(
                "INSERT INTO token_roles (token_id, role_id) VALUES (?,?)",
                [(token_id, r) for r in sorted(set(role_ids))],
            )
