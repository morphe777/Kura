"""Opérations métier des outils (lecture, recherche, écriture), indépendantes du transport MCP.

Chaque opération reçoit le :class:`~kura.auth.Principal` et renvoie un :class:`OpResult`
(données + notes touchées pour l'audit, le quota et le coupe-circuit) ou lève :class:`OpError`.
Toutes les décisions passent par :mod:`kura.policy` ; tous les accès fichiers par
:mod:`kura.vault` / :mod:`kura.paths`.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import os
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from kura import __version__, coherence, paths, policy
from kura import frontmatter as fmod
from kura import markdown as md
from kura.auth import Principal
from kura.categories import effective, folder_of, parent_of
from kura.frontmatter import jsonable
from kura.indexer import note_row_facts_sql, projects_of
from kura.links import Resolver, by_path, target_key
from kura.policy import UNCLASSIFIED
from kura.services import Services
from kura.util import dumps, fm_now, iso, new_id, utcnow
from kura.vault import FileTooLarge, NoteFile, Vault, body_etag, meta_etag

NOT_FOUND_MESSAGE = "Note introuvable."
MAX_INPUT_CHARS = 200_000
MAX_NOTE_BYTES = 2_000_000
MAX_NEW_FOLDER_LEVELS = 3  # sous-dossiers créés d'un coup par un agent (capacité Arborescence)
ETAG_RE = re.compile(r"^[0-9a-f]{64}$")
CLASS_SOURCES = ("classifier", "human")  # human : validé dans l'interface de revue du classifier (E70)
_SLUG_BAD = paths.BAD_NAME_RE


class OpError(Exception):
    def __init__(self, code: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after

    def payload(self) -> dict[str, Any]:
        d: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.retry_after is not None:
            d["retry_after"] = int(self.retry_after)
        return d


def not_found() -> OpError:
    return OpError("not_found", NOT_FOUND_MESSAGE)


@dataclass
class OpResult:
    data: dict[str, Any]
    reads: list[str] = field(default_factory=list)
    snippets: list[str] = field(default_factory=list)
    touched: list[str] = field(default_factory=list)
    commit: str | None = None


def _str_arg(name: str, value: object, *, max_len: int, required: bool = True, single_line: bool = False) -> str:
    if value is None or value == "":
        if required:
            raise OpError("invalid_argument", f"{name} est requis.")
        return ""
    if not isinstance(value, str):
        raise OpError("invalid_argument", f"{name} doit être une chaîne.")
    if len(value) > max_len:
        raise OpError("invalid_argument", f"{name} dépasse {max_len} caractères.")
    if "\x00" in value:
        raise OpError("invalid_argument", f"{name} contient un caractère interdit.")
    if single_line and ("\n" in value or "\r" in value):
        raise OpError("invalid_argument", f"{name} doit tenir sur une ligne.")
    return value


def _heading_text(h: str) -> str:
    """« ## Titre », « ##Titre » ou « Titre » → « Titre » (« ## » seul → vide)."""
    h = h.strip()
    return h[2:].strip() if h.startswith("##") and not h.startswith("###") else h


def _fts_query(query: str) -> str:
    """Requête utilisateur → termes FTS5 entre guillemets (aucun opérateur interprété)."""
    terms = [t for t in re.split(r"\s+", query) if t]
    quoted = []
    for t in terms[:20]:
        t = t.replace('"', '""')
        if re.search(r"\w", t):
            quoted.append(f'"{t}"')
    return " ".join(quoted)


def safe_filename(title: str) -> str:
    s = unicodedata.normalize("NFC", title)
    s = _SLUG_BAD.sub(" ", s)
    s = re.sub(r"\s+", " ", s).lstrip(". ").rstrip(" .")
    s = s[:100].rstrip(" .")
    return s or "note"


# Chemin du vault principal : pas de « : » dans le premier composant.
PRIMARY_ONLY_SQL = "(instr(n.path, ':') = 0 OR (instr(n.path, '/') > 0 AND instr(n.path, '/') < instr(n.path, ':')))"


def _folder_prefix(folder: str) -> str:
    """Préfixe SQL d'un dossier : 'a/b' → 'a/b/', 'docs:' (racine de source) → 'docs:'."""
    if not folder:
        return ""
    return folder if folder.endswith(":") else folder + "/"


def frontmatter_filter(raw: object) -> tuple[list[str], list[Any]]:
    """Filtre ``{clé: valeur}`` sur le front matter (E85) → conditions SQL (toutes exigées) + paramètres.

    Une liste correspond si elle contient la valeur. Comparaison exacte, en texte : ``42`` = ``"42"``."""
    if raw in (None, {}):
        return [], []
    if not isinstance(raw, Mapping) or len(raw) > 10:
        raise OpError("invalid_argument", "frontmatter : objet {clé: valeur} de 10 clés au plus.")
    conds, params = [], []
    for key, value in raw.items():
        if not isinstance(key, str) or not 0 < len(key) <= 100 or policy.is_kura_key(key):
            raise OpError("invalid_argument", "frontmatter : clé invalide ou interne à Kura (kura_*).")
        if not isinstance(value, str | int | float):
            raise OpError("invalid_argument", f"frontmatter.{key} : texte, nombre ou booléen attendu.")
        text = str(value).lower() if isinstance(value, bool) else str(value)
        same = "(CASE WHEN {0}.type IN ('true', 'false') THEN {0}.type ELSE CAST({0}.value AS TEXT) END) = ?"
        conds.append(
            "EXISTS (SELECT 1 FROM json_each(n.frontmatter_json) e WHERE e.key = ? AND CASE WHEN e.type = 'array' "  # noqa: S608
            f"THEN EXISTS (SELECT 1 FROM json_each(e.value) v WHERE {same.format('v')}) ELSE {same.format('e')} END)"
        )
        params += [key, text, text]
    return conds, params


def _clamp(value: object, default: int, lo: int, hi: int, name: str) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool):
        raise OpError("invalid_argument", f"{name} doit être un entier.")
    return max(lo, min(hi, value))


