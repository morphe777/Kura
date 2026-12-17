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
    catalogue en base (:mod:`kura.categories`, E50), passée à la politique dans le :class:`Scope`."""

    TECHNICAL = "technical"
    SECURITY_SENSITIVE = "security-sensitive"
    PERSONAL = "personal"
    FINANCE = "finance"
    HEALTH = "health"


SENSITIVITIES: Final[tuple[str, ...]] = tuple(s.value for s in Sensitivity)

# Droits d'un rôle, par catégorie (E61). Écriture, déplacement et suppression supposent la lecture
# de la même catégorie (une note invisible n'est jamais touchée) ; la création peut être « à l'aveugle ».
# « write » = corps de la note ; « meta » = front matter hors kura_* (E70).
RIGHTS: Final[tuple[str, ...]] = ("read", "write", "meta", "create", "move", "delete")
# Capacités globales d'un rôle : créer des sous-dossiers ; changer la catégorie d'une note ou d'un dossier.
CAPS: Final[tuple[str, ...]] = ("tree", "classify")
# Clé de la ligne « Non classée » : notes sans catégorie, ou catégorie hors catalogue.
UNCLASSIFIED: Final = "_unclassified"

# Front matter géré par Kura (E70) : toute clé préfixée ``kura_`` appartient à Kura.
KURA_PREFIX: Final = "kura_"
F_ID: Final = "kura_id"
F_CATEGORY: Final = "kura_category"
F_AGENT_EDIT: Final = "kura_agent_edit"
F_LAST_EDITOR: Final = "kura_last_editor"
F_AUTHOR: Final = "kura_author"
F_CONFIDENCE: Final = "kura_confidence"
F_CLASS_SOURCE: Final = "kura_class_source"
F_CLASSIFIED_AT: Final = "kura_classified_at"
# Les seules clés que pose le classifier (set_classification).
CLASSIFICATION_FIELDS: Final[frozenset[str]] = frozenset({F_CATEGORY, F_CONFIDENCE, F_CLASS_SOURCE, F_CLASSIFIED_AT})
# Dates Obsidian : écrites par Kura sur action d'un agent (création, contenu), jamais par un agent.
DATE_FIELDS: Final[frozenset[str]] = frozenset({"created", "updated"})
# Anciennes clés (avant E70), reprises en kura_* par l'ajout automatique du front matter. Protégées
# tant qu'elles existent : un agent ne peut pas effacer ce que la reprise doit lire.
LEGACY_FIELDS: Final[dict[str, str]] = {
    "id": F_ID,
    "sensitivity": F_CATEGORY,
    "agent_edit": F_AGENT_EDIT,
    "updated_by": F_LAST_EDITOR,
}
# Champs gardés par Kura (E62, E70), en plus de tout ``kura_*`` et des « champs protégés en plus ».
PROTECTED_FIELDS: Final[frozenset[str]] = DATE_FIELDS | frozenset(LEGACY_FIELDS)
# Posés par Kura à chaque écriture d'un agent (E63, E70).
KURA_STAMPED: Final[frozenset[str]] = frozenset({"updated", F_LAST_EDITOR})
# Clé libre de front matter (E70) : lettres, chiffres, « _ » et « - », 64 caractères au plus.
FREE_KEY_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
MAX_FM_FIELDS: Final = 50


def is_kura_key(key: str) -> bool:
    return key.lower().startswith(KURA_PREFIX)


def is_protected(key: str, extra: Iterable[str] = ()) -> bool:
    """Champ qu'aucun agent ne crée, ne modifie ni ne supprime (E62, E70)."""
    return is_kura_key(key) or key in PROTECTED_FIELDS or key in set(extra)


def public_frontmatter(data: Mapping[str, object]) -> dict[str, object]:
    """Front matter montré aux agents : sans les clés ``kura_*`` (internes à Kura, E70)."""
    return {k: v for k, v in data.items() if not is_kura_key(k)}


NOTE_TYPES: Final[tuple[str, ...]] = (
    "note",
    "decision",
    "procedure",
    "journal",
    "project",
    "index",
    "spec",
    "agent",
)
# Types encore lus, cherchés et gardés sur une note existante, mais refusés à la création (E80).
LEGACY_TYPES: Final[tuple[str, ...]] = ("diagram",)

