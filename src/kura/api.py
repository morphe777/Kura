"""API centrale des outils (E55) : UNE définition par outil, servie deux fois.

- **REST** : ``GET /api/v1/tools`` (outils autorisés pour le jeton + schéma JSON des arguments),
  ``POST /api/v1/tools/<nom>`` (corps JSON = arguments), sur le port des agents, derrière le même
  portail que ``/mcp`` (Bearer, Host/Origin, CIDR, débit HTTP).
- **MCP** : chaque outil MCP est généré depuis la même définition et appelle :meth:`Api.call`.

:meth:`Api.call` est le point unique : débit, droit sur l'outil, validation des arguments, quota
d'octets, coupe-circuit, et EXACTEMENT une ligne d'audit par appel (``channel`` = ``mcp`` ou ``api``).
Modifier un outil ici modifie l'API et le MCP en même temps.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import anyio
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from kura import coherence, policy
from kura.audit import sanitize_args
from kura.auth import Principal
from kura.operations import OpError, OpResult
from kura.services import Services
from kura.structure import StructureOps
from kura.util import new_id

log = logging.getLogger("kura.api")

REQUIRED: Any = ...

# Codes d'erreur → statut HTTP (REST). Le corps garde toujours {"error", "message", "retry_after"?}.
HTTP_STATUS: dict[str, int] = {
    "ok": 200,
    "invalid_argument": 400,
    "invalid_path": 400,
    "forbidden": 403,
    "suspended": 403,
    "not_found": 404,
    "conflict": 409,
    "rate_limited": 429,
    "internal": 500,
}

WRITE_LIKE = (
    policy.WRITE_TOOLS
    | policy.CREATE_TOOLS
    | policy.PROJECT_TOOLS
    | policy.MOVE_TOOLS
    | policy.DELETE_TOOLS
    | policy.CLASSIFY_TOOLS
    | {"flag_conflict"}
)


@dataclass(frozen=True)
class Param:
    name: str
    annotation: Any
    description: str
    default: Any = REQUIRED


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    run: Callable[[StructureOps, Principal, str, dict[str, Any]], OpResult]
    params: tuple[Param, ...] = ()
    read_only: bool = True

    def model(self) -> type[BaseModel]:
        fields: dict[str, Any] = {
            p.name: (Annotated[p.annotation, Field(description=p.description)], p.default) for p in self.params
        }
        return create_model(  # type: ignore[call-overload,no-any-return]
            f"{self.name}_args", __config__=ConfigDict(extra="forbid"), **fields
        )


_PATH = Param("path", str, "Chemin de la note.")
_ETAG = Param("expected_etag", str, "etag renvoyé par read_note.")
_FM_FILTER = Param(
    "frontmatter",
    dict[str, Any] | None,
    'Filtre sur le front matter, ex. {"memento_id": "42"} : valeur exacte, ou contenue dans une liste.',
    None,
)

# Mêmes paramètres pour search_notes et search_archives (E89).
_SEARCH_PARAMS = (
    Param("query", str, "Mots à chercher (200 caractères max)."),
    Param("limit", int, "Nombre de résultats (1-20).", 10),
    Param("path_prefix", str | None, "Limiter à un dossier, ex. '1. Projects/Genki' ou 'docs:'.", None),
    Param("type", str | None, " | ".join(policy.NOTE_TYPES), None),
    Param("project", str | None, "Projet, ex. 'genki'.", None),
    _FM_FILTER,
)


TOOLS: tuple[ToolDef, ...] = (
    ToolDef(
        "whoami",
        "Tes droits : rôles, droits par catégorie, capacités, dossiers, quotas restants. À appeler en premier.",
        lambda o, p, rid, a: o.whoami(p),
    ),
    ToolDef(
        "get_coherence_rules",
        "Ce que Kura fait et ne fait pas pour la cohérence des données, champs protégés, et ce qui revient au "
        "classifier. À lire avant d'écrire, déplacer ou supprimer.",
        lambda o, p, rid, a: o.get_coherence_rules(p),
    ),
    ToolDef(
        "get_guide",
        "Règles d'usage du vault pour les agents (note _Agents.md). À lire avant toute écriture.",
        lambda o, p, rid, a: o.get_guide(p),
    ),
    ToolDef(
        "list_categories",
        "Catalogue des catégories (sensitivity) tenu par Kura : nom, libellé, description, niveau, et tes droits "
        "par catégorie. Seul le classifier attribue une catégorie.",
        lambda o, p, rid, a: o.list_categories(p),
    ),
    ToolDef(
        "list_folders",
        "Arborescence que ton jeton peut voir : dossiers, catégorie (héritée), nombre de notes visibles, dates, "
        "et où tu peux créer (can_create, can_create_subfolder). À lire avant create_note ou move_note.",
        lambda o, p, rid, a: o.list_folders(p, **a),
        (Param("source", str | None, "Limiter à une source (voir whoami).", None),),
    ),
    ToolDef(
        "search_notes",
        "Recherche plein texte dans les notes ACTIVES visibles, archives exclues (max 20 résultats, extraits courts). "
        "La recherche par défaut : cherche toujours avant de créer une note. archived_matches donne le nombre de "
        "notes archivées qui correspondent aussi : search_archives les montre.",
        lambda o, p, rid, a: o.search_notes(p, **a),
        _SEARCH_PARAMS,
    ),
    ToolDef(
        "search_archives",
        "Recherche plein texte SEULEMENT dans les archives (projets terminés, notes rangées), mêmes paramètres que "
        "search_notes. À utiliser pour l'historique ou le passé, ou quand search_notes ne suffit pas et annonce des "
        "archived_matches. Une note archivée peut être périmée : dis-le si tu t'en sers.",
        lambda o, p, rid, a: o.search_notes(p, archives=True, **a),
        _SEARCH_PARAMS,
    ),
    ToolDef(
        "list_notes",
        "Liste les notes visibles d'un dossier et ses sous-dossiers non vides (paginé, max 100). Retrouver une note "
        'par une clé : recursive=true et frontmatter, ex. {"memento_id": "42"}.',
        lambda o, p, rid, a: o.list_notes(p, **a),
        (
            Param("folder", str, "Dossier ('' = racine du vault, 'docs:' = racine de la source docs).", ""),
            Param("recursive", bool, "Inclure les sous-dossiers.", False),
            Param("limit", int, "Taille de page (1-100).", 50),
            Param("cursor", str | None, "next_cursor de la page précédente.", None),
            _FM_FILTER,
        ),
    ),
    ToolDef(
        "read_note",
        "Lit une note (par path ou id) : contenu, catégorie, front matter (sans les clés kura_* internes), etag, "
        "liste des sections ##. "
        "Utilise section pour ne lire qu'une partie (économise le quota). Garde l'etag pour modifier.",
        lambda o, p, rid, a: o.read_note(p, **a),
        (
            Param("path", str | None, "Chemin relatif, ex. '1. Projects/Genki/Genki.md'.", None),
            Param("id", str | None, "Identifiant de la note (champ id des réponses ; alternative à path).", None),
            Param("section", str | None, "Titre ## exact à lire seul.", None),
        ),
    ),
    ToolDef(
        "edit_note",
        "Remplace UNE occurrence exacte de old_text par new_text dans le corps de la note "
        "(jamais le front matter), ou TOUT le corps avec content. Exige l'etag lu ; en cas de conflict, relis puis "
        "recommence. Un changement du seul front matter (classement compris) ne provoque pas de conflict.",
        lambda o, p, rid, a: o.edit_note(p, request_id=rid, **a),
        (
            _PATH,
            Param("old_text", str | None, "Texte exact à remplacer (doit être unique).", None),
            Param("new_text", str | None, "Nouveau texte.", None),
            _ETAG,
            Param(
                "content",
                str | None,
                "Nouveau corps complet, à la place de old_text / new_text. Exige d'avoir lu la note EN ENTIER "
                "(read_note sans section) dans sa version actuelle.",
                None,
            ),
        ),
        read_only=False,
    ),
    ToolDef(
        "replace_section",
        "Remplace le contenu sous le titre '## heading' (jusqu'au titre suivant de même niveau). Exige l'etag lu.",
        lambda o, p, rid, a: o.replace_section(p, request_id=rid, **a),
        (
            _PATH,
            Param("heading", str, "Titre ## exact (sans les #)."),
            Param("content", str, "Nouveau contenu de la section."),
            _ETAG,
        ),
        read_only=False,
    ),
    ToolDef(
        "append_to_note",
        "Ajoute du texte à la fin de la note, ou à la fin de la section '## heading' (créée si absente). "
        "Exige l'etag lu.",
        lambda o, p, rid, a: o.append_to_note(p, request_id=rid, **a),
        (
            _PATH,
            Param("content", str, "Texte à ajouter."),
            _ETAG,
            Param("heading", str | None, "Titre ## de la section cible (optionnel).", None),
        ),
        read_only=False,
    ),
    ToolDef(
        "update_frontmatter",
        "Pose des clés du front matter : title, type, projects, domain, status, tags, ou toute clé libre (ex. "
        "due, priority). Interdits : toute clé kura_*, created, updated et les champs protégés de "
        "get_coherence_rules. Exige l'etag lu.",
        lambda o, p, rid, a: o.update_frontmatter(p, request_id=rid, **a),
        (
            _PATH,
            Param("fields", dict[str, Any], 'Clés à poser, ex. {"status": "archived"}.'),
            _ETAG,
        ),
        read_only=False,
    ),
    ToolDef(
        "create_note",
        "Crée une note. Choisis le dossier (folder) avec list_folders : la note prend la catégorie du dossier. "
        "Un sous-dossier absent est créé si tu as la capacité Arborescence. Sans "
        "folder, elle va dans l'Inbox des agents (à éviter). Seulement si search_notes ne trouve aucune note "
        "existante où ranger l'information.",
        lambda o, p, rid, a: o.create_note(
            p, request_id=rid, **(a | {"projects": a.get("projects") or [], "tags": a.get("tags") or []})
        ),
        (
            Param("title", str, "Titre (sert de nom de fichier)."),
            Param("content", str, "Corps Markdown."),
            Param("type", str, " | ".join(policy.NOTE_TYPES), "note"),
            Param("projects", list[str] | None, "Projets, ex. ['genki'].", None),
            Param("domain", str | None, "Domaine : nom exact dans Memento, jamais inventé.", None),
            Param("tags", list[str] | None, "Tags.", None),
            Param("folder", str | None, "Dossier cible, ex. '2. Areas/Santé' (voir list_folders).", None),
            Param("source", str | None, "Source où créer (défaut : vault principal ; voir whoami).", None),
            Param(
                "frontmatter",
                dict[str, Any] | None,
                'Clés libres en plus, ex. {"status": "todo", "due": "2026-12-31"} (pas de kura_*).',
                None,
            ),
        ),
        read_only=False,
    ),
    ToolDef(
        "flag_conflict",
        "Signale une contradiction au lieu de la trancher : enregistrée pour l'humain, et ajoutée dans "
        "'## À vérifier' si la note est modifiable.",
        lambda o, p, rid, a: o.flag_conflict(p, request_id=rid, **a),
        (
            _PATH,
            Param("description", str, "La contradiction constatée (1 000 caractères max)."),
            Param("evidence", str | None, "Preuve, ex. chemin de la note contradictoire (2 000 max).", None),
        ),
        read_only=False,
    ),
    ToolDef(
        "list_changes",
        "Notes et dossiers créés, modifiés, déplacés ou supprimés depuis X heures (dates created / updated du "
        "front matter, modifications du contenu vues par Kura, journal de Kura), filtrés par tes droits. "
        "Entrée quotidienne du classifier.",
        lambda o, p, rid, a: o.list_changes(p, **a),
        (
            Param("hours", int, "Fenêtre en heures (1 à 744).", 24),
            Param("limit", int, "Nombre maximal de notes (1-1000).", 200),
        ),
    ),
    ToolDef(
        "backlinks",
        "Notes visibles qui pointent vers une note (liens [[…]] et Markdown). À consulter avant de déplacer ou "
        "supprimer.",
        lambda o, p, rid, a: o.backlinks(p, **a),
        (_PATH,),
    ),
    ToolDef(
        "broken_links",
        "Liens des notes visibles qui ne mènent à aucune note (après un déplacement, un renommage, une suppression).",
        lambda o, p, rid, a: o.broken_links(p, **a),
        (
            Param("folder", str | None, "Limiter à un dossier.", None),
            Param("limit", int, "Nombre maximal de liens (1-1000).", 200),
        ),
    ),
    ToolDef(
        "move_note",
        "Déplace une note vers un autre dossier de la même source (nom et catégorie gardés). Dossier cible : "
        "list_folders ; un sous-dossier absent est créé si tu as la capacité Arborescence. Exige l'etag lu. "
        "La réponse liste les liens à réparer.",
        lambda o, p, rid, a: o.move_note(p, request_id=rid, **a),
        (_PATH, Param("folder", str, "Dossier cible, ex. '1. Projects/Genki/Archives'."), _ETAG),
        read_only=False,
    ),
    ToolDef(
        "rename_note",
        "Renomme une note sur place : title, nom du fichier, et les liens [[…]] des notes que tu peux écrire. "
        "Demande les droits Déplacement et Métadonnées. Un nom déjà pris est refusé.",
        lambda o, p, rid, a: o.rename_note(p, request_id=rid, **a),
        (_PATH, Param("new_title", str, "Nouveau titre (sert aussi de nom de fichier).")),
        read_only=False,
    ),
    ToolDef(
        "rename_folder",
        "Renomme un dossier sur place et met à jour les liens qui citent son chemin. Demande la capacité "
        "Arborescence et le droit Déplacement sur toutes ses notes ; jamais au premier niveau. Les notes gardent leur "
        "nom : notes_with_old_name liste celles à passer ensuite à rename_note.",
        lambda o, p, rid, a: o.rename_folder(p, request_id=rid, **a),
        (
            Param("path", str, "Dossier, ex. '1. Projects/Genki'."),
            Param("new_name", str, "Nouveau nom, sans chemin."),
        ),
        read_only=False,
    ),
    ToolDef(
        "get_template",
        "Lit un modèle de note (dossier des modèles de Kura) : front matter, contenu et champs {{…}} à remplir.",
        lambda o, p, rid, a: o.get_template(p, **a),
        (Param("name", str, "Nom du modèle, ex. 'Modèle - Projet - Journal'."),),
    ),
    ToolDef(
        "create_project",
        "Crée un projet : son dossier (domaine / nom) et trois notes (page principale, Décisions, Journal) à partir "
        "des modèles. Les domaines viennent de Memento : le dossier du domaine est créé s'il manque (domain_created). "
        "status = active avec memento_id, idea sans. Demande Création et la capacité Arborescence.",
        lambda o, p, rid, a: o.create_project(p, request_id=rid, **a),
        (
            Param("domain", str, "Domaine : nom exact lu dans Memento (list_domains), jamais inventé."),
            Param("name", str, "Nom du projet (80 caractères max)."),
            Param("memento_id", str | None, "Identifiant du projet dans Memento.", None),
            Param("areas", list[str] | None, "Areas liées, ex. ['Santé'] (écrites en [[liens]]).", None),
        ),
        read_only=False,
    ),
    ToolDef(
        "list_projects",
        "Projets visibles (notes type: project) : dossier, statut, domaine, memento_id, areas, archived. Filtre "
        "par Area. Projets archivés exclus, sauf archives=true.",
        lambda o, p, rid, a: o.list_projects(p, **a),
        (
            Param("area", str | None, "Area citée dans le champ areas, ex. 'Santé' ou '[[Santé]]'.", None),
            Param("status", str | None, "Statut exact, ex. 'active'.", None),
            Param("archives", bool, "Inclure aussi les projets archivés (défaut : non).", False),
        ),
    ),
    ToolDef(
        "git_status",
        "Diagnostic : commits git en attente après un échec (la note est écrite, seul le commit manque).",
        lambda o, p, rid, a: o.git_status(p),
    ),
    ToolDef(
        "delete_note",
        "Supprime une note : elle va dans la corbeille .trash de sa source (récupérable). Exige l'etag lu. "
        "La réponse liste les notes qui pointaient vers elle.",
        lambda o, p, rid, a: o.delete_note(p, request_id=rid, **a),
        (_PATH, _ETAG),
        read_only=False,
    ),
    ToolDef(
        "list_notes_index",
        "CLASSIFIER : toutes les notes visibles avec leur empreinte (hash, hors clés kura_*), catégorie, source du "
        "classement, auteur (ai = créée par un agent, null = par un humain) et date ; to_classify signale les "
        "notes sans catégorie, hors catalogue ou d'une catégorie remplacée. Paginé.",
        lambda o, p, rid, a: o.list_notes_index(p, **a),
        (
            Param("cursor", str | None, "next_cursor de la page précédente.", None),
            Param("limit", int, "Taille de page (1-1000).", 200),
        ),
    ),
    ToolDef(
        "set_classification",
        "CLASSIFIER : pose le classement d'une note (kura_category, kura_confidence, kura_class_source, "
        "kura_classified_at), rien d'autre. Exige le hash lu (read_note ou list_notes_index) : refusé si la note "
        "a changé, si la catégorie est inconnue ou remplacée, ou si un humain a validé et que source vaut "
        "classifier.",
        lambda o, p, rid, a: o.set_classification(p, request_id=rid, **a),
        (
            _PATH,
            Param("category", str, "Nom technique de la catégorie (list_categories)."),
            Param("confidence", float, "Confiance, de 0 à 1."),
            Param("source", str, "classifier, ou human (validé dans l'interface de revue)."),
            Param("expected_hash", str, "hash renvoyé par read_note ou list_notes_index."),
        ),
        read_only=False,
    ),
    ToolDef(
        "set_folder_category",
        "CLASSIFIER : pose (ou retire, category vide) la catégorie d'un dossier, héritée par ses sous-dossiers.",
        lambda o, p, rid, a: o.set_folder_category(p, **a),
        (
            Param("folder", str, "Dossier, ex. '2. Perso/Santé'."),
            Param("category", str | None, "Catégorie ; vide pour retirer.", None),
        ),
        read_only=False,
    ),
)
# Description de chaque outil : + ce que Kura ne fait pas (source unique : kura.coherence, E66).
TOOLS = tuple(dataclasses.replace(t, description=t.description + coherence.description_suffix(t.name)) for t in TOOLS)

TOOLS_BY_NAME: dict[str, ToolDef] = {t.name: t for t in TOOLS}
assert set(TOOLS_BY_NAME) == set(policy.ALL_TOOLS), "chaque outil de la politique a une définition (et inversement)"
assert set(coherence.TOOLS) == set(policy.ALL_TOOLS), "chaque outil a sa fiche de cohérence (kura.coherence)"


def _json_text(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


@dataclass
class Outcome:
    """Résultat d'un appel : ``data`` (succès) ou ``error`` ; ``text`` = JSON envoyé au client."""

    status: str
    data: dict[str, Any] | None = None
    error: OpError | None = None
    request_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def body(self) -> dict[str, Any]:
        if self.error is not None:
            return self.error.payload()
        return self.data or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS.get(self.status, 400 if self.error else 200)