class Operations:
    def __init__(self, svc: Services) -> None:
        self.svc = svc

    # -- helpers ------------------------------------------------------------------------
    @property
    def limits(self):  # type: ignore[no-untyped-def]
        return self.svc.settings.limits

    def _resolve(self, path: object) -> tuple[str, Any]:
        try:
            return self.svc.vault.resolve(path)
        except paths.InvalidPath as e:
            raise OpError("invalid_path", f"Chemin invalide : {e.reason}.") from None
        except paths.PathNotFound:
            raise not_found() from None

    def _read(self, rel: str, disk: Any) -> NoteFile:
        try:
            return self.svc.vault.read_disk(rel, disk)
        except (paths.PathError, FileTooLarge):
            raise not_found() from None

    def _visible(self, p: Principal, path: object) -> NoteFile:
        rel, disk = self._resolve(path)
        nf = self._read(rel, disk)
        if not policy.visibility(p.scope, nf.facts()).allowed:
            raise not_found()
        return nf

    def _obsidian_uri(self, rel: str) -> str | None:
        """Lien ``obsidian://`` d'une note du vault principal (E86) ; None sans ``vault.obsidian_name``."""
        name = self.svc.runtime.obsidian_name()
        if not name or paths.split_source(rel)[0] != paths.PRIMARY_SOURCE:
            return None
        return f"obsidian://open?vault={quote(name, safe='')}&file={quote(rel[:-3], safe='')}"

    def _category_name(self, p: Principal, raw: object) -> str | None:
        """Catégorie qui fait foi pour une valeur de kura_category (nom canonique ; None = non classée)."""
        key = policy.note_key(p.scope, raw)
        return None if key == UNCLASSIFIED else self.svc.categories.canonical(key)

    def _summary(self, p: Principal, nf: NoteFile) -> dict[str, Any]:
        data = nf.parsed.frontmatter or {}
        from kura.indexer import note_title

        return {
            "path": nf.rel,
            "id": str(data[policy.F_ID]) if data.get(policy.F_ID) is not None else None,
            "title": note_title(nf.rel, data, nf.parsed.body),
            "category": self._category_name(p, data.get(policy.F_CATEGORY)),
            "etag": nf.etag,
        }

    def _scope_sql(self, p: Principal) -> tuple[str, list[Any]]:
        """Filtre SQL des notes visibles : préfiltre sur les catégories lisibles, puis la fonction de
        politique (seule juge) pour chaque ligne candidate."""
        keys = p.scope.keys("read")
        if not keys:
            return "0", []
        visible = f"kura_visible(?, {note_row_facts_sql()}) = 1"
        if UNCLASSIFIED in keys:  # les non classées ne se préfiltrent pas par catégorie
            return visible, [p.scope.to_json()]
        readable = keys & p.scope.catalog
        # Une note d'une catégorie remplacée se juge sur la catégorie qui la remplace (E70).
        cats = sorted(readable | {old for old, new in p.scope.replaced if new in readable})
        if not cats:
            return "0", []
        marks = ",".join("?" for _ in cats)
        return f"lower(n.sensitivity) IN ({marks}) AND {visible}", [*cats, p.scope.to_json()]

    def _key_of_category(self, category: str | None) -> str:
        """Clé de droits d'une catégorie de dossier (ou de note) ; None / hors catalogue → non classée."""
        if category is None or self.svc.categories.canonical(category) is None:
            return UNCLASSIFIED
        return category.lower()

    def _log_change(
        self, kind: str, path: str, p: Principal, *, old_path: str | None = None, category: str | None = None
    ) -> None:
        self.svc.db.execute(
            "INSERT INTO change_log (ts, kind, path, old_path, category, token_name) VALUES (?,?,?,?,?,?)",
            (iso(), kind, path, old_path, category, p.name),
        )

    def _extra_protected(self) -> frozenset[str]:
        return frozenset(self.svc.runtime.protected_fields())

    def _protected(self) -> frozenset[str]:
        """Champs protégés, pour l'information des agents : ``kura_*`` en bloc, puis les champs nommés."""
        return policy.PROTECTED_FIELDS | self._extra_protected() | {f"{policy.KURA_PREFIX}*"}

    def _sources_of(self, p: Principal) -> list[dict[str, Any]]:
        out = []
        for v in self.svc.vault.all():
            if v.name not in p.scope.sources:
                continue
            out.append(
                {
                    "name": v.name,
                    "prefix": "" if v.name == paths.PRIMARY_SOURCE else f"{v.name}:",
                    "description": v.description
                    or ("vault Obsidian principal" if v.name == paths.PRIMARY_SOURCE else ""),
                    "writable": v.writable and p.scope.any("write"),
                }
            )
        return out

    # -- lecture ------------------------------------------------------------------------
    def whoami(self, p: Principal) -> OpResult:
        rem = self.svc.limiter.remaining(
            p.token_id, p.limits.rate_per_min, p.limits.rate_per_day, p.limits.bytes_per_hour
        )
        s = p.scope
        roles = [r.name for r in self.svc.roles.list() if r.id in set(self.svc.roles.of_token(p.token_id))]
        return OpResult(
            {
                "token": p.name,
                "agent": p.agent,
                "llm": p.llm,
                "roles": roles,
                "rights": self._rights_table(p),
                "capabilities": {c: (c in s.caps) for c in policy.CAPS},
                "path_allow": list(s.path_allow) or ["(tout le vault)"],
                "path_deny": list(s.path_deny),
                "projects_allow": None if s.projects_allow is None else sorted(s.projects_allow),
                "tools": sorted(policy.allowed_tools(s)),
                "inbox_dir": self.svc.runtime.inbox_dir(),
                "sources": self._sources_of(p),
                "path_syntax": "Vault principal : chemin nu ('Dossier/Note.md'). "
                "Autre source : 'source:Dossier/Note.md' (liste ci-dessus).",
                "limits": {
                    "requests_per_minute": p.limits.rate_per_min,
                    "requests_per_day": p.limits.rate_per_day,
                    "bytes_per_hour": p.limits.bytes_per_hour,
                    "search_max_results": self.limits.search_max_results,
                    "list_max": self.limits.list_max,
                    "read_max_bytes": self.limits.read_max_bytes,
                },
                "remaining": rem,
                "expires_at": p.expires_at,
                "server": f"kura {__version__}",
            }
        )

    def _rights_table(self, p: Principal) -> dict[str, list[str]]:
        """Droits du jeton par catégorie (nom canonique ; « (non classée) » pour les non classées)."""
        out: dict[str, list[str]] = {}
        for c in self.svc.categories.list():
            rights = [r for r in policy.RIGHTS if p.scope.has(c.name.lower(), r)]
            if rights:
                out[c.name] = rights
        unc = [r for r in policy.RIGHTS if p.scope.has(UNCLASSIFIED, r)]
        if unc:
            out["(non classée)"] = unc
        return out

    def get_coherence_rules(self, p: Principal) -> OpResult:
        prot = tuple(sorted(self._protected()))
        return OpResult(coherence.rules(policy.allowed_tools(p.scope), prot))

    def get_guide(self, p: Principal) -> OpResult:
        nf = self.svc.vault.read_guide()
        if nf is None or nf.text is None or policy.in_hidden_dir(p.scope, nf.rel):  # E94
            where = " ou ".join(f"« {g} »" for g in self.svc.vault.guide_candidates())
            raise OpError("not_found", f"Guide introuvable : note attendue à {where}.")
        return OpResult({"path": nf.rel, "etag": nf.etag, "content": nf.parsed.body if nf.parsed.ok else nf.text})

    def list_categories(self, p: Principal) -> OpResult:
        """Catalogue des catégories (E50) : Kura en est propriétaire. ``your_rights`` = droits de ce jeton."""
        cats = [
            c.public() | {"your_rights": [r for r in policy.RIGHTS if p.scope.has(c.name.lower(), r)]}
            for c in self.svc.categories.exposed()
        ]
        return OpResult(
            {
                "categories": cats,
                "unclassified_rights": [r for r in policy.RIGHTS if p.scope.has(UNCLASSIFIED, r)],
                "rule": "Seul le classifier attribue une catégorie. Une note créée prend la catégorie de son dossier "
                "(sinon : non classée). Les noms se comparent sans tenir compte de la casse. Le niveau est "
                "indicatif. replaced_by : catégorie qui remplace celle-ci (migration par le classifier).",
            }
        )

    def folder_tree(self, p: Principal) -> list[dict[str, Any]]:
        """Dossiers dont le jeton peut voir le NOM (E53), avec catégorie, dates et création possible."""
        assigned = self.svc.folders.assigned()
        where, params = self._scope_sql(p)
        counts: dict[str, int] = {}
        dates: dict[str, list[str | None]] = {}
        for path, created, updated in self.svc.db.fetchall(
            f"SELECT n.path, n.created_ts, n.updated_ts FROM notes n WHERE {where}",  # noqa: S608 - fragments SQL constants
            params,
        ):
            folder = folder_of(path)
            counts[folder] = counts.get(folder, 0) + 1
            cur: str | None = folder
            while cur and not cur.endswith(":"):
                d = dates.setdefault(cur, [None, None])
                if created and (d[0] is None or created < d[0]):
                    d[0] = created
                if updated and (d[1] is None or updated > d[1]):
                    d[1] = updated
                cur = parent_of(cur)
        with_notes = set(dates)
        out = []
        tree_cap = "tree" in p.scope.caps
        for folder in sorted(set(self.svc.indexer.dirs) | with_notes):
            try:
                source, _local = paths.split_source(folder)
            except paths.InvalidPath:
                continue
            cat, _origin = effective(folder, assigned)
            if not policy.folder_visibility(p.scope, folder, cat, folder in with_notes).allowed:
                continue
            v = self.svc.vault.get(source)
            can_create = bool(v is not None and v.writable and p.scope.has(self._key_of_category(cat), "create"))
            first, last = dates.get(folder, [None, None])
            out.append(
                {
                    "path": folder,
                    "category": self.svc.categories.canonical(cat) if cat else None,
                    "notes": counts.get(folder, 0),
                    "created_at": first,
                    "updated_at": last,
                    "can_create": can_create,
                    "can_create_subfolder": can_create and tree_cap,
                }
            )
        return out

    def list_folders(self, p: Principal, source: object = None) -> OpResult:
        tree = self.folder_tree(p)
        if source is not None:
            src = _str_arg("source", source, max_len=32)
            tree = [f for f in tree if paths.split_source(f["path"])[0] == src]
        limit = 2000
        return OpResult(
            {
                "folders": tree[:limit],
                "truncated": len(tree) > limit,
                "inbox_dir": self.svc.runtime.inbox_dir(),
                "rule": "Seuls les dossiers que ce jeton peut voir sont listés. create_note(folder=…) écrit dans un "
                "dossier où can_create est vrai ; la note prend la catégorie du dossier. can_create_subfolder : tu "
                "peux créer un sous-dossier (jamais au premier niveau). Sans folder, la note va dans l'Inbox (à "
                "éviter). Dates : created_at / updated_at des notes visibles du dossier (UTC).",
            }
        )

    def read_note(self, p: Principal, path: object = None, id: object = None, section: object = None) -> OpResult:
        if (path is None) == (id is None):
            raise OpError("invalid_argument", "Fournir path OU id (un seul).")
        if id is not None:
            ident = _str_arg("id", id, max_len=100)
            nf = None
            for row in self.svc.db.fetchall("SELECT path FROM notes WHERE id = ? ORDER BY path", (ident,)):
                try:
                    cand = self._visible(p, row[0])
                except OpError:
                    continue
                if (cand.parsed.frontmatter or {}).get(policy.F_ID) is not None and str(
                    cand.parsed.frontmatter[policy.F_ID]  # type: ignore[index]
                ) == ident:
                    nf = cand
                    break
            if nf is None:
                raise not_found()
        else:
            nf = self._visible(p, path)
        body = nf.parsed.body
        out = self._summary(p, nf)
        out["frontmatter"] = jsonable(policy.public_frontmatter(nf.parsed.frontmatter or {}))
        if "classify" in p.scope.caps:  # le classifier reçoit l'empreinte et son bloc (E70)
            out["hash"] = nf.class_hash
            out["kura"] = self._kura_block(nf)
        out["obsidian_uri"] = self._obsidian_uri(nf.rel)
        out["sections"] = md.h2_titles(body)
        out["size"] = nf.size
        if section is not None:
            title = _str_arg("section", section, max_len=500, single_line=True)
            secs = md.find_sections(body, title, 2)
            if not secs:
                raise OpError("invalid_argument", "Section absente (voir la liste sections).")
            content = "\n".join(md.section_text(body, s) for s in secs)
            out["section"] = title
        else:
            content = body
        if len(content.encode("utf-8")) > self.limits.read_max_bytes:
            raise OpError(
                "invalid_argument",
                f"Note trop volumineuse (> {self.limits.read_max_bytes} octets) : lire par section.",
            )
        out["content"] = content
        if section is None:  # lecture complète : remplacer tout le corps devient possible (E98)
            self.svc.full_reads.remember(p.token_id, nf.rel, body_etag(nf.etag))
        return OpResult(out, reads=[nf.rel], touched=[nf.rel])

    def search_notes(
        self,
        p: Principal,
        query: object,
        limit: object = 10,
        path_prefix: object = None,
        type: object = None,
        project: object = None,
        frontmatter: object = None,
        *,
        archives: bool = False,
    ) -> OpResult:
        """Recherche dans les notes actives, ou SEULEMENT dans les archives (``archives``, E89)."""
        q = _str_arg("query", query, max_len=200).strip()
        fts = _fts_query(q)
        if not fts:
            raise OpError("invalid_argument", "Requête vide.")
        lim = _clamp(limit, 10, 1, self.limits.search_max_results, "limit")
        where, params = self._scope_sql(p)
        extra, eparams = [], []
        if path_prefix:
            try:
                prefix = paths.validate_rel(_str_arg("path_prefix", path_prefix, max_len=512).rstrip("/"))
            except paths.InvalidPath as e:
                raise OpError("invalid_path", f"Préfixe invalide : {e.reason}.") from None
            prefix = _folder_prefix(prefix)
            extra.append("substr(n.path, 1, ?) = ?")
            eparams += [len(prefix), prefix]
        if type is not None:
            extra.append("n.type = ?")
            eparams.append(_str_arg("type", type, max_len=50))
        if project is not None:
            extra.append("EXISTS (SELECT 1 FROM json_each(n.projects) WHERE json_each.value = ?)")
            eparams.append(_str_arg("project", project, max_len=100))
        fm_conds, fm_params = frontmatter_filter(frontmatter)
        extra += fm_conds
        eparams += fm_params
        globs = dumps(list(self.svc.runtime.archive_dirs()))
        extra.append("kura_archived(?, n.path) = ?")
        eparams += [globs, int(archives)]
        extra_sql = "".join(f" AND {e}" for e in extra)
        # CTE matérialisée : bm25()/snippet() sont évalués dans le contexte FTS (pas d'aplatissement
        # dans l'agrégat) ; le filtre de visibilité est DANS la requête FTS, avant tri et LIMIT.
        sql = (
            "WITH hits AS MATERIALIZED ("  # noqa: S608 - fragments SQL constants, valeurs paramétrées
            "  SELECT c.path AS path, n.title AS title, n.sensitivity AS sensitivity, n.type AS type, "
            "  n.projects AS projects, n.id AS id, n.updated AS updated, n.size AS size, n.mtime AS mtime, "
            "  c.heading_path AS heading_path, snippet(chunks_fts, 2, '', '', '…', 48) AS snip, "
            "  bm25(chunks_fts, 4.0, 2.0, 1.0) AS score "
            "  FROM chunks_fts JOIN chunks c ON c.rid = chunks_fts.rowid JOIN notes n ON n.path = c.path "
            f"  WHERE chunks_fts MATCH ? AND {where}{extra_sql}"
            ") SELECT path, title, sensitivity, type, projects, id, updated, size, mtime, heading_path, snip, "
            "MIN(score) AS score FROM hits GROUP BY path ORDER BY score LIMIT ?"
        )
        try:
            rows = self.svc.db.fetchall(sql, [fts, *params, *eparams, lim])
        except Exception as e:  # requête FTS refusée par SQLite
            if "fts5" in str(e).lower() or "syntax" in str(e).lower():
                raise OpError("invalid_argument", "Requête non interprétable.") from None
            raise
        results = []
        max_snip = self.limits.snippet_max_chars
        for r in rows:
            if not self._fresh_and_visible(p, r):
                continue
            snip = (r["snip"] or "").replace("\n", " ").strip()
            results.append(
                {
                    "path": r["path"],
                    "id": r["id"],
                    "title": r["title"],
                    "category": self._category_name(p, r["sensitivity"]),
                    "type": r["type"],
                    "projects": projects_of(r["projects"]),
                    "section": r["heading_path"] or None,
                    "snippet": snip[:max_snip],
                    "score": round(-float(r["score"]), 3),
                    "updated": r["updated"],
                }
            )
        paths_ = [x["path"] for x in results]
        out: dict[str, Any] = {"query": q, "scope": "archives" if archives else "active"}
        out |= {"results": results, "count": len(results)}
        if not archives:
            # Même requête côté archives, en nombre seulement : l'agent sait s'il vaut la peine d'y chercher.
            n = self.svc.db.scalar(
                "SELECT COUNT(DISTINCT c.path) FROM chunks_fts JOIN chunks c ON c.rid = chunks_fts.rowid "  # noqa: S608
                f"JOIN notes n ON n.path = c.path WHERE chunks_fts MATCH ? AND {where}{extra_sql}",
                [fts, *params, *eparams[:-1], 1],
            )
            out["archived_matches"] = int(n or 0)
        return OpResult(out, snippets=paths_, touched=paths_)

    def _fresh_and_visible(self, p: Principal, row: Any) -> bool:
        """Garde-fou contre un index en retard (< rescan) : si le fichier a changé depuis
        l'indexation, on le réindexe et on écarte le résultat s'il n'est plus visible."""
        rel = row["path"]
        try:
            disk = self.svc.vault.disk_of(rel)
            st = os.lstat(disk)
        except (paths.PathError, OSError):
            self.svc.indexer.index_path(rel)
            return False
        if st.st_mtime_ns == row["mtime"] and st.st_size == row["size"]:
            return True
        self.svc.indexer.index_path(rel)
        where, params = self._scope_sql(p)
        return bool(self.svc.db.scalar(f"SELECT 1 FROM notes n WHERE n.path = ? AND {where}", [rel, *params]))  # noqa: S608 - fragments SQL constants, valeurs paramétrées

    def list_notes(
        self,
        p: Principal,
        folder: object = "",
        recursive: object = False,
        limit: object = 50,
        cursor: object = None,
        frontmatter: object = None,
    ) -> OpResult:
        folder_s = _str_arg("folder", folder, max_len=512, required=False).rstrip("/")
        try:
            folder_s = paths.validate_rel(folder_s, allow_empty=True)
        except paths.InvalidPath as e:
            raise OpError("invalid_path", f"Dossier invalide : {e.reason}.") from None
        try:
            _src, folder_local = paths.split_source(folder_s)
        except paths.InvalidPath as e:
            raise OpError("invalid_path", f"Dossier invalide : {e.reason}.") from None
        if folder_local and paths.dir_excluded(folder_local, p.scope.exclude):
            raise OpError("invalid_path", "Dossier exclu.")
        if not isinstance(recursive, bool):
            raise OpError("invalid_argument", "recursive doit être un booléen.")
        lim = _clamp(limit, 50, 1, self.limits.list_max, "limit")
        after = self._decode_cursor(cursor)
        prefix = _folder_prefix(folder_s)
        where, params = self._scope_sql(p)
        cond = [where]
        cparams: list[Any] = list(params)
        if prefix:
            cond.append("substr(n.path, 1, ?) = ?")
            cparams += [len(prefix), prefix]
        else:  # racine = vault principal seul (les sources se listent avec 'nom:')
            cond.append(PRIMARY_ONLY_SQL)
        fm_conds, fm_params = frontmatter_filter(frontmatter)
        cond += fm_conds
        cparams += fm_params
        direct = "instr(substr(n.path, ?), '/') = 0"
        sql_items = (
            f"SELECT n.path, n.title, n.type, n.updated FROM notes n WHERE {' AND '.join(cond)}"  # noqa: S608 - fragments SQL constants, valeurs paramétrées
            + ("" if recursive else f" AND {direct}")
            + " AND n.path > ? ORDER BY n.path LIMIT ?"
        )
        iparams = [*cparams, *([] if recursive else [len(prefix) + 1]), after, lim + 1]
        rows = self.svc.db.fetchall(sql_items, iparams)
        items = [{"path": r[0], "title": r[1], "type": r[2], "updated": r[3]} for r in rows[:lim]]
        next_cursor = self._encode_cursor(items[-1]["path"]) if len(rows) > lim else None
        folders: list[str] = []
        if not cursor:
            deep = self.svc.db.fetchall(
                f"SELECT n.path FROM notes n WHERE {' AND '.join(cond)} AND instr(substr(n.path, ?), '/') > 0",  # noqa: S608 - fragments SQL constants, valeurs paramétrées
                [*cparams, len(prefix) + 1],
            )
            seen = {prefix + r[0][len(prefix) :].split("/", 1)[0] for r in deep}
            folders = sorted(seen)
            if not prefix:  # racine : les sources annexes visibles apparaissent comme dossiers
                folders += [f"{v.name}:" for v in self.svc.vault.all()[1:] if v.name in p.scope.sources]
        return OpResult({"folder": folder_s, "items": items, "folders": folders, "next_cursor": next_cursor})

    @staticmethod
    def _encode_cursor(path: str) -> str:
        return base64.urlsafe_b64encode(path.encode()).decode().rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: object) -> str:
        """Curseur de pagination (chemin de la dernière note de la page précédente) ; vide = début."""
        if not cursor:
            return ""
        raw_cursor = _str_arg("cursor", cursor, max_len=2000)
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", raw_cursor):
                raise ValueError
            after = base64.urlsafe_b64decode(raw_cursor + "=" * (-len(raw_cursor) % 4)).decode()
            paths.validate_rel(after)
        except (binascii.Error, UnicodeDecodeError, ValueError, paths.InvalidPath):
            raise OpError("invalid_argument", "Curseur invalide.") from None
        return after

    # -- écriture -------------------------------------------------------------------------
    def _check_etag(self, expected: object) -> str:
        if not isinstance(expected, str) or not ETAG_RE.match(expected):
            raise OpError("conflict", "expected_etag manquant ou invalide : relire la note (read_note).")
        return expected

    def _write(
        self,
        p: Principal,
        path: object,
        expected_etag: object,
        tool: str,
        request_id: str,
        mutate: Callable[[NoteFile], str],
        *,
        check_etag: bool = True,
        may_change: frozenset[str] = frozenset(),
        right: str = "write",
    ) -> OpResult:
        """Écriture en place : droits, etag, champs protégés (E62, E70), ``updated`` / ``kura_last_editor``
        posés par Kura (E63, E70), écriture atomique, index, commit. ``may_change`` : champs protégés que
        l'opération a le droit de changer."""
        if check_etag:
            self._check_etag(expected_etag)
        rel, disk = self._resolve(path)
        with self.svc.vault.lock(rel):
            nf = self._read(rel, disk)
            d = policy.write_access(p.scope, nf.facts(), right)
            if not d.allowed:
                if d.code is policy.Code.NOT_FOUND:
                    raise not_found()
                raise OpError("forbidden", d.reason[:1].upper() + d.reason[1:] + ".")
            if not self.svc.vault.is_writable(rel):
                raise OpError("forbidden", "Source en lecture seule.")
            # Corps ou front matter : seule la moitié de l'etag qui concerne l'écriture compte (E83).
            part = meta_etag if right == "meta" else body_etag
            if check_etag and part(nf.etag) != part(str(expected_etag)):
                raise OpError("conflict", "La note a changé depuis la lecture : relire puis refaire la modification.")
            knew_all = self.svc.full_reads.knows(p.token_id, rel, body_etag(nf.etag))
            new_text = mutate(nf)
            try:
                new_text = fmod.update_text(new_text, {"updated": fm_now(), policy.F_LAST_EDITOR: p.name})
            except ValueError:
                raise OpError("internal", "Front matter non sérialisable.") from None
            self._assert_protected_unchanged(nf, new_text, policy.KURA_STAMPED | may_change)
            data = new_text.encode("utf-8")
            if len(data) > MAX_NOTE_BYTES:
                raise OpError("invalid_argument", "La note dépasserait la taille maximale.")
            self.svc.vault.atomic_write(disk, data)
            written = self.svc.vault.read_disk(rel, disk)
            self.svc.indexer.index_note(written)
            if knew_all:  # l'agent connaissait tout le corps, plus sa propre modification (E98)
                self.svc.full_reads.remember(p.token_id, rel, body_etag(written.etag))
            sha, warning = self.svc.git_for(rel).commit_agent_write(
                disk, token_name=p.name, token_id=p.token_id, tool=tool, request_id=request_id
            )
        out: dict[str, Any] = {"path": rel, "etag": written.etag, "commit": sha}
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[rel], commit=sha)

    def _assert_protected_unchanged(self, before: NoteFile, after_text: str, allowed: frozenset[str]) -> None:
        """Garde-fou final (E62, E70) : aucun champ protégé (dont tout ``kura_*``) n'est créé, modifié ou
        supprimé, quel que soit le chemin pris. ``allowed`` : champs que l'opération a le droit de changer."""
        old = before.parsed.frontmatter or {}
        new = fmod.parse(after_text).frontmatter
        if new is None:
            raise OpError("internal", "Front matter invalide après modification.")
        extra = self._extra_protected()
        for k in sorted(set(old) | set(new)):
            if k in allowed or not policy.is_protected(k, extra):
                continue
            if jsonable(old.get(k)) != jsonable(new.get(k)):
                raise OpError("forbidden", f"Champ protégé (gardé par Kura) : {k}.")

    def edit_note(
        self,
        p: Principal,
        path: object,
        old_text: object,
        new_text: object,
        expected_etag: object,
        request_id: str,
        content: object = None,
    ) -> OpResult:
        """Remplace une occurrence (``old_text`` → ``new_text``) ou tout le corps (``content``, E81)."""
        if content is not None:
            if old_text is not None or new_text is not None:
                raise OpError(
                    "invalid_argument", "content remplace tout le corps : ne pas fournir old_text / new_text."
                )
            whole = _str_arg("content", content, max_len=MAX_INPUT_CHARS)
            if not whole.strip():
                raise OpError("invalid_argument", "content est vide : pour supprimer la note, utiliser delete_note.")

            def replace_all(nf: NoteFile) -> str:
                # E98 : seul un agent qui a lu tout le corps, dans cette version, peut le remplacer.
                if not self.svc.full_reads.knows(p.token_id, nf.rel, body_etag(nf.etag)):
                    raise OpError(
                        "invalid_argument",
                        "Remplacer tout le corps exige d'avoir lu la note EN ENTIER dans sa version actuelle "
                        "(read_note sans section) : relis-la, puis recommence. Pour une modification ciblée : "
                        "old_text / new_text, replace_section ou append_to_note.",
                    )
                # Toujours une ligne vide avant le corps : un corps qui commence par « --- » reste du corps.
                return f"{nf.parsed.fm_block}\n" + whole.lstrip("\r\n").rstrip("\n") + "\n"

            return self._write(p, path, expected_etag, "edit_note", request_id, replace_all)
        if new_text is None:
            raise OpError("invalid_argument", "Fournir old_text et new_text, ou content (tout le corps).")
        old = _str_arg("old_text", old_text, max_len=MAX_INPUT_CHARS)
        new = _str_arg("new_text", new_text, max_len=MAX_INPUT_CHARS, required=False)

        def mutate(nf: NoteFile) -> str:
            body = nf.parsed.body
            n = body.count(old)
            if n != 1:
                raise OpError("invalid_argument", f"old_text doit apparaître exactement une fois (trouvé {n} fois).")
            return nf.parsed.fm_block + body.replace(old, new, 1)

        return self._write(p, path, expected_etag, "edit_note", request_id, mutate)

    def replace_section(
        self, p: Principal, path: object, heading: object, content: object, expected_etag: object, request_id: str
    ) -> OpResult:
        h = _str_arg("heading", heading, max_len=500, single_line=True).strip()
        h = _heading_text(h)
        if not h:
            raise OpError("invalid_argument", "heading vide.")
        c = _str_arg("content", content, max_len=MAX_INPUT_CHARS, required=False)

        def mutate(nf: NoteFile) -> str:
            body = nf.parsed.body
            secs = md.find_sections(body, h, 2)
            if not secs:
                raise OpError("invalid_argument", "Titre ## absent (voir sections dans read_note).")
            if len(secs) > 1:
                raise OpError("invalid_argument", f"Titre ambigu ({len(secs)} sections portent ce nom).")
            return nf.parsed.fm_block + md.replace_section_content(body, secs[0], c)

        return self._write(p, path, expected_etag, "replace_section", request_id, mutate)

    def append_to_note(
        self, p: Principal, path: object, content: object, expected_etag: object, heading: object, request_id: str
    ) -> OpResult:
        c = _str_arg("content", content, max_len=MAX_INPUT_CHARS)
        h = None
        if heading is not None:
            h = _str_arg("heading", heading, max_len=500, single_line=True).strip()
            h = _heading_text(h)
            if not h:
                raise OpError("invalid_argument", "heading vide.")

        def mutate(nf: NoteFile) -> str:
            body = nf.parsed.body
            if h is None:
                return nf.parsed.fm_block + md.append_end(body, c)
            secs = md.find_sections(body, h, 2)
            if len(secs) > 1:
                raise OpError("invalid_argument", f"Titre ambigu ({len(secs)} sections portent ce nom).")
            if not secs:
                return nf.parsed.fm_block + md.append_section(body, h, c)
            return nf.parsed.fm_block + md.append_to_section(body, secs[0], c)

        return self._write(p, path, expected_etag, "append_to_note", request_id, mutate)

    def update_frontmatter(
        self, p: Principal, path: object, fields: object, expected_etag: object, request_id: str
    ) -> OpResult:
        if not isinstance(fields, dict):
            raise OpError("invalid_argument", "fields doit être un objet.")

        def mutate(nf: NoteFile) -> str:
            d = policy.frontmatter_update(fields, self._extra_protected())
            if not d.allowed:
                raise OpError(d.code.value, d.reason[:1].upper() + d.reason[1:] + ".")
            assert nf.text is not None
            try:
                return fmod.update_text(nf.text, dict(fields))
            except ValueError:
                raise OpError("invalid_argument", "Valeurs non sérialisables.") from None

        res = self._write(p, path, expected_etag, "update_frontmatter", request_id, mutate, right="meta")
        if "title" in fields:
            res.data["guidance"] = [
                "Le nom du fichier n'a pas changé : rename_note change le titre, le fichier et les liens (C10)."
            ]
        return res

    def _visible_folders(self, p: Principal) -> dict[str, dict[str, Any]]:
        return {f["path"]: f for f in self.folder_tree(p)}

    def _target_folder(
        self, p: Principal, target: Vault, dest: str, visible: dict[str, dict[str, Any]]
    ) -> tuple[list[str], Any]:
        """Dossier cible d'une création ou d'un déplacement (E52, E64) : un dossier visible, ou de
        nouveaux sous-dossiers (capacité Arborescence) sous un dossier visible, jamais au premier niveau.
        Renvoie (dossiers à créer, chemin disque s'il existe déjà)."""
        local = target.local(dest)
        if dest in visible:
            try:
                return [], paths.safe_resolve(target.root, local, expect="dir")
            except paths.PathError:
                raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).") from None
        # Dossier absent ou invisible : seul un dossier ABSENT peut être créé (un dossier existant
        # mais invisible reste introuvable, sans dire qu'il existe).
        try:
            paths.safe_resolve(target.root, local, expect="dir")
            exists = True
        except paths.PathError:
            exists = False
        if exists or "tree" not in p.scope.caps:
            raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
        parts = local.split("/")
        ancestor = None
        for i in range(len(parts) - 1, 0, -1):
            cand = target.canon("/".join(parts[:i]))
            if cand in visible:
                ancestor = i
                break
        if ancestor is None:
            raise OpError(
                "forbidden",
                "Création de dossier refusée : uniquement sous un dossier visible (jamais au premier niveau).",
            )
        new_parts = parts[ancestor:]
        if len(new_parts) > MAX_NEW_FOLDER_LEVELS:
            raise OpError("invalid_argument", f"Au plus {MAX_NEW_FOLDER_LEVELS} niveaux de dossiers créés d'un coup.")
        for part in new_parts:
            if part.startswith(".") or len(part) > 100 or _SLUG_BAD.search(part):
                raise OpError("invalid_path", f"Nom de dossier invalide : {part!r}.")
        if paths.dir_excluded(local, p.scope.exclude) or not policy.folder_in_scope(p.scope, dest).allowed:
            raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
        return [target.canon("/".join(parts[: ancestor + j + 1])) for j in range(len(new_parts))], None

    def _make_folders(self, p: Principal, target: Vault, dest: str, to_create: list[str]) -> Any:
        if not to_create:
            return paths.safe_resolve(target.root, target.local(dest), expect="dir")
        try:
            created, disk = target.ensure_dir(target.local(dest))
        except paths.PathError:
            raise OpError("invalid_path", "Dossier impossible à créer.") from None
        for folder in created:
            self._log_change("folder_created", folder, p)
        self.svc.indexer.dirs = self.svc.indexer.dirs | frozenset(created)
        return disk

    def _parse_folder(self, folder: object, source: str | None = None) -> tuple[str, str]:
        dest = _str_arg("folder", folder, max_len=512, required=False, single_line=True).strip().rstrip("/")
        try:
            fsrc, flocal = paths.split_source(dest)
            flocal = paths.validate_rel(flocal)
        except paths.InvalidPath as e:
            raise OpError("invalid_path", f"Dossier invalide : {e.reason}.") from None
        if source is not None and fsrc != source:
            raise OpError("invalid_argument", "folder et source désignent deux sources différentes.")
        return fsrc, paths.join_source(fsrc, flocal)

    def _category_for_new(self, p: Principal, folder: str) -> str | None:
        """Catégorie d'une note créée dans ``folder`` : héritée du dossier (E62), None = non classée.
        Lève ``forbidden`` sans droit de création sur cette catégorie."""
        inherited, _o = effective(folder, self.svc.folders.assigned())
        inherited = self.svc.categories.canonical(inherited) if inherited else None
        # Catégorie de dossier remplacée : la note prend celle qui la remplace (E70).
        key = policy.note_key(p.scope, inherited) if inherited else UNCLASSIFIED
        d = policy.create_access(p.scope, key)
        if not d.allowed:
            raise OpError(d.code.value, d.reason[:1].upper() + d.reason[1:] + ".")
        return None if key == UNCLASSIFIED else self.svc.categories.canonical(key)

    @staticmethod
    def _kura_fields(p: Principal, note_id: str, now: str, category: str | None) -> dict[str, Any]:
        """Champs posés par Kura sur une note créée par un agent (E62, E63, E70)."""
        out: dict[str, Any] = {"created": now, "updated": now, policy.F_ID: note_id}
        if category:
            out[policy.F_CATEGORY] = category
        return out | {policy.F_AGENT_EDIT: True, policy.F_AUTHOR: "ai", policy.F_LAST_EDITOR: p.name}

    def create_note(
        self,
        p: Principal,
        title: object,
        content: object,
        type: object,
        projects: object,
        domain: object,
        tags: object,
        request_id: str,
        source: object = None,
        folder: object = None,
        frontmatter: object = None,
    ) -> OpResult:
        """Création (E52, E62, E70) : la catégorie est celle du DOSSIER (héritée), sinon « non classée ».
        ``frontmatter`` : clés libres en plus (hors kura_* et champs protégés)."""
        t = _str_arg("title", title, max_len=200, single_line=True).strip()
        if not t:
            raise OpError("invalid_argument", "title est requis.")
        c = _str_arg("content", content, max_len=MAX_INPUT_CHARS, required=False)
        fields_check: dict[str, object] = {"type": type or "note", "projects": projects or [], "tags": tags or []}
        if domain is not None:
            fields_check["domain"] = domain
        fd = policy.frontmatter_update(fields_check, types=policy.NOTE_TYPES)
        if not fd.allowed:
            raise OpError("invalid_argument", fd.reason[:1].upper() + fd.reason[1:] + ".")
        free: dict[str, Any] = {}
        if frontmatter not in (None, {}):
            if not isinstance(frontmatter, dict):
                raise OpError("invalid_argument", "frontmatter doit être un objet.")
            named = sorted(k for k in frontmatter if k in ("title", "type", "projects", "domain", "tags"))
            if named:
                raise OpError("invalid_argument", f"{', '.join(named)} : passer par le paramètre du même nom.")
            fd = policy.frontmatter_update(frontmatter, self._extra_protected())
            if not fd.allowed:
                raise OpError(fd.code.value, fd.reason[:1].upper() + fd.reason[1:] + ".")
            free = dict(frontmatter)
        projs = list(fields_check["projects"])  # type: ignore[call-overload]
        if p.scope.projects_allow is not None and not set(projs) & p.scope.projects_allow:
            raise OpError("invalid_argument", "projects doit contenir un projet autorisé pour ce jeton.")
        src_arg = _str_arg("source", source, max_len=32, required=False) or None
        src = src_arg or paths.PRIMARY_SOURCE
        dest = ""
        if folder not in (None, ""):
            src, dest = self._parse_folder(folder, src_arg)
        target = self.svc.vault.get(src)
        if target is None or src not in p.scope.sources:
            raise OpError("invalid_argument", "Source inconnue ou non autorisée (voir whoami).")
        if not target.writable:
            raise OpError("forbidden", "Source en lecture seule.")
        to_create: list[str] = []
        if dest:
            to_create, _disk = self._target_folder(p, target, dest, self._visible_folders(p))
            inbox_rel = dest
        else:
            inbox_rel = target.canon(paths.validate_rel(target.inbox_dir()))
        final = self._category_for_new(p, inbox_rel)
        if dest:
            inbox_disk = self._make_folders(p, target, dest, to_create)
        else:
            try:
                inbox_rel, inbox_disk = self.svc.vault.ensure_inbox(src)
            except paths.PathError:
                raise OpError("internal", "Dossier Inbox indisponible.") from None
        note_id = new_id()
        now = fm_now()
        fields: dict[str, Any] = {"title": t, "type": fields_check["type"]}
        if domain is not None:
            fields["domain"] = domain
        if projs:  # pas de liste vide : le champ a quitté les règles du vault (guide des agents 0.2)
            fields["projects"] = projs
        fields |= {
            "status": "active",
            "tags": list(fields_check["tags"]),  # type: ignore[call-overload]
        }
        fields |= free
        fields |= self._kura_fields(p, note_id, now, final)
        data = fmod.render_new(fields, c).encode("utf-8")
        base = safe_filename(t)
        guidance = []
        if not dest:
            guidance.append(
                "Note créée dans l'Inbox : à ranger (classifier, C6). La prochaine fois, choisis le dossier "
                "avec list_folders."
            )
        if final is None:
            guidance.append("Note non classée : le classifier lui attribuera une catégorie (C1).")
        if to_create:
            guidance.append(
                f"Dossier(s) créé(s) : {', '.join(to_create)} (catégorie héritée ; à confirmer par le classifier, C4)."
            )
        for n in range(1, 101):
            name = f"{base}.md" if n == 1 else f"{base}-{n}.md"
            try:
                rel = target.canon(paths.check_note_path(f"{target.local(inbox_rel)}/{name}", p.scope.exclude))
            except paths.PathError:
                raise OpError("invalid_argument", "Titre inutilisable comme nom de fichier.") from None
            if not policy.inbox_path_allowed(p.scope, rel).allowed:
                raise OpError("forbidden", "Ce dossier est hors des dossiers autorisés de ce jeton.")
            with self.svc.vault.lock(rel):
                try:
                    disk = self.svc.vault.create_exclusive(inbox_disk, name, data)
                except FileExistsError:
                    continue
                written = self.svc.vault.read_disk(rel, disk)
                self.svc.indexer.index_note(written)
                self.svc.full_reads.remember(p.token_id, rel, body_etag(written.etag))  # corps écrit par l'agent
                sha, warning = self.svc.git_for(rel).commit_agent_write(
                    disk, token_name=p.name, token_id=p.token_id, tool="create_note", request_id=request_id
                )
            out: dict[str, Any] = {
                "path": rel,
                "id": note_id,
                "etag": written.etag,
                "commit": sha,
                "category": final,
                "obsidian_uri": self._obsidian_uri(rel),
            }
            if warning:
                out["warning"] = warning
            if guidance:
                out["guidance"] = guidance
            return OpResult(out, touched=[rel], commit=sha)
        raise OpError("conflict", "Trop de notes portent déjà ce titre dans ce dossier.")

    def flag_conflict(
        self, p: Principal, path: object, description: object, evidence: object, request_id: str
    ) -> OpResult:
        desc = _str_arg("description", description, max_len=1000)
        ev = _str_arg("evidence", evidence, max_len=2000, required=False) or None
        nf = self._visible(p, path)
        writable = policy.write_access(p.scope, nf.facts()).allowed and self.svc.vault.is_writable(nf.rel)
        commit = None
        warning = None
        etag = nf.etag
        if writable:
            one_line = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", desc).split())
            callout = f"> [!warning] Conflit signalé par {p.name} le {fm_now()} : {one_line}"

            def mutate(cur: NoteFile) -> str:
                body = cur.parsed.body
                secs = md.find_sections(body, "À vérifier", 2)
                if secs:
                    return cur.parsed.fm_block + md.append_to_section(body, secs[0], callout)
                return cur.parsed.fm_block + md.append_section(body, "À vérifier", callout)

            res = self._write(p, nf.rel, None, "flag_conflict", request_id, mutate, check_etag=False)
            commit = res.commit
            warning = res.data.get("warning")
            etag = res.data["etag"]
        cur = self.svc.db.execute(
            "INSERT INTO conflicts (ts, token_id, token_name, path, description, evidence, written_to_note, "
            "commit_sha) VALUES (?,?,?,?,?,?,?,?)",
            (iso(), p.token_id, p.name, nf.rel, desc, ev, int(writable), commit),
        )
        out: dict[str, Any] = {
            "conflict_id": cur.lastrowid,
            "path": nf.rel,
            "written_to_note": writable,
            "commit": commit,
            "etag": etag,
        }
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[nf.rel], commit=commit)

    # -- arborescence : déplacement, suppression (E64) --------------------------------------
    def _resolver(self, p: Principal | None = None) -> Resolver:
        """Résolution des liens sur toutes les notes ; avec ``p``, sans celles qui n'existent pas pour ce jeton
        (catégorie ou dossier jamais exposés aux IA, E94) : un lien vers elles est vu comme cassé."""
        rows = self.svc.db.fetchall("SELECT path, sensitivity FROM notes")
        if p is None:
            return Resolver(r[0] for r in rows)
        s = p.scope
        return Resolver(r[0] for r in rows if not (policy.in_hidden_dir(s, r[0]) or policy.is_hidden_category(s, r[1])))

    def _incoming(self, p: Principal, rel: str, resolver: Resolver | None = None) -> list[dict[str, Any]]:
        """Liens entrants VISIBLES de ``rel`` (les notes invisibles du jeton ne sont jamais citées)."""
        resolver = resolver or self._resolver()
        stem = target_key(rel.rsplit("/", 1)[-1].split(":", 1)[-1])
        hits: dict[str, list[tuple[str, str]]] = {}
        for src, target, kind in self.svc.db.fetchall(
            "SELECT src, target, kind FROM links WHERE target_key = ? AND src <> ?", (stem, rel)
        ):
            found = resolver.resolve(src, target, kind)
            if found and rel in found:
                hits.setdefault(src, []).append((target, kind))
        if not hits:
            return []
        where, params = self._scope_sql(p)
        marks = ",".join("?" for _ in hits)
        rows = self.svc.db.fetchall(
            f"SELECT n.path, n.title FROM notes n WHERE n.path IN ({marks}) AND {where} ORDER BY n.path",  # noqa: S608
            [*hits, *params],
        )
        return [
            {
                "path": r[0],
                "title": r[1],
                "links": [t for t, _k in hits[r[0]]],
                "by_path": any(by_path(t, k) for t, k in hits[r[0]]),
            }
            for r in rows
        ]

    def _check_move(self, p: Principal, nf: NoteFile, right: str, expected_etag: object) -> None:
        d = policy.write_access(p.scope, nf.facts(), right)
        if not d.allowed:
            if d.code is policy.Code.NOT_FOUND:
                raise not_found()
            raise OpError("forbidden", d.reason[:1].upper() + d.reason[1:] + ".")
        if not self.svc.vault.is_writable(nf.rel):
            raise OpError("forbidden", "Source en lecture seule.")
        if nf.etag != expected_etag:
            raise OpError("conflict", "La note a changé depuis la lecture : relire puis recommencer.")

    def move_note(self, p: Principal, path: object, folder: object, expected_etag: object, request_id: str) -> OpResult:
        """Déplace une note dans la même source (droit Déplacement) : nom et catégorie gardés, liens NON
        réécrits (classifier, C5). Dossier cible : visible, ou nouveau sous-dossier (Arborescence)."""
        self._check_etag(expected_etag)
        rel, disk = self._resolve(path)
        source, _local = paths.split_source(rel)
        _fsrc, dest = self._parse_folder(folder, source)
        target = self.svc.vault.get(source)
        assert target is not None
        if dest == folder_of(rel):
            raise OpError("invalid_argument", "La note est déjà dans ce dossier.")
        nf0 = self._read(rel, disk)
        self._check_move(p, nf0, "move", expected_etag)
        to_create, _ = self._target_folder(p, target, dest, self._visible_folders(p))
        before = self._incoming(p, rel)
        dest_disk = self._make_folders(p, target, dest, to_create)
        name = disk.name
        stem, ext = name[:-3], name[-3:]
        with self.svc.vault.lock(rel):
            nf = self._read(rel, disk)
            self._check_move(p, nf, "move", expected_etag)
            for n in range(1, 101):
                fname = name if n == 1 else f"{stem}-{n}{ext}"
                try:
                    new_rel = target.canon(paths.check_note_path(f"{target.local(dest)}/{fname}", p.scope.exclude))
                except paths.PathError:
                    raise OpError("invalid_path", "Chemin cible invalide.") from None
                if not policy.path_in_scope(p.scope, new_rel).allowed:
                    raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
                try:
                    new_disk = target.move_exclusive(disk, dest_disk, fname)
                except FileExistsError:
                    continue
                break
            else:
                raise OpError("conflict", "Trop de notes portent déjà ce nom dans le dossier cible.")
            self.svc.indexer.remove(rel)
            written = self.svc.vault.read_disk(new_rel, new_disk)
            self.svc.indexer.index_note(written)
            sha, warning = self.svc.git_for(new_rel).commit_agent_write(
                new_disk,
                token_name=p.name,
                token_id=p.token_id,
                tool="move_note",
                request_id=request_id,
                removed=(disk,),
            )
        key = policy.note_key(p.scope, nf.facts().category)
        self._log_change("moved", new_rel, p, old_path=rel, category=key)
        broken = [b for b in before if b["by_path"]]
        guidance = []
        if broken:
            guidance.append(
                f"{len(broken)} note(s) visible(s) citent l'ancien chemin : liens cassés à réparer par le "
                "classifier (C5). Les liens [[Nom]] restent valides."
            )
        if fname != name:
            guidance.append(f"Nom déjà pris dans le dossier cible : la note s'appelle maintenant {fname}.")
        folder_cat, _o = effective(dest, self.svc.folders.assigned())
        if self._key_of_category(folder_cat) != key:
            guidance.append("Catégorie de la note différente de celle du dossier : à revoir par le classifier (C3).")
        out: dict[str, Any] = {
            "path": new_rel,
            "old_path": rel,
            "etag": written.etag,
            "commit": sha,
            "links_to_repair": [b["path"] for b in broken],
        }
        if warning:
            out["warning"] = warning
        if guidance:
            out["guidance"] = guidance
        return OpResult(out, touched=[rel, new_rel], commit=sha)

    def delete_note(self, p: Principal, path: object, expected_etag: object, request_id: str) -> OpResult:
        """Suppression (droit Suppression) : la note va dans la corbeille ``.trash`` de sa source
        (récupérable, comme dans Obsidian) ; les liens vers elle ne sont pas retirés (C5)."""
        self._check_etag(expected_etag)
        rel, disk = self._resolve(path)
        target = self.svc.vault.of(rel)
        before = self._incoming(p, rel)
        with self.svc.vault.lock(rel):
            nf = self._read(rel, disk)
            self._check_move(p, nf, "delete", expected_etag)
            try:
                trash = target.trash_dir()
            except (OSError, paths.PathError):
                raise OpError("internal", "Corbeille .trash indisponible.") from None
            name = disk.name
            stem, ext = name[:-3], name[-3:]
            for n in range(1, 1001):
                fname = name if n == 1 else f"{stem} {n}{ext}"
                try:
                    target.move_exclusive(disk, trash, fname)
                except FileExistsError:
                    continue
                break
            else:
                raise OpError("conflict", "Corbeille saturée pour ce nom.")
            self.svc.indexer.remove(rel)
            sha, warning = self.svc.git_for(rel).commit_agent_write(
                disk, token_name=p.name, token_id=p.token_id, tool="delete_note", request_id=request_id
            )
        self._log_change("deleted", rel, p, category=policy.note_key(p.scope, nf.facts().category))
        out: dict[str, Any] = {"path": rel, "trash": f".trash/{fname}", "commit": sha}
        if before:
            out["links_to_repair"] = [b["path"] for b in before]
            out["guidance"] = [
                f"{len(before)} note(s) visible(s) pointent vers la note supprimée : liens à retirer ou "
                "rediriger par le classifier (C5)."
            ]
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[rel], commit=sha)

    # -- classement (capacité Classement, E62, E70) ---------------------------------------
    @staticmethod
    def _kura_block(nf: NoteFile) -> dict[str, Any]:
        d = nf.parsed.frontmatter or {}
        return {
            "category": d.get(policy.F_CATEGORY),
            "confidence": d.get(policy.F_CONFIDENCE),
            "class_source": d.get(policy.F_CLASS_SOURCE),
            "classified_at": jsonable(d.get(policy.F_CLASSIFIED_AT)),
            "author": d.get(policy.F_AUTHOR),
            "last_editor": d.get(policy.F_LAST_EDITOR),
        }

    def list_notes_index(self, p: Principal, cursor: object = None, limit: object = 200) -> OpResult:
        """Index du classifier (E70) : toutes les notes visibles, empreinte et état du classement, paginé."""
        lim = _clamp(limit, 200, 1, 1000, "limit")
        after = self._decode_cursor(cursor)
        where, params = self._scope_sql(p)
        rows = self.svc.db.fetchall(
            "SELECT n.path, n.class_hash, n.sensitivity, n.class_source, n.author, n.mtime FROM notes n "  # noqa: S608
            f"WHERE {where} AND n.path > ? ORDER BY n.path LIMIT ?",
            [*params, after, lim + 1],
        )
        replaced = {c.name.lower(): c.replaced_by for c in self.svc.categories.list() if c.replaced_by}
        items = []
        for path, h, cat, src, author, mtime in rows[:lim]:
            canon = self.svc.categories.canonical(cat) if isinstance(cat, str) else None
            repl = replaced.get(canon.lower()) if canon else None
            items.append(
                {
                    "path": path,
                    "hash": h,
                    "category": canon or cat,
                    "class_source": src,
                    "author": author,
                    "mtime": iso(dt.datetime.fromtimestamp(int(mtime) / 1e9, dt.UTC)) if mtime else None,
                    "replaced_by": repl,
                    "to_classify": canon is None or repl is not None,
                }
            )
        next_cursor = self._encode_cursor(items[-1]["path"]) if len(rows) > lim else None
        return OpResult(
            {
                "items": items,
                "next_cursor": next_cursor,
                "rule": "to_classify : sans catégorie, catégorie hors catalogue ou remplacée (replaced_by). "
                "Comparer hash à ton dernier passage : identique = rien n'a changé depuis.",
            }
        )

    def set_classification(
        self,
        p: Principal,
        path: object,
        category: object,
        confidence: object,
        source: object,
        expected_hash: object,
        request_id: str,
    ) -> OpResult:
        """Pose le classement (E70) : seules les clés kura_category, kura_confidence, kura_class_source et
        kura_classified_at changent ; ni ``updated`` ni ``kura_last_editor``, et l'empreinte reste la même."""
        cat = _str_arg("category", category, max_len=64, single_line=True)
        canon = self.svc.categories.canonical_exposed(cat)
        if canon is None:
            raise OpError("invalid_argument", "Catégorie inconnue (voir list_categories).")
        target = next((c for c in self.svc.categories.list() if c.name == canon), None)
        if target is not None and target.replaced_by:
            raise OpError("invalid_argument", f"Catégorie remplacée par {target.replaced_by} : utiliser celle-ci.")
        if isinstance(confidence, bool) or not isinstance(confidence, int | float) or not 0 <= confidence <= 1:
            raise OpError("invalid_argument", "confidence : nombre entre 0 et 1.")
        if source not in CLASS_SOURCES:
            raise OpError("invalid_argument", f"source : {' ou '.join(CLASS_SOURCES)}.")
        if not isinstance(expected_hash, str) or not ETAG_RE.match(expected_hash):
            raise OpError("conflict", "expected_hash manquant ou invalide : relire la note (read_note).")
        rel, disk = self._resolve(path)
        with self.svc.vault.lock(rel):
            nf = self._read(rel, disk)
            if not policy.visibility(p.scope, nf.facts()).allowed:
                raise not_found()
            if not self.svc.vault.is_writable(rel):
                raise OpError("forbidden", "Source en lecture seule.")
            if nf.text is None or not nf.parsed.ok:
                raise OpError("invalid_argument", "Front matter illisible : à réparer dans Obsidian.")
            if nf.class_hash != expected_hash:
                raise OpError("conflict", "La note a changé depuis la lecture : relire puis reclasser.")
            current = (nf.parsed.frontmatter or {}).get(policy.F_CLASS_SOURCE)
            if current == "human" and source == "classifier":
                raise OpError("forbidden", "Classement validé par un humain : le classifier ne le remplace pas.")
            stored = (nf.parsed.frontmatter or {}).get(policy.F_CATEGORY)
            if current == source and isinstance(stored, str) and self.svc.categories.canonical(stored) == canon:
                # Déjà classée ainsi : aucune écriture, ni date, ni commit (E83).
                return OpResult(
                    {
                        "path": rel,
                        "category": canon,
                        "class_source": source,
                        "hash": nf.class_hash,
                        "etag": nf.etag,
                        "commit": None,
                    },
                    touched=[rel],
                )
            fields = {
                policy.F_CATEGORY: canon,
                policy.F_CONFIDENCE: round(float(confidence), 4),
                policy.F_CLASS_SOURCE: source,
                policy.F_CLASSIFIED_AT: fm_now(),
            }
            try:
                new_text = fmod.update_text(nf.text, fields)
            except ValueError:
                raise OpError("invalid_argument", "Front matter non modifiable.") from None
            self._assert_protected_unchanged(nf, new_text, policy.CLASSIFICATION_FIELDS)
            self.svc.vault.atomic_write(disk, new_text.encode("utf-8"))
            written = self.svc.vault.read_disk(rel, disk)
            if written.class_hash != nf.class_hash:  # garde-fou : le classement ne touche pas au contenu
                raise OpError("internal", "Empreinte modifiée par le classement.")
            self.svc.indexer.index_note(written)
            sha, warning = self.svc.git_for(rel).commit_agent_write(
                disk, token_name=p.name, token_id=p.token_id, tool="set_classification", request_id=request_id
            )
        self._log_change("category_set", rel, p, category=canon.lower())
        out: dict[str, Any] = {
            "path": rel,
            "category": canon,
            "class_source": source,
            "hash": written.class_hash,
            "etag": written.etag,
            "commit": sha,
        }
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[rel], commit=sha)

    def set_folder_category(self, p: Principal, folder: object, category: object = None) -> OpResult:
        _src, dest = self._parse_folder(folder)
        if not dest or dest.endswith(":"):
            raise OpError("invalid_argument", "Dossier requis.")
        if dest not in self._visible_folders(p):
            raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
        canon: str | None = None
        if category not in (None, ""):
            cat = _str_arg("category", category, max_len=64, single_line=True)
            canon = self.svc.categories.canonical_exposed(cat)
            if canon is None:
                raise OpError("invalid_argument", "Catégorie inconnue (voir list_categories).")
        self.svc.folders.set_many({dest: canon})
        self._log_change("category_set", dest, p, category=canon.lower() if canon else None)
        return OpResult(
            {
                "folder": dest,
                "category": canon,
                "guidance": ["Catégorie héritée par les sous-dossiers ; les notes ne sont pas reclassées (C3)."],
            }
        )

    # -- changements et liens (E64, E65) --------------------------------------------------
    def list_changes(self, p: Principal, hours: object = 24, limit: object = 200) -> OpResult:
        h = _clamp(hours, 24, 1, 24 * 31, "hours")
        lim = _clamp(limit, 200, 1, 1000, "limit")
        since_dt = utcnow() - dt.timedelta(hours=h)
        since = iso(since_dt)
        since_ns = int(since_dt.timestamp() * 1_000_000_000)
        where, params = self._scope_sql(p)
        rows = self.svc.db.fetchall(
            # Date de modification = la plus récente entre updated et le dernier changement de contenu vu par
            # l'index (changed_ts, E97) : une note modifiée hors de Kura sans mise à jour de updated compte.
            "SELECT n.path, n.title, n.sensitivity, n.created_ts, "  # noqa: S608
            "NULLIF(MAX(COALESCE(n.updated_ts, ''), COALESCE(n.changed_ts, '')), '') AS upd, n.updated_by FROM notes n "
            f"WHERE {where} AND (n.updated_ts >= ? OR n.changed_ts >= ? OR n.created_ts >= ? "
            "OR (n.updated_ts IS NULL AND n.changed_ts IS NULL AND n.mtime >= ?)) "
            "ORDER BY COALESCE(upd, n.created_ts) DESC LIMIT ?",
            [*params, since, since, since, since_ns, lim + 1],
        )
        notes = [
            {
                "path": r[0],
                "title": r[1],
                "category": self._category_name(p, r[2]),
                "change": "created" if r[3] and r[3] >= since else "modified",
                "created_at": r[3],
                "updated_at": r[4],
                "last_editor": r[5],
            }
            for r in rows[:lim]
        ]
        visible = self._visible_folders(p)
        events = []
        for kind, ts, path, old_path, cat, who in self.svc.db.fetchall(
            "SELECT kind, ts, path, old_path, category, token_name FROM change_log WHERE ts >= ? ORDER BY ts DESC",
            (since,),
        ):
            if kind in ("deleted", "moved", "renamed"):
                # catégorie notée au moment du changement + règles de chemin (la note peut avoir disparu)
                ok = bool(cat) and p.scope.has(cat, "read") and policy.path_in_scope(p.scope, path).allowed
            elif kind in ("folder_created", "folder_renamed") or (kind == "category_set" and not path.endswith(".md")):
                ok = path in visible
            else:
                ok = bool(
                    self.svc.db.scalar(f"SELECT 1 FROM notes n WHERE n.path = ? AND {where}", [path, *params])  # noqa: S608
                )
            if ok:
                ev: dict[str, Any] = {"kind": kind, "at": ts, "path": path, "by": who}
                in_scope = policy.folder_in_scope if kind == "folder_renamed" else policy.path_in_scope
                if old_path and in_scope(p.scope, old_path).allowed:
                    ev["old_path"] = old_path
                events.append(ev)
            if len(events) >= lim:
                break
        folders: dict[str, int] = {}
        for n in notes:
            f = folder_of(n["path"])
            folders[f] = folders.get(f, 0) + 1
        return OpResult(
            {
                "since": since,
                "hours": h,
                "notes": notes,
                "truncated": len(rows) > lim,
                "events": events,
                "folders": [{"path": f, "notes_changed": c} for f, c in sorted(folders.items()) if f in visible],
                "rule": "Notes créées ou modifiées (dates created / updated du front matter), déplacements, "
                "renommages, suppressions, dossiers créés, catégories posées par Kura. Filtré par les droits du jeton.",
            }
        )

    def backlinks(self, p: Principal, path: object) -> OpResult:
        nf = self._visible(p, path)
        items = self._incoming(p, nf.rel)
        return OpResult(
            {
                "path": nf.rel,
                "backlinks": items,
                "count": len(items),
                "rule": "Notes visibles qui pointent vers celle-ci. by_path = le lien cite un chemin (cassé par un "
                "déplacement) ; un lien [[Nom]] survit à un déplacement qui garde le nom.",
            }
        )

    def broken_links(self, p: Principal, folder: object = None, limit: object = 200) -> OpResult:
        lim = _clamp(limit, 200, 1, 1000, "limit")
        where, params = self._scope_sql(p)
        cond, cparams = [where], list(params)
        if folder not in (None, ""):
            _s, dest = self._parse_folder(folder)
            prefix = _folder_prefix(dest)
            cond.append("substr(n.path, 1, ?) = ?")
            cparams += [len(prefix), prefix]
        rows = self.svc.db.fetchall(
            f"SELECT l.src, l.target, l.kind FROM links l JOIN notes n ON n.path = l.src WHERE {' AND '.join(cond)} "  # noqa: S608
            "ORDER BY l.src",
            cparams,
        )
        resolver = self._resolver(p)
        broken: list[dict[str, Any]] = []
        total = 0
        for src, target, kind in rows:
            if resolver.resolve(src, target, kind) == []:
                total += 1
                if len(broken) < lim:
                    broken.append({"src": src, "link": target, "kind": kind})
        return OpResult(
            {
                "broken": broken,
                "count": total,
                "truncated": total > lim,
                "rule": "Liens des notes visibles qui ne mènent à aucune note. Pièces jointes non vérifiées. "
                "Réparation : classifier (C5).",
            }
        )
