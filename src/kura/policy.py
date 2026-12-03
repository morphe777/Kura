"""Moteur de politique : SEULE source de vérité des décisions de visibilité et d'écriture.

Module PUR : aucune I/O. Utilisé par les outils MCP, par la fonction SQL ``kura_visible``
(filtrage DANS les requêtes de recherche et de liste) et par l'admin (aperçu de visibilité,
« tester un chemin »). Toute décision renvoie un :class:`Decision` dont ``reason`` explique le
refus à l'ADMIN ; l'agent ne reçoit que le ``code`` (``not_found`` pour tout ce qui est invisible).
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from kura.paths import PRIMARY_SOURCE, InvalidPath, excluded_reason, glob_any, source_patterns, split_source


class Sensitivity(StrEnum):
    """Catégories du contenu initial du catalogue (migration 0003). La liste effective est le
    catalogue en base (:mod:`kura.categories`, E50) : la politique ne connaît que le jeton."""

    TECHNICAL = "technical"
    SECURITY_SENSITIVE = "security-sensitive"
    PERSONAL = "personal"
    FINANCE = "finance"
    HEALTH = "health"


SENSITIVITIES: Final[tuple[str, ...]] = tuple(s.value for s in Sensitivity)

PROTECTED_FIELDS: Final[frozenset[str]] = frozenset(
    {"id", "sensitivity", "agent_edit", "created", "updated", "updated_by"}
)
EDITABLE_FIELDS: Final[frozenset[str]] = frozenset({"title", "type", "projects", "domain", "status", "tags"})
# « + summary si présent » (docs/specs/03) : modifiable seulement si la clé existe déjà.
CONDITIONAL_FIELDS: Final[frozenset[str]] = frozenset({"summary"})
NOTE_TYPES: Final[tuple[str, ...]] = ("note", "decision", "diagram", "journal")
DOMAINS: Final[tuple[str, ...]] = ("tech", "securite", "perso", "finance", "sante", "admin")

ALWAYS_TOOLS: Final[frozenset[str]] = frozenset({"whoami", "get_guide", "list_categories", "list_folders"})
READ_TOOLS: Final[frozenset[str]] = frozenset({"search_notes", "list_notes", "read_note", "flag_conflict"})
WRITE_TOOLS: Final[frozenset[str]] = frozenset({"edit_note", "replace_section", "append_to_note", "update_frontmatter"})
CREATE_TOOLS: Final[frozenset[str]] = frozenset({"create_note"})
ALL_TOOLS: Final[frozenset[str]] = ALWAYS_TOOLS | READ_TOOLS | WRITE_TOOLS | CREATE_TOOLS


class Code(StrEnum):
    OK = "ok"
    NOT_FOUND = "not_found"
    INVALID_PATH = "invalid_path"
    FORBIDDEN = "forbidden"
    INVALID_ARGUMENT = "invalid_argument"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: Code
    reason: str

    @staticmethod
    def ok(reason: str = "autorisé") -> Decision:
        return Decision(True, Code.OK, reason)

    @staticmethod
    def deny(code: Code, reason: str) -> Decision:
        return Decision(False, code, reason)


@dataclass(frozen=True)
class Scope:
    """Droits d'un jeton (paire agent + LLM)."""

    sensitivities: frozenset[str] = frozenset({Sensitivity.TECHNICAL.value})
    path_allow: tuple[str, ...] = ()
    path_deny: tuple[str, ...] = ()
    projects_allow: frozenset[str] | None = None
    can_read: bool = True
    can_write: bool = False
    can_create: bool = False
    exclude: tuple[str, ...] = field(default=())
    # Sources visibles (deny by default : une source annexe n'est visible que si elle est listée).
    sources: frozenset[str] = frozenset({PRIMARY_SOURCE})

    def to_json(self) -> str:
        return json.dumps(
            {
                "s": sorted(self.sensitivities),
                "a": list(self.path_allow),
                "d": list(self.path_deny),
                "p": None if self.projects_allow is None else sorted(self.projects_allow),
                "r": self.can_read,
                "w": self.can_write,
                "c": self.can_create,
                "x": list(self.exclude),
                "src": sorted(self.sources),
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @staticmethod
    def from_json(raw: str) -> Scope:
        return _scope_from_json(raw)


@functools.lru_cache(maxsize=256)
def _scope_from_json(raw: str) -> Scope:
    d = json.loads(raw)
    return Scope(
        sensitivities=frozenset(str(x) for x in d["s"]),
        path_allow=tuple(str(x) for x in d["a"]),
        path_deny=tuple(str(x) for x in d["d"]),
        projects_allow=None if d["p"] is None else frozenset(str(x) for x in d["p"]),
        can_read=bool(d["r"]),
        can_write=bool(d["w"]),
        can_create=bool(d["c"]),
        exclude=tuple(str(x) for x in d["x"]),
        sources=frozenset(str(x) for x in d.get("src", [PRIMARY_SOURCE])),
    )


@dataclass(frozen=True)
class NoteFacts:
    """Ce que la politique sait d'une note (issu du front matter parsé avec yaml.safe_load).

    ``frontmatter_ok`` est faux si le front matter est absent, illisible ou n'est pas un mapping.
    Les autres champs portent les valeurs BRUTES (types non garantis) : la politique valide."""

    path: str
    frontmatter_ok: bool
    sensitivity: object = None
    projects: object = None
    agent_edit: object = True
    parse_error: str | None = None


def normalize_projects(value: object) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value.strip()}) if value.strip() else frozenset()
    if isinstance(value, list | tuple):
        return frozenset(str(v).strip() for v in value if isinstance(v, str | int) and str(v).strip())
    return frozenset()