ALWAYS_TOOLS: Final[frozenset[str]] = frozenset(
    {"whoami", "get_guide", "get_coherence_rules", "list_categories", "list_folders"}
)
READ_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "search_notes",
        "search_archives",
        "list_notes",
        "read_note",
        "flag_conflict",
        "list_changes",
        "backlinks",
        "broken_links",
    }
    | {"get_template", "list_projects", "git_status"}
)
WRITE_TOOLS: Final[frozenset[str]] = frozenset({"edit_note", "replace_section", "append_to_note"})
META_TOOLS: Final[frozenset[str]] = frozenset({"update_frontmatter"})
CREATE_TOOLS: Final[frozenset[str]] = frozenset({"create_note"})
# Créer un projet lit les modèles et crée des dossiers : Création + Lecture + Arborescence (E84).
PROJECT_TOOLS: Final[frozenset[str]] = frozenset({"create_project"})
MOVE_TOOLS: Final[frozenset[str]] = frozenset({"move_note", "rename_note", "rename_folder"})
DELETE_TOOLS: Final[frozenset[str]] = frozenset({"delete_note"})
CLASSIFY_TOOLS: Final[frozenset[str]] = frozenset({"list_notes_index", "set_classification", "set_folder_category"})
ALL_TOOLS: Final[frozenset[str]] = (
    ALWAYS_TOOLS
    | READ_TOOLS
    | WRITE_TOOLS
    | META_TOOLS
    | CREATE_TOOLS
    | PROJECT_TOOLS
    | MOVE_TOOLS
    | DELETE_TOOLS
    | CLASSIFY_TOOLS
)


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


Grant = tuple[str, str]  # (clé de catégorie en minuscules ou UNCLASSIFIED, droit)


def category_key(name: str) -> str:
    """Clé de comparaison d'une catégorie : les noms sont comparés sans tenir compte de la casse (E60)."""
    return name.lower()


@dataclass(frozen=True)
class Scope:
    """Droits effectifs d'un jeton : union de ses rôles (E61) + règles propres au jeton."""

    grants: frozenset[Grant] = frozenset({(Sensitivity.TECHNICAL.value, "read")})
    caps: frozenset[str] = frozenset()
    path_allow: tuple[str, ...] = ()
    path_deny: tuple[str, ...] = ()
    projects_allow: frozenset[str] | None = None
    exclude: tuple[str, ...] = field(default=())
    # Sources visibles (deny by default : une source annexe n'est visible que si elle est listée).
    sources: frozenset[str] = frozenset({PRIMARY_SOURCE})
    # Catalogue (clés en minuscules) : une catégorie hors catalogue compte comme « non classée ».
    catalog: frozenset[str] = frozenset(SENSITIVITIES)
    # Catégories remplacées (E70) : ancienne clé → clé qui fait foi (fin de chaîne ; boucle → non classée).
    replaced: tuple[tuple[str, str], ...] = ()
    # E94 : catégories jamais exposées aux IA (clés) et dossiers qui les portent (chemins canoniques).
    # Rien de ce qu'elles couvrent n'existe pour un jeton, quels que soient ses rôles.
    hidden: frozenset[str] = frozenset()
    hidden_dirs: tuple[str, ...] = ()

    def has(self, key: str, right: str) -> bool:
        return (key, right) in self.grants

    def keys(self, right: str) -> frozenset[str]:
        """Catégories (clés) sur lesquelles le jeton a ce droit."""
        return frozenset(k for k, r in self.grants if r == right)

    def any(self, right: str) -> bool:
        return any(r == right for _, r in self.grants)

    def to_json(self) -> str:
        return json.dumps(
            {
                "g": sorted([k, r] for k, r in self.grants),
                "k": sorted(self.caps),
                "a": list(self.path_allow),
                "d": list(self.path_deny),
                "p": None if self.projects_allow is None else sorted(self.projects_allow),
                "x": list(self.exclude),
                "src": sorted(self.sources),
                "cat": sorted(self.catalog),
                "rep": [list(x) for x in self.replaced],
                "h": sorted(self.hidden),
                "hd": list(self.hidden_dirs),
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
        grants=frozenset((str(k), str(r)) for k, r in d["g"]),
        caps=frozenset(str(x) for x in d["k"]),
        path_allow=tuple(str(x) for x in d["a"]),
        path_deny=tuple(str(x) for x in d["d"]),
        projects_allow=None if d["p"] is None else frozenset(str(x) for x in d["p"]),
        exclude=tuple(str(x) for x in d["x"]),
        sources=frozenset(str(x) for x in d.get("src", [PRIMARY_SOURCE])),
        catalog=frozenset(str(x) for x in d["cat"]),
        replaced=tuple((str(a), str(b)) for a, b in d.get("rep", [])),
        hidden=frozenset(str(x) for x in d.get("h", [])),
        hidden_dirs=tuple(str(x) for x in d.get("hd", [])),
    )


@dataclass(frozen=True)
class NoteFacts:
    """Ce que la politique sait d'une note (issu du front matter parsé avec yaml.safe_load).

    ``frontmatter_ok`` est faux si le front matter est absent, illisible ou n'est pas un mapping.
    Les autres champs portent les valeurs BRUTES (types non garantis) : la politique valide."""

    path: str
    frontmatter_ok: bool
    category: object = None  # valeur brute de kura_category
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


CATEGORY_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,31}$")


