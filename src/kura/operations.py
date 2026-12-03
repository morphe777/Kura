"""Opérations métier des outils (lecture, recherche, écriture), indépendantes du transport MCP.

Chaque opération reçoit le :class:`~kura.auth.Principal` et renvoie un :class:`OpResult`
(données + notes touchées pour l'audit, le quota et le coupe-circuit) ou lève :class:`OpError`.
Toutes les décisions passent par :mod:`kura.policy` ; tous les accès fichiers par
:mod:`kura.vault` / :mod:`kura.paths`.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kura import __version__, paths, policy
from kura import frontmatter as fmod
from kura import markdown as md
from kura.auth import Principal
from kura.categories import effective, folder_of, parent_of
from kura.frontmatter import jsonable
from kura.indexer import note_row_facts_sql, projects_of
from kura.services import Services
from kura.util import iso, new_id, today
from kura.vault import FileTooLarge, NoteFile

NOT_FOUND_MESSAGE = "Note introuvable."
MAX_INPUT_CHARS = 200_000
MAX_NOTE_BYTES = 2_000_000
ETAG_RE = re.compile(r"^[0-9a-f]{64}$")
_SLUG_BAD = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f\x7f]')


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

    @staticmethod
    def _summary(nf: NoteFile) -> dict[str, Any]:
        data = nf.parsed.frontmatter or {}
        from kura.indexer import note_title

        return {
            "path": nf.rel,
            "id": str(data["id"]) if data.get("id") is not None else None,
            "title": note_title(nf.rel, data, nf.parsed.body),
            "sensitivity": data.get("sensitivity"),
            "etag": nf.etag,
        }

    def _scope_sql(self, p: Principal) -> tuple[str, list[Any]]:
        sens = sorted(p.scope.sensitivities & self.svc.categories.names())
        if not sens or not p.scope.can_read:
            return "0", []
        marks = ",".join("?" for _ in sens)
        return (
            f"n.sensitivity IN ({marks}) AND kura_visible(?, {note_row_facts_sql()}) = 1",
            [*sens, p.scope.to_json()],
        )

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
                    "writable": v.writable and p.scope.can_write,
                }
            )
        return out

    # -- lecture ------------------------------------------------------------------------
    def whoami(self, p: Principal) -> OpResult:
        rem = self.svc.limiter.remaining(
            p.token_id, p.limits.rate_per_min, p.limits.rate_per_day, p.limits.bytes_per_hour
        )
        s = p.scope
        return OpResult(
            {
                "token": p.name,
                "agent": p.agent,
                "llm": p.llm,
                "sensitivities": sorted(s.sensitivities),
                "path_allow": list(s.path_allow) or ["(tout le vault)"],
                "path_deny": list(s.path_deny),
                "projects_allow": None if s.projects_allow is None else sorted(s.projects_allow),
                "rights": {"read": s.can_read, "write": s.can_write, "create": s.can_create},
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

    def get_guide(self, p: Principal) -> OpResult:
        nf = self.svc.vault.read_guide()
        if nf is None or nf.text is None:
            raise not_found()
        return OpResult({"path": nf.rel, "etag": nf.etag, "content": nf.parsed.body if nf.parsed.ok else nf.text})

    def list_categories(self, p: Principal) -> OpResult:
        """Catalogue des catégories (E50) : Kura en est propriétaire. ``allowed`` = cochée sur ce jeton."""
        cats = [c.public() | {"allowed": c.name in p.scope.sensitivities} for c in self.svc.categories.list()]
        return OpResult(
            {
                "categories": cats,
                "rule": "Une note est visible pour un jeton si sa sensitivity est une catégorie cochée sur ce jeton. "
                "Le niveau est indicatif. replaced_by : catégorie à utiliser à la place (migration en cours).",
            }
        )

    def folder_tree(self, p: Principal) -> list[dict[str, Any]]:
        """Dossiers dont le jeton peut voir le NOM (E53), avec leur catégorie et la création possible."""
        assigned = self.svc.folders.assigned()
        where, params = self._scope_sql(p)
        counts: dict[str, int] = {}
        for (path,) in self.svc.db.fetchall(f"SELECT n.path FROM notes n WHERE {where}", params):  # noqa: S608
            folder = folder_of(path)
            counts[folder] = counts.get(folder, 0) + 1
        with_notes: set[str] = set()
        for folder in counts:
            cur: str | None = folder
            while cur and not cur.endswith(":"):
                with_notes.add(cur)
                cur = parent_of(cur)
        out = []
        for folder in sorted(set(self.svc.indexer.dirs) | with_notes):
            try:
                source, _local = paths.split_source(folder)
            except paths.InvalidPath:
                continue
            cat, _origin = effective(folder, assigned)
            if not policy.folder_visibility(p.scope, folder, cat, folder in with_notes).allowed:
                continue
            v = self.svc.vault.get(source)
            out.append(
                {
                    "path": folder,
                    "category": cat,
                    "notes": counts.get(folder, 0),
                    "can_create": bool(p.scope.can_create and v is not None and v.writable),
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
                "dossier où can_create est vrai ; sans folder, la note va dans l'Inbox (à éviter : choisis le bon "
                "dossier).",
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
                if (cand.parsed.frontmatter or {}).get("id") is not None and str(
                    cand.parsed.frontmatter["id"]  # type: ignore[index]
                ) == ident:
                    nf = cand
                    break
            if nf is None:
                raise not_found()
        else:
            nf = self._visible(p, path)
        body = nf.parsed.body
        out = self._summary(nf)
        out["frontmatter"] = jsonable(nf.parsed.frontmatter or {})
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
        return OpResult(out, reads=[nf.rel], touched=[nf.rel])

    def search_notes(
        self,
        p: Principal,
        query: object,
        limit: object = 10,
        path_prefix: object = None,
        type: object = None,
        project: object = None,
    ) -> OpResult:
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
                    "sensitivity": r["sensitivity"],
                    "type": r["type"],
                    "projects": projects_of(r["projects"]),
                    "section": r["heading_path"] or None,
                    "snippet": snip[:max_snip],
                    "score": round(-float(r["score"]), 3),
                    "updated": r["updated"],
                }
            )
        paths_ = [x["path"] for x in results]
        return OpResult({"query": q, "results": results, "count": len(results)}, snippets=paths_, touched=paths_)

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
        self, p: Principal, folder: object = "", recursive: object = False, limit: object = 50, cursor: object = None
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
        after = ""
        if cursor:
            raw_cursor = _str_arg("cursor", cursor, max_len=2000)
            try:
                if not re.fullmatch(r"[A-Za-z0-9_-]+", raw_cursor):
                    raise ValueError
                after = base64.urlsafe_b64decode(raw_cursor + "=" * (-len(raw_cursor) % 4)).decode()
                paths.validate_rel(after)
            except (binascii.Error, UnicodeDecodeError, ValueError, paths.InvalidPath):
                raise OpError("invalid_argument", "Curseur invalide.") from None
        prefix = _folder_prefix(folder_s)
        where, params = self._scope_sql(p)
        cond = [where]
        cparams: list[Any] = list(params)
        if prefix:
            cond.append("substr(n.path, 1, ?) = ?")
            cparams += [len(prefix), prefix]
        else:  # racine = vault principal seul (les sources se listent avec 'nom:')
            cond.append(PRIMARY_ONLY_SQL)
        direct = "instr(substr(n.path, ?), '/') = 0"
        sql_items = (
            f"SELECT n.path, n.title, n.type, n.updated FROM notes n WHERE {' AND '.join(cond)}"  # noqa: S608 - fragments SQL constants, valeurs paramétrées
            + ("" if recursive else f" AND {direct}")
            + " AND n.path > ? ORDER BY n.path LIMIT ?"
        )
        iparams = [*cparams, *([] if recursive else [len(prefix) + 1]), after, lim + 1]
        rows = self.svc.db.fetchall(sql_items, iparams)
        items = [{"path": r[0], "title": r[1], "type": r[2], "updated": r[3]} for r in rows[:lim]]
        next_cursor = (
            base64.urlsafe_b64encode(items[-1]["path"].encode()).decode().rstrip("=") if len(rows) > lim else None
        )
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
    ) -> OpResult:
        if check_etag:
            self._check_etag(expected_etag)
        rel, disk = self._resolve(path)
        with self.svc.vault.lock(rel):
            nf = self._read(rel, disk)
            d = policy.write_access(p.scope, nf.facts())
            if not d.allowed:
                if d.code is policy.Code.NOT_FOUND:
                    raise not_found()
                raise OpError("forbidden", d.reason[:1].upper() + d.reason[1:] + ".")
            if not self.svc.vault.is_writable(rel):
                raise OpError("forbidden", "Source en lecture seule.")
            if check_etag and nf.etag != expected_etag:
                raise OpError("conflict", "La note a changé depuis la lecture : relire puis refaire la modification.")
            new_text = mutate(nf)
            try:
                new_text = fmod.update_text(new_text, {"updated": today(), "updated_by": p.name})
            except ValueError:
                raise OpError("internal", "Front matter non sérialisable.") from None
            self._assert_protected_unchanged(nf, new_text)
            data = new_text.encode("utf-8")
            if len(data) > MAX_NOTE_BYTES:
                raise OpError("invalid_argument", "La note dépasserait la taille maximale.")
            self.svc.vault.atomic_write(disk, data)
            written = self.svc.vault.read_disk(rel, disk)
            self.svc.indexer.index_note(written)
            sha, warning = self.svc.git_for(rel).commit_agent_write(
                disk, token_name=p.name, token_id=p.token_id, tool=tool, request_id=request_id
            )
        out: dict[str, Any] = {"path": rel, "etag": written.etag, "commit": sha}
        if warning:
            out["warning"] = warning
        return OpResult(out, touched=[rel], commit=sha)

    @staticmethod
    def _assert_protected_unchanged(before: NoteFile, after_text: str) -> None:
        old = before.parsed.frontmatter or {}
        new = fmod.parse(after_text).frontmatter
        if new is None:
            raise OpError("internal", "Front matter invalide après modification.")
        for k in ("id", "sensitivity", "agent_edit", "created"):
            if jsonable(old.get(k)) != jsonable(new.get(k)):
                raise OpError("forbidden", f"Champ protégé modifié : {k}.")

    def edit_note(
        self, p: Principal, path: object, old_text: object, new_text: object, expected_etag: object, request_id: str
    ) -> OpResult:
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
            existing = (nf.parsed.frontmatter or {}).keys()
            d = policy.frontmatter_update(fields, existing)
            if not d.allowed:
                raise OpError(d.code.value, d.reason[:1].upper() + d.reason[1:] + ".")
            assert nf.text is not None
            try:
                return fmod.update_text(nf.text, dict(fields))
            except ValueError:
                raise OpError("invalid_argument", "Valeurs non sérialisables.") from None

        return self._write(p, path, expected_etag, "update_frontmatter", request_id, mutate)

    def create_note(
        self,
        p: Principal,
        title: object,
        content: object,
        sensitivity: object,
        type: object,
        projects: object,
        domain: object,
        tags: object,
        request_id: str,
        source: object = None,
        folder: object = None,
    ) -> OpResult:
        d = policy.create_access(p.scope, sensitivity, self.svc.categories.names())
        if not d.allowed:
            raise OpError(d.code.value, d.reason[:1].upper() + d.reason[1:] + ".")
        t = _str_arg("title", title, max_len=200, single_line=True).strip()
        if not t:
            raise OpError("invalid_argument", "title est requis.")
        c = _str_arg("content", content, max_len=MAX_INPUT_CHARS, required=False)
        fields_check: dict[str, object] = {"type": type or "note", "projects": projects or [], "tags": tags or []}
        if domain is not None:
            fields_check["domain"] = domain
        fd = policy.frontmatter_update(fields_check, [])
        if not fd.allowed:
            raise OpError("invalid_argument", fd.reason[:1].upper() + fd.reason[1:] + ".")
        projs = list(fields_check["projects"])  # type: ignore[call-overload]
        if p.scope.projects_allow is not None and not set(projs) & p.scope.projects_allow:
            raise OpError("invalid_argument", "projects doit contenir un projet autorisé pour ce jeton.")
        src = _str_arg("source", source, max_len=32, required=False) or paths.PRIMARY_SOURCE
        dest = _str_arg("folder", folder, max_len=512, required=False, single_line=True).strip().rstrip("/")
        if dest:
            try:
                fsrc, flocal = paths.split_source(dest)
                flocal = paths.validate_rel(flocal)
            except paths.InvalidPath as e:
                raise OpError("invalid_path", f"Dossier invalide : {e.reason}.") from None
            if source is not None and fsrc != src:
                raise OpError("invalid_argument", "folder et source désignent deux sources différentes.")
            src, dest = fsrc, paths.join_source(fsrc, flocal)
        target = self.svc.vault.get(src)
        if target is None or src not in p.scope.sources:
            raise OpError("invalid_argument", "Source inconnue ou non autorisée (voir whoami).")
        if not target.writable:
            raise OpError("forbidden", "Source en lecture seule.")
        if dest:
            # Écriture libre (E52) : dans un dossier existant dont le jeton voit le nom (list_folders).
            allowed = {f["path"] for f in self.folder_tree(p) if f["can_create"]}
            if dest not in allowed:
                raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).")
            try:
                inbox_disk = paths.safe_resolve(target.root, target.local(dest), expect="dir")
            except paths.PathError:
                raise OpError("not_found", "Dossier introuvable ou non autorisé (voir list_folders).") from None
            inbox_rel = dest
        else:
            try:
                inbox_rel, inbox_disk = self.svc.vault.ensure_inbox(src)
            except paths.PathError:
                raise OpError("internal", "Dossier Inbox indisponible.") from None
        note_id = new_id()
        now = today()
        fields: dict[str, Any] = {"id": note_id, "title": t, "type": fields_check["type"]}
        if domain is not None:
            fields["domain"] = domain
        fields |= {
            "sensitivity": sensitivity,
            "projects": projs,
            "agent_edit": True,
            "status": "active",
            "created": now,
            "updated": now,
            "updated_by": p.name,
            "tags": list(fields_check["tags"]),  # type: ignore[call-overload]
        }
        data = fmod.render_new(fields, c).encode("utf-8")
        base = safe_filename(t)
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
                sha, warning = self.svc.git_for(rel).commit_agent_write(
                    disk, token_name=p.name, token_id=p.token_id, tool="create_note", request_id=request_id
                )
            out: dict[str, Any] = {"path": rel, "id": note_id, "etag": written.etag, "commit": sha}
            if warning:
                out["warning"] = warning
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
            callout = f"> [!warning] Conflit signalé par {p.name} le {today().isoformat()} : {one_line}"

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