CATEGORY_RE: Final = re.compile(r"^[a-z][a-z0-9-]{1,31}$")


def valid_sensitivity(value: object) -> str | None:
    """Forme d'une catégorie (E50). L'appartenance au catalogue est garantie par le jeton :
    ses catégories sont validées contre le catalogue, et une catégorie utilisée ne se supprime pas."""
    if isinstance(value, str) and CATEGORY_RE.match(value):
        return value
    return None


def is_agent_editable(value: object) -> bool:
    """``agent_edit`` absent ou ``true`` → modifiable. Toute autre valeur (``false``, ``"non"``,
    ``0``…) → gel : en cas de doute on gèle (plus strict que « ≠ false », cf. ECARTS)."""
    return value is True


def path_in_scope(scope: Scope, path: str) -> Decision:
    """Source autorisée, exclusions (sur le chemin dans la source), puis ``path_allow`` /
    ``path_deny`` : seuls les globs qui visent la source de la note comptent (un glob sans
    préfixe vise le vault principal ; ``docs:**`` vise la source ``docs``)."""
    try:
        source, rel = split_source(path)
    except InvalidPath:
        return Decision.deny(Code.NOT_FOUND, "invisible : préfixe de source invalide")
    if source not in scope.sources:
        return Decision.deny(Code.NOT_FOUND, f"invisible : source {source!r} non autorisée pour ce jeton")
    reason = excluded_reason(rel, scope.exclude)
    if reason:
        return Decision.deny(Code.NOT_FOUND, f"invisible : {reason}")
    allow = source_patterns(source, scope.path_allow)
    if allow and not glob_any(rel, allow):
        return Decision.deny(Code.NOT_FOUND, "invisible : chemin hors de path_allow")
    deny = source_patterns(source, scope.path_deny)
    if deny and glob_any(rel, deny, ignore_case=True):
        return Decision.deny(Code.NOT_FOUND, "invisible : chemin dans path_deny")
    return Decision.ok()