def classifier_grants(grants: frozenset[Grant], caps: frozenset[str], catalog: frozenset[str]) -> frozenset[Grant]:
    """Capacité Classement (E70) : lecture de TOUTES les catégories et de « Non classée », et aucun autre
    droit (le classifier n'écrit que le classement, par set_classification). Sinon : inchangé."""
    if "classify" not in caps:
        return grants
    return frozenset((k, "read") for k in catalog | {UNCLASSIFIED})


def resolve_replacements(pairs: Mapping[str, str | None]) -> tuple[tuple[str, str], ...]:
    """Chaînes « remplacée par » (clés en minuscules) → clé finale ; une boucle mène à « non classée »."""
    out: list[tuple[str, str]] = []
    for start, nxt in pairs.items():
        if not nxt:
            continue
        seen = {start}
        cur = nxt
        while pairs.get(cur) and cur not in seen:
            seen.add(cur)
            cur = pairs[cur] or cur
        out.append((start, UNCLASSIFIED if cur in seen else cur))
    return tuple(sorted(out))


def valid_sensitivity(value: object) -> str | None:
    """Forme d'une catégorie (E50, E60) : lettres sans accent, chiffres et tirets."""
    if isinstance(value, str) and CATEGORY_RE.match(value):
        return value
    return None


def note_key(scope: Scope, category: object) -> str:
    """Clé de la note dans la matrice des droits : sa catégorie si elle est au catalogue, sinon
    « non classée » (absente, mal formée ou hors catalogue). Catégorie remplacée : la nouvelle fait
    foi (E70)."""
    sens = valid_sensitivity(category)
    if sens is None or category_key(sens) not in scope.catalog:
        return UNCLASSIFIED
    key = category_key(sens)
    for old, new in scope.replaced:
        if old == key:
            return new
    return key


def is_agent_editable(value: object) -> bool:
    """``agent_edit`` absent ou ``true`` → modifiable. Toute autre valeur (``false``, ``"non"``,
    ``0``…) → gel : en cas de doute on gèle (plus strict que « ≠ false », cf. E1)."""
    return value is True


def in_hidden_dir(scope: Scope, path: str) -> bool:
    """E94 : ``path`` (chemin canonique de note ou de dossier) est-il dans un dossier d'une catégorie jamais
    exposée aux IA, ou est-il ce dossier ? Comparaison sans la casse (système de fichiers du Mac)."""
    low = path.casefold()
    for d in scope.hidden_dirs:
        dl = d.casefold()
        if low == dl or low.startswith(dl if dl.endswith(":") else dl + "/"):
            return True
    return False


