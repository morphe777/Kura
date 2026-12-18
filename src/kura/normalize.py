"""Ajout automatique du front matter (E70).

Une note écrite dans Obsidian n'a pas les clés dont Kura a besoin. Quand l'interrupteur
« Ajout automatique du front matter » est activé (Administration, désactivé par défaut), Kura, à
chaque passage (toutes les minutes) :
- donne un ``kura_id`` aux notes qui n'en ont pas (front matter créé s'il manque) ;
- reprend les anciennes clés en ``kura_*`` (``id``, ``sensitivity``, ``agent_edit``, ``updated_by``) ;
- ne touche qu'aux notes inchangées depuis ``STABLE_SECONDS`` (pas pendant une frappe ou une
  synchronisation iCloud), dans une source inscriptible, au plus ``BATCH`` notes par passage, et
  fait **un commit git par passage** ;
- tient les dates (E97) : pose ``created`` s'il manque, et ``updated`` s'il manque ou si la note a été
  modifiée hors de Kura (etag différent de celui de sa dernière écriture, ``notes.dated_etag``). La date
  posée est celle du fichier (heure de la modification). Avant, l'historique git reçoit la version
  écrite hors de Kura (« auto: changements humains »). Le dossier des modèles n'est pas daté : une date y
  serait recopiée dans chaque note créée ;
- ne touche jamais au corps ; n'écrit pas ``kura_author`` (son absence dit : note créée par un humain) ;
  une note au front matter illisible n'est pas réparée.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kura import frontmatter as fmod
from kura import paths
from kura.gitwriter import GitError
from kura.policy import F_ID, LEGACY_FIELDS
from kura.services import Services
from kura.util import fm_now, new_id
from kura.vault import FileTooLarge

log = logging.getLogger("kura.normalize")

STABLE_SECONDS = 300
BATCH = 50
# Notes à compléter : front matter lisible ET (pas de kura_id OU une ancienne clé présente).
PENDING_SQL = (
    "parse_error IS NULL AND frontmatter_json IS NOT NULL AND (id IS NULL OR EXISTS "
    "(SELECT 1 FROM json_each(notes.frontmatter_json) WHERE json_each.key IN "
    "('id', 'sensitivity', 'agent_edit', 'updated_by')))"
)
# Notes à dater (E97) : front matter lisible ET (created ou updated absent OU modifiée hors de Kura).
DATES_SQL = (
    "parse_error IS NULL AND frontmatter_json IS NOT NULL AND (json_extract(frontmatter_json, '$.created') IS NULL "
    "OR json_extract(frontmatter_json, '$.updated') IS NULL OR (dated_etag IS NOT NULL AND etag IS NOT dated_etag))"
)
assert set(LEGACY_FIELDS) == {"id", "sensitivity", "agent_edit", "updated_by"}  # PENDING_SQL à tenir à jour


@dataclass
class NormalizeStats:
    done: list[str] = field(default_factory=list)
    errors: int = 0
    commits: list[str] = field(default_factory=list)


def pending_count(svc: Services) -> int:
    """Notes à compléter (toutes sources ; l'admin l'affiche avant d'activer l'interrupteur)."""
    return int(svc.db.scalar(f"SELECT COUNT(*) FROM notes WHERE {PENDING_SQL}") or 0)  # noqa: S608


def updates_for(data: dict[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Clés à poser et anciennes clés à retirer. Règle unique : une ancienne clé passe sous son nom
    ``kura_*`` si celui-ci est absent (sinon la valeur kura_* l'emporte), puis disparaît."""
    updates: dict[str, Any] = {}
    remove: list[str] = []
    for old, new in LEGACY_FIELDS.items():
        if old not in data:
            continue
        remove.append(old)
        if new not in data and data[old] is not None:
            updates[new] = data[old] if old != "id" else str(data[old])
    if F_ID not in data and F_ID not in updates:
        updates[F_ID] = new_id()
    return updates, tuple(remove)