class Api:
    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self.ops = StructureOps(svc)
        self.models: dict[str, type[BaseModel]] = {t.name: t.model() for t in TOOLS}

    def catalog(self, p: Principal) -> list[dict[str, Any]]:
        """Outils autorisés pour ce jeton, avec le schéma JSON de leurs arguments."""
        allowed = policy.allowed_tools(p.scope)
        return [
            {
                "name": t.name,
                "description": t.description,
                "read_only": t.read_only,
                "input_schema": self.models[t.name].model_json_schema(),
            }
            for t in TOOLS
            if t.name in allowed
        ]

    def validate(self, tool: str, raw: object) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise OpError("invalid_argument", "Les arguments doivent être un objet JSON.")
        try:
            m = self.models[tool].model_validate(raw)
        except ValidationError as e:
            first = e.errors()[0] if e.errors() else {}
            where = ".".join(str(x) for x in first.get("loc", ())) or "arguments"
            raise OpError(
                "invalid_argument", f"Argument invalide : {where} ({first.get('type', 'invalide')})."
            ) from None
        return {k: getattr(m, k) for k in type(m).model_fields}

    async def call(self, p: Principal | None, tool: str, raw_args: object, *, channel: str) -> Outcome:
        """Point d'entrée UNIQUE d'un appel d'outil (REST et MCP)."""
        request_id = new_id()
        t0 = time.monotonic()
        safe_args = sanitize_args(raw_args if isinstance(raw_args, dict) else {})
        out = Outcome(status="internal", request_id=request_id)
        try:
            out = await self._call(p, tool, raw_args, request_id)
        finally:
            self.svc.audit.write(
                kind="mcp",
                channel=channel,
                action=tool[:64] or "?",
                status=out.status,
                token_id=p.token_id if p else None,
                token_name=p.name if p else None,
                ip=p.ip if p else None,
                args=safe_args,
                notes=out.extra.get("notes"),
                bytes_out=int(out.extra.get("bytes") or 0),
                duration_ms=int((time.monotonic() - t0) * 1000),
                commit_sha=out.extra.get("commit"),
                request_id=request_id,
            )
        return out

    def _err(self, request_id: str, code: str, message: str, retry_after: float | None = None) -> Outcome:
        return Outcome(status=code, error=OpError(code, message, retry_after), request_id=request_id)

    async def _call(self, p: Principal | None, tool: str, raw_args: object, request_id: str) -> Outcome:
        svc = self.svc
        if p is None:
            return self._err(request_id, "internal", "Contexte d'authentification absent.")
        ra = svc.limiter.check_request(p.token_id, p.limits.rate_per_min, p.limits.rate_per_day)
        if ra is not None:
            return self._err(request_id, "rate_limited", "Débit maximal atteint : réessayer plus tard.", ra)
        if not policy.tool_access(p.scope, tool).allowed:
            return self._err(request_id, "forbidden", "Outil non autorisé pour ce jeton.")
        tdef = TOOLS_BY_NAME[tool]
        try:
            args = self.validate(tool, raw_args)
        except OpError as e:
            return Outcome(status=e.code, error=e, request_id=request_id)
        ra = svc.limiter.bytes_retry_after(p.token_id, p.limits.bytes_per_hour)
        if ra is not None:
            return self._err(request_id, "rate_limited", "Quota de volume horaire atteint.", ra)
        try:
            res = await anyio.to_thread.run_sync(lambda: tdef.run(self.ops, p, request_id, args))
        except OpError as e:
            return Outcome(status=e.code, error=e, request_id=request_id)
        except Exception:
            log.exception("tool_internal_error", extra={"tool": tool, "request_id": request_id})
            return self._err(request_id, "internal", "Erreur interne (détail dans les logs serveur).")
        text = _json_text(res.data)
        nbytes = len(text.encode("utf-8"))
        extra: dict[str, Any] = {"notes": res.touched, "commit": res.commit}
        if res.reads or res.snippets:
            tripped, score = svc.breaker.account(
                p.token_id, res.reads, res.snippets, p.limits.breaker_notes, p.limits.breaker_window_min
            )
            if tripped:
                svc.tokens.suspend(p.token_id, "circuit_breaker")
                svc.alerts.raise_alert(
                    "circuit_breaker",
                    f"jeton {p.name} suspendu : {score:.1f} notes distinctes en {p.limits.breaker_window_min} min "
                    f"(seuil {p.limits.breaker_notes})",
                    token_id=p.token_id,
                    dedupe=False,
                )
                log.warning("circuit_breaker_tripped", extra={"token_id": p.token_id})
                o = self._err(request_id, "suspended", "Jeton suspendu par le coupe-circuit anti-siphon.")
                o.extra = extra
                return o
        if tool in WRITE_LIKE:
            # L'écriture est faite : on comptabilise la (petite) réponse sans pouvoir la refuser.
            svc.limiter.record_bytes(p.token_id, nbytes)
        else:
            ra = svc.limiter.consume_bytes(p.token_id, nbytes, p.limits.bytes_per_hour)
            if ra is not None:
                o = self._err(request_id, "rate_limited", "Quota de volume horaire atteint.", ra)
                o.extra = extra
                return o
        extra["bytes"] = nbytes
        return Outcome(status="ok", data=res.data, request_id=request_id, extra=extra)