def is_hidden_category(scope: Scope, category: object) -> bool:
    """E94 : la catégorie de la note (telle qu'écrite, ou celle qui la remplace) est-elle jamais exposée ?"""
    sens = valid_sensitivity(category)
    if sens is None or not scope.hidden:
        return False
    return category_key(sens) in scope.hidden or note_key(scope, category) in scope.hidden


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
    if in_hidden_dir(scope, path):
        return Decision.deny(Code.NOT_FOUND, "invisible : dossier jamais exposé aux IA")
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
    """Visible si et seulement si : .md hors exclusions, front matter parsable, chemin autorisé,
    droit de LECTURE sur la catégorie de la note (ou sur « non classée »), ``projects_allow`` satisfait."""
    p = path_in_scope(scope, note.path)
    if not p.allowed:
        return p
    if not note.frontmatter_ok:
        detail = f" ({note.parse_error})" if note.parse_error else ""
        return Decision.deny(Code.NOT_FOUND, f"invisible : front matter absent ou invalide{detail}")
    if is_hidden_category(scope, note.category):
        return Decision.deny(Code.NOT_FOUND, "invisible : catégorie jamais exposée aux IA")
    key = note_key(scope, note.category)
    if not scope.has(key, "read"):
        if key == UNCLASSIFIED:
            what = "absente" if note.category is None else f"{note.category!r} hors catalogue ou remplacée en boucle"
            return Decision.deny(Code.NOT_FOUND, f"invisible : note non classée (kura_category {what})")
        return Decision.deny(Code.NOT_FOUND, f"invisible : pas de lecture sur la catégorie {key}")
    if scope.projects_allow is not None:
        projects = normalize_projects(note.projects)
        if not projects & scope.projects_allow:
            return Decision.deny(Code.NOT_FOUND, "invisible : aucun projet de la note dans projects_allow")
    return Decision.ok(f"visible : {'non classée' if key == UNCLASSIFIED else key}")


_RIGHT_LABEL: Final = {
    "write": "l'écriture",
    "meta": "les métadonnées",
    "move": "le déplacement",
    "delete": "la suppression",
}


def write_access(scope: Scope, note: NoteFacts, right: str = "write") -> Decision:
    """Modifier (``write``), déplacer (``move``) ou supprimer (``delete``) une note : visible ET droit
    sur sa catégorie ET ``agent_edit`` modifiable."""
    v = visibility(scope, note)
    if not v.allowed:
        return v
    key = note_key(scope, note.category)
    if not scope.has(key, right):
        return Decision.deny(Code.FORBIDDEN, f"le jeton n'a pas {_RIGHT_LABEL.get(right, right)} sur cette catégorie")
    if not is_agent_editable(note.agent_edit):
        return Decision.deny(Code.FORBIDDEN, "lecture seule : kura_agent_edit n'est pas true")
    return Decision.ok("visible et modifiable")


def create_access(scope: Scope, key: str) -> Decision:
    """Créer une note qui aura la catégorie ``key`` (héritée de son dossier, ou UNCLASSIFIED)."""
    if not scope.has(key, "create"):
        what = "non classée" if key == UNCLASSIFIED else key
        return Decision.deny(Code.FORBIDDEN, f"le jeton n'a pas la création sur la catégorie {what}")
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
    key = category_key(category) if category is not None else None
    if key is not None and key in scope.catalog and (scope.has(key, "read") or scope.has(key, "create")):
        return Decision.ok(f"catégorie du dossier : {category}")
    return Decision.deny(Code.NOT_FOUND, "invisible : ni catégorie autorisée, ni note visible")


def inbox_path_allowed(scope: Scope, path: str) -> Decision:
    """La note créée doit rester visible pour son créateur (sinon il crée à l'aveugle)."""
    return path_in_scope(scope, path)


def frontmatter_update(
    fields: Mapping[str, object],
    extra_protected: Iterable[str] = (),
    *,
    types: tuple[str, ...] = NOTE_TYPES + LEGACY_TYPES,
) -> Decision:
    """Clés posées par un agent (E70) : toute clé libre hors champs protégés et ``kura_*``.
    ``extra_protected`` : champs protégés en plus, réglés dans l'administration (E62) ; ``types`` :
    types acceptés (création : sans les anciens, E80). ``domain`` est libre : Memento fait foi (E92)."""
    if not fields:
        return Decision.deny(Code.INVALID_ARGUMENT, "aucun champ fourni")
    if len(fields) > MAX_FM_FIELDS:
        return Decision.deny(Code.INVALID_ARGUMENT, f"{MAX_FM_FIELDS} champs au plus par appel")
    extra = set(extra_protected)
    protected = sorted(k for k in fields if is_protected(k, extra))
    if protected:
        return Decision.deny(Code.FORBIDDEN, f"champ protégé (gardé par Kura) : {', '.join(protected)}")
    for k, v in fields.items():
        if not FREE_KEY_RE.match(k):
            return Decision.deny(Code.INVALID_ARGUMENT, f"nom de clé invalide : {k[:64]!r}")
        err = _check_field_value(k, v, types)
        if err:
            return Decision.deny(Code.INVALID_ARGUMENT, err)
    return Decision.ok()