def normalize(svc: Services, *, force: bool = False, now: float | None = None) -> NormalizeStats:
    """Un passage. ``force`` : ignore l'interrupteur (tests, CLI). Ne lève pas : erreurs comptées."""
    stats = NormalizeStats()
    if not force and not svc.runtime.auto_frontmatter():
        return stats
    limit_ns = int(((now or time.time()) - STABLE_SECONDS) * 1_000_000_000)
    templates = svc.runtime.templates_dir().strip("/") + "/"
    # Sources en lecture seule écartées dès la requête : leurs notes ne rempliraient sinon le lot à chaque passage.
    ro = [f"{v.name}:" for v in svc.vault.all() if not v.writable and v is not svc.vault.primary]
    ro_sql = "".join(" AND substr(path, 1, ?) != ?" for _ in ro)
    ro_args = [a for prefix in ro for a in (len(prefix), prefix)]
    rows = svc.db.fetchall(
        f"SELECT path, dated_etag FROM notes WHERE (({PENDING_SQL}) OR (({DATES_SQL}) "  # noqa: S608
        f"AND substr(path, 1, ?) != ?)) AND mtime < ?{ro_sql} ORDER BY path LIMIT ?",
        (len(templates), templates, limit_ns, *ro_args, BATCH * 4),
    )
    todo = [(rel, dated) for rel, dated in rows if svc.vault.is_writable(rel)][:BATCH]
    _commit_human(svc, todo, stats)
    written: dict[str, list[Path]] = {}
    for rel, dated in todo:
        try:
            disk = _one(svc, rel, limit_ns, dated, dated_ok=not rel.startswith(templates))
        except Exception:
            log.exception("frontmatter_normalize_error")
            stats.errors += 1
            continue
        if disk is not None:
            stats.done.append(rel)
            written.setdefault(svc.vault.of(rel).name, []).append(disk)
    for source, disks in written.items():
        git = svc.gits.get(source, svc.git)
        try:
            sha = git.commit_path(
                disks[0],
                token_name="kura",  # noqa: S106 - nom d'auteur git, pas un secret
                token_id=None,
                tool="frontmatter",
                request_id=new_id(),
                others=tuple(disks[1:]),
            )
            if sha:
                stats.commits.append(sha)
        except GitError as e:  # le balayage horaire rattrapera le commit
            git.last_error = str(e)
            stats.errors += 1
    if stats.errors:
        svc.alerts.raise_alert("frontmatter_failure", f"ajout du front matter : {stats.errors} erreur(s)")
    if stats.done:
        log.info("frontmatter_normalized", extra={"notes": len(stats.done), "errors": stats.errors})
    return stats


def _commit_human(svc: Services, todo: list[tuple[str, str | None]], stats: NormalizeStats) -> None:
    """Version écrite hors de Kura commitée avant d'y poser les dates (E97), un commit par source."""
    by_source: dict[str, list[Path]] = {}
    for rel, _dated in todo:
        try:
            by_source.setdefault(svc.vault.of(rel).name, []).append(svc.vault.disk_of(rel))
        except paths.PathError:
            continue
    for source, disks in by_source.items():
        git = svc.gits.get(source, svc.git)
        try:
            git.commit_human(tuple(disks))
        except GitError as e:  # le balayage horaire rattrapera le commit
            git.last_error = str(e)
            stats.errors += 1


def date_updates(data: dict[str, Any], *, changed: bool, mtime_ns: int) -> dict[str, Any]:
    """Dates à poser (E97) : ``created`` s'il manque, ``updated`` s'il manque ou si la note a changé hors de
    Kura ; valeur = date du fichier, heure locale, format des notes (E63)."""
    when = fm_now(dt.datetime.fromtimestamp(mtime_ns / 1e9, dt.UTC))
    out: dict[str, Any] = {}
    if data.get("created") in (None, ""):
        out["created"] = when
    if changed or data.get("updated") in (None, ""):
        out["updated"] = when
    return out


def _one(svc: Services, rel: str, limit_ns: int, dated: str | None, *, dated_ok: bool = True) -> Path | None:
    """Complète une note ; renvoie son chemin disque si elle a été écrite. ``dated`` : etag de référence des
    dates (E97) ; ``dated_ok`` faux (dossier des modèles) : pas de dates."""
    try:
        disk = svc.vault.disk_of(rel)
    except paths.PathError:
        return None
    with svc.vault.lock(rel):
        try:
            nf = svc.vault.read_disk(rel, disk)
        except (paths.PathError, FileTooLarge):
            return None
        if nf.text is None or not nf.parsed.ok or nf.parsed.frontmatter is None or nf.mtime_ns >= limit_ns:
            return None
        updates, remove = updates_for(nf.parsed.frontmatter)
        if dated_ok:
            changed = dated is not None and nf.etag != dated
            updates |= date_updates(nf.parsed.frontmatter, changed=changed, mtime_ns=nf.mtime_ns)
        if not updates and not remove:
            svc.indexer.index_note(nf, kura_write=False)
            return None
        new_text = fmod.update_text(nf.text, updates, remove=remove)
        if fmod.parse(new_text).body != nf.parsed.body:  # garde-fou : le corps ne bouge jamais
            raise ValueError("corps modifié")
        svc.vault.atomic_write(disk, new_text.encode("utf-8"))
        svc.indexer.index_note(svc.vault.read_disk(rel, disk))
        return disk