def visibility(scope: Scope, note: NoteFacts) -> Decision:
    """Visible si et seulement si (docs/specs/01) : .md hors exclusions, front matter parsable,
    ``sensitivity`` valide ET autorisée, chemin autorisé, ``projects_allow`` satisfait.
    Le droit ``can_read`` est aussi exigé : sans lui, rien n'est visible."""
    if not scope.can_read:
        return Decision.deny(Code.NOT_FOUND, "invisible : le jeton n'a pas le droit de lecture")
    p = path_in_scope(scope, note.path)
    if not p.allowed:
        return p
    if not note.frontmatter_ok:
        detail = f" ({note.parse_error})" if note.parse_error else ""
        return Decision.deny(Code.NOT_FOUND, f"invisible : front matter absent ou invalide{detail}")
    sens = valid_sensitivity(note.sensitivity)
    if sens is None:
        if note.sensitivity is None:
            return Decision.deny(Code.NOT_FOUND, "invisible : sensitivity absente (deny by default)")
        return Decision.deny(Code.NOT_FOUND, f"invisible : sensitivity={note.sensitivity!r} hors catalogue")
    if sens not in scope.sensitivities:
        return Decision.deny(Code.NOT_FOUND, f"invisible : sensitivity={sens} non autorisée")
    if scope.projects_allow is not None:
        projects = normalize_projects(note.projects)
        if not projects & scope.projects_allow:
            return Decision.deny(Code.NOT_FOUND, "invisible : aucun projet de la note dans projects_allow")
    return Decision.ok(f"visible : sensitivity={sens}")


def write_access(scope: Scope, note: NoteFacts) -> Decision:
    """Édition en place : visible ET ``can_write`` ET ``agent_edit`` modifiable."""
    v = visibility(scope, note)
    if not v.allowed:
        return v
    if not scope.can_write:
        return Decision.deny(Code.FORBIDDEN, "lecture seule : le jeton n'a pas le droit d'écriture")
    if not is_agent_editable(note.agent_edit):
        return Decision.deny(Code.FORBIDDEN, "lecture seule : agent_edit n'est pas true")
    return Decision.ok("visible et inscriptible")


def create_access(scope: Scope, sensitivity: object, known: frozenset[str] | None = None) -> Decision:
    """``known`` = catalogue des catégories (E50) ; ``None`` = contenu initial."""
    if not scope.can_create:
        return Decision.deny(Code.FORBIDDEN, "le jeton n'a pas le droit de création")
    catalog = frozenset(SENSITIVITIES) if known is None else known
    sens = valid_sensitivity(sensitivity)
    if sens is None or sens not in catalog:
        return Decision.deny(Code.INVALID_ARGUMENT, "sensitivity inconnue (voir list_categories)")
    if sens not in scope.sensitivities:
        return Decision.deny(Code.FORBIDDEN, "sensitivity non autorisée pour ce jeton")
    return Decision.ok()


FOLDER_PROBE: Final = "_.md"


def folder_in_scope(scope: Scope, folder: str) -> Decision:
    """Règles de chemin d'un DOSSIER (E53) : celles d'une note qu'il contiendrait (source autorisée,
    exclusions, ``path_allow`` / ``path_deny``)."""
    probe = f"{folder}{FOLDER_PROBE}" if not folder or folder.endswith(":") else f"{folder}/{FOLDER_PROBE}"
    return path_in_scope(scope, probe)


def folder_visibility(scope: Scope, folder: str, category: str | None, has_visible_note: bool) -> Decision:
    """Le NOM d'un dossier est visible si ses règles de chemin passent ET (sa catégorie, propre ou
    héritée, est cochée sur le jeton OU il contient une note visible). Sinon : caché (deny by default)."""
    d = folder_in_scope(scope, folder)
    if not d.allowed:
        return d
    if has_visible_note:
        return Decision.ok("contient une note visible")
    if category is not None and category in scope.sensitivities:
        return Decision.ok(f"catégorie du dossier : {category}")
    return Decision.deny(Code.NOT_FOUND, "invisible : ni catégorie autorisée, ni note visible")


def inbox_path_allowed(scope: Scope, path: str) -> Decision:
    """La note créée doit rester visible pour son créateur (sinon il crée à l'aveugle)."""
    return path_in_scope(scope, path)