_SCALAR = (str, int, float, bool)


def _check_field_value(key: str, value: object, types: tuple[str, ...]) -> str | None:
    if key in ("projects", "tags"):
        if not isinstance(value, list) or not all(isinstance(x, str) and 0 < len(x) <= 100 for x in value):
            return f"{key} doit être une liste de chaînes (≤ 100 caractères)"
        if len(value) > 50:
            return f"{key} : 50 éléments maximum"
        return None
    if key in ("type", "domain", "title", "status"):
        if not isinstance(value, str):
            return f"{key} doit être une chaîne"
        if key == "type" and value not in types:
            return f"type inconnu (valeurs : {', '.join(NOTE_TYPES)})"
    if isinstance(value, list):
        if len(value) > 50 or not all(isinstance(x, _SCALAR) for x in value):
            return f"{key} : liste de 50 valeurs simples au plus"
        return next((e for e in (_check_scalar(key, x) for x in value) if e), None)
    if value is None:
        return None
    if not isinstance(value, _SCALAR):
        return f"{key} : texte, nombre, booléen ou liste attendus"
    return _check_scalar(key, value)


def _check_scalar(key: str, value: object) -> str | None:
    if isinstance(value, str):
        if len(value) > 500:
            return f"{key} doit être une chaîne (≤ 500 caractères)"
        if "\n" in value or "\r" in value:
            return f"{key} : une seule ligne"
    return None


def allowed_tools(scope: Scope) -> frozenset[str]:
    """Outils offerts : ceux dont le jeton a le droit sur AU MOINS une catégorie (la décision fine
    se prend note par note). Classement : capacité ``classify``."""
    tools = set(ALWAYS_TOOLS)
    if scope.any("read"):
        tools |= READ_TOOLS
        if scope.any("write"):
            tools |= WRITE_TOOLS
        if scope.any("meta"):
            tools |= META_TOOLS
        if scope.any("move"):
            tools |= MOVE_TOOLS
        if scope.any("delete"):
            tools |= DELETE_TOOLS
    if scope.any("create"):
        tools |= CREATE_TOOLS
        if scope.any("read") and "tree" in scope.caps:
            tools |= PROJECT_TOOLS
    if "classify" in scope.caps and scope.any("read"):
        tools |= CLASSIFY_TOOLS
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
    category: str | None,
    projects_json: str | None,
    agent_edit_json: str | None,
) -> int:
    """Implémentation de ``kura_visible(scope, path, fm_ok, category, projects, agent_edit)``,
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
        category=category,
        projects=projects,
        agent_edit=agent_edit,
    )
    return 1 if visibility(scope, facts).allowed else 0


def sql_writable(
    scope_json: str,
    path: str,
    frontmatter_ok: int,
    category: str | None,
    projects_json: str | None,
    agent_edit_json: str | None,
) -> int:
    try:
        scope = _scope_from_json(scope_json)
        projects: object = json.loads(projects_json) if projects_json else None
        agent_edit: object = json.loads(agent_edit_json) if agent_edit_json else True
    except (ValueError, KeyError, TypeError):
        return 0
    facts = NoteFacts(path, bool(frontmatter_ok), category, projects, agent_edit)
    return 1 if write_access(scope, facts).allowed else 0


@functools.lru_cache(maxsize=64)
def _archive_patterns(patterns_json: str) -> tuple[str, ...]:
    return tuple(str(x) for x in json.loads(patterns_json))


def sql_archived(patterns_json: str, path: str) -> int:
    """``kura_archived(globs, path)`` : la note est-elle dans les archives (E89) ? Tri de la recherche, pas un
    droit : la visibilité reste jugée par ``kura_visible``."""
    try:
        source, rel = split_source(path)
    except InvalidPath:
        return 0
    return int(glob_any(rel, source_patterns(source, _archive_patterns(patterns_json)), ignore_case=True))


SQL_FUNCTIONS: Final = (
    ("kura_visible", 6, sql_visible),
    ("kura_writable", 6, sql_writable),
    ("kura_archived", 2, sql_archived),
)
