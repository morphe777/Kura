"""Index SQLite : table ``notes`` (toutes les .md, même non classées), ``chunks`` + FTS5.

- Scan complet au démarrage ; rescan incrémental périodique (mtime + taille, puis hash).
- Réindexation synchrone d'une note après chaque écriture serveur.
- Watcher optionnel (watchdog), désactivé par défaut en conteneur.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kura import markdown as md
from kura import paths
from kura.alerts import Alerts
from kura.db import Database
from kura.frontmatter import jsonable
from kura.links import target_key
from kura.policy import F_AGENT_EDIT, F_AUTHOR, F_CATEGORY, F_CLASS_SOURCE, F_ID, F_LAST_EDITOR
from kura.util import dumps, iso, parse_fm_date
from kura.vault import FileTooLarge, NoteFile, Sources, Vault

log = logging.getLogger("kura.indexer")


@dataclass
class ScanStats:
    scanned: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    errors: int = 0
    placeholders: list[str] = field(default_factory=list)
    duration_s: float = 0.0


def note_title(rel: str, data: dict[str, Any] | None, body: str) -> str:
    if data and isinstance(data.get("title"), str) and data["title"].strip():
        return str(data["title"]).strip()
    h1 = md.first_h1(body)
    if h1:
        return h1
    return Path(rel).stem


def _str_or_none(v: object) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    return dumps(jsonable(v))


class Indexer:
    def __init__(self, db: Database, vault: Vault | Sources, alerts: Alerts | None = None) -> None:
        self.db = db
        self.vault = vault
        self.alerts = alerts
        self._scan_lock = threading.Lock()
        self.last_scan: str | None = None
        self.last_stats: ScanStats | None = None
        self._observer: Any = None
        # Dossiers présents sur disque (chemins canoniques, hors exclusions), relevés à chaque scan (E53).
        self.dirs: frozenset[str] = frozenset()

    # -- écriture dans l'index ------------------------------------------------------------
    def _store(self, nf: NoteFile, *, kura_write: bool = False) -> None:
        """``kura_write`` : le fichier vient d'être écrit par Kura ; son etag devient la référence des dates
        (E97). Sinon la référence ne bouge pas (première lecture : etag courant)."""
        data = nf.parsed.frontmatter if nf.parsed.ok else None
        body = nf.parsed.body if nf.text is not None else ""
        title = note_title(nf.rel, data, body)
        chunks = md.make_chunks(nf.rel, body, title) if nf.text is not None else []
        d = data or {}
        created = parse_fm_date(d.get("created"))
        updated = parse_fm_date(d.get("updated"))
        # Liens du corps et [[liens]] du front matter (ex. areas: ["[[Santé]]"], E88).
        links = [*md.extract_links(body), *md.frontmatter_links(d)] if nf.text is not None else []
        row = {
            "path": nf.rel,
            "id": _str_or_none(d.get(F_ID)),
            "title": title[:500],
            "sensitivity": _str_or_none(d.get(F_CATEGORY)),  # colonne historique : valeur de kura_category
            "type": _str_or_none(d.get("type")),
            "domain": _str_or_none(d.get("domain")),
            "projects": dumps(jsonable(d.get("projects"))) if d.get("projects") is not None else "[]",
            "agent_edit": dumps(jsonable(d.get(F_AGENT_EDIT, True))),
            "status": _str_or_none(d.get("status")),
            "updated": _str_or_none(jsonable(d.get("updated"))),
            "size": nf.size,
            "mtime": nf.mtime_ns,
            "content_hash": nf.raw_hash,
            "frontmatter_json": dumps(jsonable(data)) if data is not None else None,
            "parse_error": None if data is not None else (nf.parsed.error or "front matter invalide"),
            "indexed_at": iso(),
            "created_ts": iso(created) if created else None,
            "updated_ts": iso(updated) if updated else None,
            "updated_by": _str_or_none(d.get(F_LAST_EDITOR)),
            "class_hash": nf.class_hash,
            "author": _str_or_none(d.get(F_AUTHOR)),
            "class_source": _str_or_none(d.get(F_CLASS_SOURCE)),
            "etag": nf.etag,
            "changed_ts": iso(dt.datetime.fromtimestamp(nf.mtime_ns / 1e9, dt.UTC)),
            "kura": 1 if kura_write else 0,
        }
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO notes (path, id, title, sensitivity, type, domain, projects, agent_edit, status, "
                "updated, size, mtime, content_hash, frontmatter_json, parse_error, indexed_at, created_ts, "
                "updated_ts, updated_by, class_hash, author, class_source, etag, dated_etag, changed_ts) VALUES "
                "(:path, :id, :title, :sensitivity, :type, :domain, :projects, :agent_edit, :status, :updated, "
                ":size, :mtime, :content_hash, :frontmatter_json, :parse_error, :indexed_at, :created_ts, "
                ":updated_ts, :updated_by, :class_hash, :author, :class_source, :etag, :etag, :changed_ts) "
                "ON CONFLICT(path) DO UPDATE SET id=excluded.id, title=excluded.title, "
                "sensitivity=excluded.sensitivity, type=excluded.type, domain=excluded.domain, "
                "projects=excluded.projects, agent_edit=excluded.agent_edit, status=excluded.status, "
                "updated=excluded.updated, size=excluded.size, mtime=excluded.mtime, "
                "content_hash=excluded.content_hash, frontmatter_json=excluded.frontmatter_json, "
                "parse_error=excluded.parse_error, indexed_at=excluded.indexed_at, "
                "created_ts=excluded.created_ts, updated_ts=excluded.updated_ts, updated_by=excluded.updated_by, "
                "class_hash=excluded.class_hash, author=excluded.author, class_source=excluded.class_source, "
                # E97 : changed_ts ne bouge que si l'etag change (pas sur un classement ni une date de fichier) ;
                # ligne d'avant la migration 0010 (etag NULL) : pas de date connue.
                "changed_ts=CASE WHEN notes.etag IS NULL OR notes.etag = excluded.etag THEN notes.changed_ts "
                "ELSE excluded.changed_ts END, "
                "dated_etag=CASE WHEN :kura = 1 THEN excluded.etag ELSE COALESCE(notes.dated_etag, excluded.etag) END, "
                "etag=excluded.etag",
                row,
            )
            conn.execute("DELETE FROM links WHERE src = ?", (nf.rel,))
            conn.executemany(
                "INSERT INTO links (src, target, target_key, kind) VALUES (?,?,?,?)",
                [(nf.rel, t[:500], target_key(t)[:200], k) for t, k in links[:2000]],
            )
            existing = {
                r[0]: (r[1], r[2], r[3])
                for r in conn.execute("SELECT chunk_id, text_hash, ord, title FROM chunks WHERE path = ?", (nf.rel,))
            }
            new_ids = {c.chunk_id for c in chunks}
            for cid in set(existing) - new_ids:
                conn.execute("DELETE FROM chunks WHERE chunk_id = ?", (cid,))
            for c in chunks:
                old = existing.get(c.chunk_id)
                if old is None:
                    conn.execute(
                        "INSERT INTO chunks (chunk_id, path, title, heading_path, ord, text, text_hash, "
                        "token_estimate) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            c.chunk_id,
                            nf.rel,
                            title,
                            c.heading_path,
                            c.ord,
                            c.text,
                            c.text_hash,
                            c.token_estimate,
                        ),
                    )
                elif old != (c.text_hash, c.ord, title):
                    conn.execute(
                        "UPDATE chunks SET title=?, heading_path=?, ord=?, text=?, text_hash=?, token_estimate=? "
                        "WHERE chunk_id=?",
                        (title, c.heading_path, c.ord, c.text, c.text_hash, c.token_estimate, c.chunk_id),
                    )

    def remove(self, rel: str) -> None:
        with self.db.tx() as conn:
            conn.execute("DELETE FROM chunks WHERE path = ?", (rel,))
            conn.execute("DELETE FROM links WHERE src = ?", (rel,))
            conn.execute("DELETE FROM notes WHERE path = ?", (rel,))

    def _store_error(self, rel: str, size: int, mtime: int, error: str) -> None:
        nf_row = {
            "path": rel,
            "title": Path(rel).stem,
            "size": size,
            "mtime": mtime,
            "err": error,
            "at": iso(),
        }
        with self.db.tx() as conn:
            conn.execute("DELETE FROM chunks WHERE path = ?", (rel,))
            conn.execute("DELETE FROM links WHERE src = ?", (rel,))
            conn.execute(
                "INSERT INTO notes (path, title, size, mtime, parse_error, indexed_at) "
                "VALUES (:path, :title, :size, :mtime, :err, :at) ON CONFLICT(path) DO UPDATE SET "
                "id=NULL, sensitivity=NULL, frontmatter_json=NULL, size=excluded.size, mtime=excluded.mtime, "
                "parse_error=excluded.parse_error, indexed_at=excluded.indexed_at, content_hash=''",
                nf_row,
            )

    def index_note(self, nf: NoteFile, *, kura_write: bool = True) -> None:
        """Indexe un fichier déjà lu, par défaut juste après une écriture de Kura (E97 : ``kura_write``)."""
        self._store(nf, kura_write=kura_write)

    def index_path(self, rel: str) -> None:
        """(Ré)indexe un chemin, ou le retire de l'index s'il n'est plus une note valide."""
        try:
            disk = self.vault.disk_of(rel)
            nf = self.vault.read_disk(rel, disk)
        except paths.PathError:
            self.remove(rel)
            return
        except FileTooLarge:
            self._store_error(rel, 0, 0, "fichier trop volumineux")
            return
        self._store(nf)

    # -- scans ----------------------------------------------------------------------------
    def scan(self, *, force: bool = False) -> ScanStats:
        """Scan complet (``force``) ou incrémental (mtime + taille, puis hash si changé)."""
        with self._scan_lock:
            t0 = time.monotonic()
            stats = ScanStats()
            known = {
                r[0]: (r[1], r[2], r[3], r[4])
                for r in self.db.fetchall("SELECT path, mtime, size, content_hash, class_hash FROM notes")
            }
            present: set[str] = set()
            dirs: set[str] = set()
            for rel, disk, st in self.vault.walk(stats.placeholders, dirs):
                stats.scanned += 1
                present.add(rel)
                prev = known.get(rel)
                if not force and prev is not None and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                    stats.unchanged += 1
                    continue
                try:
                    nf = self.vault.read_disk(rel, disk)
                except FileTooLarge:
                    self._store_error(rel, st.st_size, st.st_mtime_ns, "fichier trop volumineux")
                    stats.errors += 1
                    continue
                except paths.PathError:
                    continue
                except Exception:
                    log.exception("index_read_error")
                    stats.errors += 1
                    continue
                # Contenu identique : seule la date change. Sauf ligne incomplète (empreinte du classifier
                # absente : note indexée avant 0.6, E70), qui est relue entièrement.
                if not force and prev is not None and prev[2] == nf.raw_hash and prev[3] is not None:
                    self.db.execute("UPDATE notes SET mtime = ?, size = ? WHERE path = ?", (nf.mtime_ns, nf.size, rel))
                    stats.unchanged += 1
                    continue
                try:
                    self._store(nf)
                    stats.updated += 1
                except Exception:
                    log.exception("index_store_error")
                    stats.errors += 1
            for rel in set(known) - present:
                self.remove(rel)
                stats.removed += 1
            self.dirs = frozenset(dirs)
            stats.duration_s = round(time.monotonic() - t0, 3)
            self.last_scan = iso()
            self.last_stats = stats
        if self.alerts:
            for ph in stats.placeholders[:50]:
                self.alerts.raise_alert("icloud_placeholder", f"{ph} (Optimiser le stockage doit rester désactivé)")
            if stats.errors:
                self.alerts.raise_alert("index_error", f"{stats.errors} fichier(s) non indexé(s)")
        log.info(
            "index_scan",
            extra={
                "scanned": stats.scanned,
                "updated": stats.updated,
                "removed": stats.removed,
                "errors": stats.errors,
                "duration_s": stats.duration_s,
            },
        )
        return stats

    def rebuild(self) -> ScanStats:
        with self.db.tx() as conn:
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM links")
            conn.execute("DELETE FROM notes")
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
        return self.scan(force=True)

    # -- watcher optionnel ----------------------------------------------------------------
    def start_watcher(self, debounce_s: float = 1.0) -> None:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        indexer = self
        pending: set[str] = set()
        lock = threading.Lock()
        timer: list[threading.Timer | None] = [None]

        def flush() -> None:
            with lock:
                items = list(pending)
                pending.clear()
            for rel in items:
                try:
                    indexer.index_path(rel)
                except Exception:
                    log.exception("watch_index_error")

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event: Any) -> None:
                for attr in ("src_path", "dest_path"):
                    p = getattr(event, attr, None)
                    if not p:
                        continue
                    p = p.decode() if isinstance(p, bytes) else p
                    try:
                        rel = paths.to_rel(indexer.vault.root_real, Path(p))
                    except ValueError:
                        continue
                    if rel.startswith("..") or paths.excluded_reason(rel, indexer.vault.excludes()):
                        continue
                    with lock:
                        pending.add(rel)
                        if timer[0]:
                            timer[0].cancel()
                        timer[0] = threading.Timer(debounce_s, flush)
                        timer[0].daemon = True
                        timer[0].start()

        obs = Observer()
        obs.schedule(Handler(), str(self.vault.root_real), recursive=True)
        obs.daemon = True
        obs.start()
        self._observer = obs

    def stop_watcher(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer = None

    # -- statistiques (admin) -------------------------------------------------------------
    def counts(self) -> dict[str, int]:
        total = self.db.scalar("SELECT COUNT(*) FROM notes") or 0
        unclassified = self.db.scalar(f"SELECT COUNT(*) FROM notes WHERE {UNCLASSIFIED_SQL}") or 0  # noqa: S608
        chunks = self.db.scalar("SELECT COUNT(*) FROM chunks") or 0
        return {"notes": int(total), "unclassified": int(unclassified), "chunks": int(chunks)}


# Note « non classée » : front matter illisible, sans catégorie, ou catégorie hors catalogue (E50, E60).
UNCLASSIFIED_SQL = (
    "parse_error IS NOT NULL OR sensitivity IS NULL OR lower(sensitivity) NOT IN (SELECT lower(name) FROM categories)"
)


def note_row_facts_sql() -> str:
    """Arguments SQL standard passés à ``kura_visible`` / ``kura_writable`` (après le scope)."""
    return "n.path, (n.parse_error IS NULL AND n.frontmatter_json IS NOT NULL), n.sensitivity, n.projects, n.agent_edit"


def projects_of(row_projects: str | None) -> list[str]:
    try:
        v = json.loads(row_projects or "[]")
    except ValueError:
        return []
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v] if isinstance(v, list) else []