def frontmatter_update(fields: Mapping[str, object], existing_keys: Iterable[str]) -> Decision:
    if not fields:
        return Decision.deny(Code.INVALID_ARGUMENT, "aucun champ fourni")
    existing = set(existing_keys)
    protected = sorted(k for k in fields if k in PROTECTED_FIELDS)
    if protected:
        return Decision.deny(Code.FORBIDDEN, f"champ protégé : {', '.join(protected)}")
    for k, v in fields.items():
        if k in CONDITIONAL_FIELDS and k not in existing:
            return Decision.deny(Code.INVALID_ARGUMENT, f"clé {k} modifiable seulement si déjà présente")
        if k not in EDITABLE_FIELDS and k not in CONDITIONAL_FIELDS:
            return Decision.deny(Code.INVALID_ARGUMENT, f"clé inconnue : {k}")
        err = _check_field_value(k, v)
        if err:
            return Decision.deny(Code.INVALID_ARGUMENT, err)
    return Decision.ok()


def _check_field_value(key: str, value: object) -> str | None:
    if key in ("projects", "tags"):
        if not isinstance(value, list) or not all(isinstance(x, str) and 0 < len(x) <= 100 for x in value):
            return f"{key} doit être une liste de chaînes (≤ 100 caractères)"
        if len(value) > 50:
            return f"{key} : 50 éléments maximum"
        return None
    if not isinstance(value, str) or len(value) > 500:
        return f"{key} doit être une chaîne (≤ 500 caractères)"
    if "\n" in value or "\r" in value:
        return f"{key} : une seule ligne"
    if key == "type" and value not in NOTE_TYPES:
        return f"type inconnu (valeurs : {', '.join(NOTE_TYPES)})"
    if key == "domain" and value not in DOMAINS:
        return f"domain inconnu (valeurs : {', '.join(DOMAINS)})"
    return None


def allowed_tools(scope: Scope) -> frozenset[str]:
    tools = set(ALWAYS_TOOLS)
    if scope.can_read:
        tools |= READ_TOOLS
        if scope.can_write:
            tools |= WRITE_TOOLS
    if scope.can_create:
        tools |= CREATE_TOOLS
    return frozenset(tools)


def tool_access(scope: Scope, tool: str) -> Decision:
    if tool not in ALL_TOOLS:
        return Decision.deny(Code.FORBIDDEN, "outil inconnu")
    if tool not in allowed_tools(scope):
        return Decision.deny(Code.FORBIDDEN, "outil non autorisé pour ce jeton")
    return Decision.ok()


# --- fonction SQL ------------------------------------------------------------------------


def sql_visible(
    scope_json: str,
    path: str,
    frontmatter_ok: int,
    sensitivity: str | None,
    projects_json: str | None,
    agent_edit_json: str | None,
) -> int:
    """Implémentation de ``kura_visible(scope, path, fm_ok, sensitivity, projects, agent_edit)``,
    appelée par SQLite pour chaque ligne candidate AVANT tri et LIMIT."""
    try:
        scope = _scope_from_json(scope_json)
        projects: object = json.loads(projects_json) if projects_json else None
        agent_edit: object = json.loads(agent_edit_json) if agent_edit_json else True
    except (ValueError, KeyError, TypeError):
        return 0
    facts = NoteFacts(
        path=path,
        frontmatter_ok=bool(frontmatter_ok),
        sensitivity=sensitivity,
        projects=projects,
        agent_edit=agent_edit,
    )
    return 1 if visibility(scope, facts).allowed else 0


def sql_writable(
    scope_json: str,
    path: str,
    frontmatter_ok: int,
    sensitivity: str | None,
    projects_json: str | None,
    agent_edit_json: str | None,
) -> int:
    try:
        scope = _scope_from_json(scope_json)
        projects: object = json.loads(projects_json) if projects_json else None
        agent_edit: object = json.loads(agent_edit_json) if agent_edit_json else True
    except (ValueError, KeyError, TypeError):
        return 0
    facts = NoteFacts(path, bool(frontmatter_ok), sensitivity, projects, agent_edit)
    return 1 if write_access(scope, facts).allowed else 0


SQL_FUNCTIONS: Final = (("kura_visible", 6, sql_visible), ("kura_writable", 6, sql_writable))
