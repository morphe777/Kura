"""I/O du vault : lecture, etag, écriture atomique, création exclusive, parcours.

Seul module (avec :mod:`kura.paths`) qui touche aux fichiers du vault et des sources annexes.
Une :class:`Vault` par source ; les chemins qu'elle expose sont CANONIQUES (``docs:x.md`` pour
une source annexe, nu pour le vault principal). :class:`Sources` les regroupe derrière la même
interface et aiguille chaque chemin vers sa source. Tous les chemins venant
d'un agent passent par :func:`kura.paths.resolve_note` ; les ouvertures se font ensuite avec
``O_NOFOLLOW`` (le dernier composant ne peut pas être devenu un symlink entre-temps).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from kura import frontmatter as fm
from kura import paths
from kura.policy import F_AGENT_EDIT, F_CATEGORY, NoteFacts, is_protected

log = logging.getLogger("kura.vault")

MAX_FILE_BYTES = 10_000_000  # au-delà : jamais lu (note considérée invalide)
TMP_SUFFIX = ".kura.tmp"

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


def etag_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# etag d'une note (E83) : 32 caractères pour le corps + 32 pour le front matter qu'un agent peut poser.
ETAG_HALF = 32


def body_etag(etag: str) -> str:
    return etag[:ETAG_HALF]


def meta_etag(etag: str) -> str:
    return etag[ETAG_HALF:]


class FileTooLarge(Exception):
    pass


@dataclass
class NoteFile:
    rel: str
    disk: Path
    raw: bytes
    raw_hash: str  # SHA-256 du fichier : détection de changement par l'index
    text: str | None  # None si non UTF-8
    parsed: fm.ParsedNote
    mtime_ns: int
    size: int

    @property
    def etag(self) -> str:
        """Version vue par les agents (E83) : moitié corps, moitié front matter SANS les champs que seul Kura
        écrit (``kura_*``, dates, anciennes clés). Un classement ne la change donc pas."""
        if self.text is None or not self.parsed.ok or self.parsed.frontmatter is None:
            return self.raw_hash
        kept = {k: v for k, v in self.parsed.frontmatter.items() if not is_protected(k)}
        body = hashlib.sha256(self.parsed.body.encode("utf-8")).hexdigest()
        return body[:ETAG_HALF] + fm.content_hash(kept, "")[:ETAG_HALF]

    @property
    def class_hash(self) -> str:
        """Empreinte pour le classifier (E70) ; front matter illisible ou fichier non UTF-8 : le fichier brut."""
        if self.text is None or not self.parsed.ok or self.parsed.frontmatter is None:
            return self.raw_hash
        return fm.content_hash(self.parsed.frontmatter, self.parsed.body)

    def facts(self) -> NoteFacts:
        data = self.parsed.frontmatter if self.parsed.ok else None
        if data is None:
            return NoteFacts(self.rel, False, parse_error=self.parsed.error)
        return NoteFacts(
            path=self.rel,
            frontmatter_ok=True,
            category=data.get(F_CATEGORY),
            projects=data.get("projects"),
            agent_edit=data.get(F_AGENT_EDIT, True),
        )


def decode(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_raw(raw: bytes) -> tuple[str | None, fm.ParsedNote]:
    text = decode(raw)
    if text is None:
        return None, fm.ParsedNote(False, None, "fichier non UTF-8", "", "", "")
    return text, fm.parse(text)


class Vault:
    def __init__(
        self,
        root: Path,
        *,
        excludes: Callable[[], tuple[str, ...]],
        inbox_dir: Callable[[], str],
        guide_file: str = "_Agents.md",
        guide_path: Callable[[], str] = lambda: "",
        name: str = paths.PRIMARY_SOURCE,
        writable: bool = True,
        default_sensitivity: str | None = None,
        description: str = "",
    ) -> None:
        self.name = name
        self.writable = writable
        self.default_sensitivity = default_sensitivity
        self.description = description
        self.root = Path(root)
        self._excludes = excludes
        self._inbox_dir = inbox_dir
        self.guide_file = guide_file
        self._guide_path = guide_path
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # -- configuration ------------------------------------------------------------------
    @property
    def root_real(self) -> Path:
        return Path(os.path.realpath(self.root))

    def excludes(self) -> tuple[str, ...]:
        return self._excludes()

    def inbox_dir(self) -> str:
        return self._inbox_dir()

    # -- verrous ------------------------------------------------------------------------
    def lock(self, rel: str) -> threading.Lock:
        with self._locks_guard:
            lk = self._locks.get(rel)
            if lk is None:
                lk = self._locks[rel] = threading.Lock()
            return lk

    # -- chemins -----------------------------------------------------------------------
    def canon(self, rel: str) -> str:
        return paths.join_source(self.name, rel)

    def local(self, path: object) -> str:
        """Chemin canonique → chemin dans la source (refus si autre source)."""
        source, rel = paths.split_source(path)
        if source != self.name:
            raise paths.PathNotFound("autre source")
        return rel

    # -- lecture ------------------------------------------------------------------------
    def resolve(self, path: object) -> tuple[str, Path]:
        rel, disk = paths.resolve_note(self.root, self.local(path), self.excludes())
        return self.canon(rel), disk

    def disk_of(self, path: str) -> Path:
        """Fichier d'une note déjà indexée (canonique), exclusions comprises."""
        rel = self.local(path)
        if paths.excluded_reason(rel, self.excludes()):
            raise paths.PathNotFound("exclu")
        return paths.safe_resolve(self.root, rel, expect="file")

    def _classify(self, parsed: fm.ParsedNote) -> fm.ParsedNote:
        """Source en lecture seule avec ``default_sensitivity`` : une note sans ``kura_category`` (ou
        sans front matter) prend cette catégorie (jamais écrite : la source n'est pas modifiable).
        Un front matter invalide reste invalide (deny by default)."""
        if self.default_sensitivity is None or self.writable:
            return parsed
        if parsed.ok and parsed.frontmatter is not None and F_CATEGORY not in parsed.frontmatter:
            data = dict(parsed.frontmatter) | {F_CATEGORY: self.default_sensitivity}
            return fm.ParsedNote(parsed.has_frontmatter, data, None, parsed.fm_block, parsed.fm_yaml, parsed.body)
        return parsed

    def read_disk(self, rel: str, disk: Path) -> NoteFile:
        fd = os.open(disk, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise paths.PathNotFound("pas un fichier")
            if st.st_size > MAX_FILE_BYTES:
                raise FileTooLarge(rel)
            chunks = []
            remaining = MAX_FILE_BYTES + 1
            while True:
                b = os.read(fd, min(1 << 20, remaining))
                if not b:
                    break
                chunks.append(b)
                remaining -= len(b)
                if remaining <= 0:
                    raise FileTooLarge(rel)
            raw = b"".join(chunks)
        except OSError as e:
            raise paths.PathNotFound("illisible") from e
        finally:
            os.close(fd)
        text, parsed = parse_raw(raw)
        if text is not None:
            parsed = self._classify(parsed)
        return NoteFile(rel, disk, raw, etag_of(raw), text, parsed, st.st_mtime_ns, len(raw))

    def read(self, path: object) -> NoteFile:
        rel, disk = self.resolve(path)
        return self.read_disk(rel, disk)

    def read_guide(self) -> NoteFile | None:
        """Guide des agents (toujours lisible par un jeton valide) : ``guide_path``, sinon ``guide_file`` (E79)."""
        for rel in self.guide_candidates():
            try:
                disk = paths.safe_resolve(self.root, rel, must_exist=True, expect="file")
                return self.read_disk(paths.nfc(rel), disk)
            except paths.PathError:
                continue
        return None

    def guide_candidates(self) -> list[str]:
        return [g for g in dict.fromkeys((self._guide_path(), self.guide_file)) if g]

    # -- écriture -----------------------------------------------------------------------
    def atomic_write(self, disk: Path, data: bytes, *, before_replace: Callable[[], None] | None = None) -> None:
        """Écrit ``data`` dans ``.<nom>.kura.tmp`` du même dossier, ``fsync``, ``os.replace``,
        puis ``fsync`` du dossier. En cas d'erreur, le fichier d'origine est intact et le
        temporaire supprimé."""
        directory, name = disk.parent, disk.name
        tmp_name = f".{name}{TMP_SUFFIX}"
        dfd = os.open(directory, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            try:
                mode = stat.S_IMODE(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode)
            except FileNotFoundError:
                mode = 0o644
            fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_NOFOLLOW | _O_CLOEXEC, mode, dir_fd=dfd)
            try:
                try:
                    view = memoryview(data)
                    while view:
                        n = os.write(fd, view)
                        view = view[n:]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                if before_replace is not None:
                    before_replace()
                os.replace(tmp_name, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name, dir_fd=dfd)
                raise
            with contextlib.suppress(OSError):
                os.fsync(dfd)
        finally:
            os.close(dfd)

    def create_exclusive(self, directory: Path, filename: str, data: bytes) -> Path:
        """Réserve ``filename`` (O_EXCL) puis y place le contenu par remplacement atomique.
        Lève ``FileExistsError`` si le nom est pris."""
        dfd = os.open(directory, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o644, dir_fd=dfd)
            os.close(fd)
        finally:
            os.close(dfd)
        target = directory / filename
        try:
            self.atomic_write(target, data)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise
        return target

    def move_exclusive(self, src: Path, directory: Path, filename: str) -> Path:
        """Déplace ``src`` vers ``directory/filename`` sans jamais écraser : le nom est réservé (O_EXCL),
        puis remplacé atomiquement par le fichier source. Lève ``FileExistsError`` si le nom est pris."""
        dfd = os.open(directory, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o644, dir_fd=dfd)
            os.close(fd)
        finally:
            os.close(dfd)
        target = directory / filename
        try:
            os.replace(src, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise
        return target

    def trash_dir(self) -> Path:
        """Corbeille Obsidian de la source (``.trash`` à la racine), créée s'il le faut ; jamais un lien."""
        target = self.root_real / ".trash"
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            os.mkdir(target, 0o755)
            st = os.lstat(target)
        if not stat.S_ISDIR(st.st_mode):
            raise paths.PathNotFound("corbeille .trash invalide")
        return target

    def ensure_dir(self, rel: str) -> tuple[list[str], Path]:
        """Crée les dossiers manquants de ``rel`` (chemin dans la source). Renvoie (dossiers créés,
        en chemins canoniques ; chemin disque)."""
        rel = paths.validate_rel(rel)
        if paths.dir_excluded(rel, self.excludes()):
            raise paths.InvalidPath("dossier exclu")
        created: list[str] = []
        built = ""
        for part in rel.split("/"):
            parent_rel, built = built, f"{built}/{part}" if built else part
            try:
                paths.safe_resolve(self.root, built, expect="dir")
            except paths.PathNotFound:
                parent = paths.safe_resolve(self.root, parent_rel, expect="dir") if parent_rel else self.root_real
                target = parent / part
                if os.path.lexists(target):
                    raise
                os.mkdir(target, 0o755)
                created.append(self.canon(built))
        return created, paths.safe_resolve(self.root, rel, expect="dir")

    def ensure_inbox(self) -> tuple[str, Path]:
        """Dossier d'Inbox des agents (créé s'il manque). Renvoie (chemin canonique, chemin disque)."""
        rel = paths.validate_rel(self.inbox_dir())
        if paths.dir_excluded(rel, self.excludes()):
            raise paths.InvalidPath("dossier Inbox exclu")
        built = ""
        for part in rel.split("/"):
            parent_rel, built = built, f"{built}/{part}" if built else part
            try:
                paths.safe_resolve(self.root, built, expect="dir")
            except paths.PathNotFound:
                parent = paths.safe_resolve(self.root, parent_rel, expect="dir") if parent_rel else self.root_real
                target = parent / part
                if os.path.lexists(target):
                    raise
                os.mkdir(target, 0o755)
        return self.canon(rel), paths.safe_resolve(self.root, rel, expect="dir")

    # -- parcours -----------------------------------------------------------------------
    def walk(
        self, placeholders: list[str] | None = None, dirs: set[str] | None = None
    ) -> Iterator[tuple[str, Path, os.stat_result]]:
        """Toutes les notes candidates (.md hors exclusions, sans symlink), chemins canoniques NFC.
        Une entrée de premier niveau contenant « : » est ignorée (réservé au préfixe de source)."""
        excludes = self.excludes()
        root = self.root_real
        seen: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = paths.to_rel(root, Path(dirpath))
            rel_dir = "" if rel_dir == "." else rel_dir
            keep = []
            for d in dirnames:
                rd = f"{rel_dir}/{paths.nfc(d)}" if rel_dir else paths.nfc(d)
                full = Path(dirpath) / d
                if os.path.islink(full) or paths.dir_excluded(rd, excludes) or (not rel_dir and ":" in d):
                    continue
                keep.append(d)
                if dirs is not None:
                    dirs.add(self.canon(rd))
            dirnames[:] = sorted(keep)
            for f in sorted(filenames):
                rel = f"{rel_dir}/{paths.nfc(f)}" if rel_dir else paths.nfc(f)
                if not rel_dir and ":" in f:
                    continue
                if f.lower().endswith(".icloud"):
                    if placeholders is not None and not paths.dir_excluded(rel_dir, excludes):
                        placeholders.append(self.canon(rel))
                    continue
                if paths.excluded_reason(rel, excludes):
                    continue
                full = Path(dirpath) / f
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if rel in seen:  # deux noms NFC identiques (NFC + NFD) : ambigu, ignoré
                    continue
                seen.add(rel)
                yield self.canon(rel), full, st


class Sources:
    """Toutes les sources (vault principal en premier), avec l'interface de :class:`Vault` :
    chaque chemin canonique est aiguillé vers sa source. Source inconnue → ``not_found``."""

    def __init__(self, vaults: Iterable[Vault]) -> None:
        self.by_name: dict[str, Vault] = {}
        for v in vaults:
            self.by_name[v.name] = v
        self.primary = self.by_name[paths.PRIMARY_SOURCE]

    # Compatibilité : racine, exclusions, guide et Inbox par défaut = vault principal.
    @property
    def root(self) -> Path:
        return self.primary.root

    @property
    def root_real(self) -> Path:
        return self.primary.root_real

    @property
    def guide_file(self) -> str:
        return self.primary.guide_file

    def guide_candidates(self) -> list[str]:
        return self.primary.guide_candidates()

    def excludes(self) -> tuple[str, ...]:
        return self.primary.excludes()

    def inbox_dir(self) -> str:
        return self.primary.inbox_dir()

    def all(self) -> list[Vault]:
        return list(self.by_name.values())

    def get(self, name: str) -> Vault | None:
        return self.by_name.get(name)

    def of(self, path: object) -> Vault:
        source, _ = paths.split_source(path)
        v = self.by_name.get(source)
        if v is None:
            raise paths.PathNotFound("source inconnue")
        return v

    def lock(self, rel: str) -> threading.Lock:
        return self.of(rel).lock(rel)

    def resolve(self, path: object) -> tuple[str, Path]:
        return self.of(path).resolve(path)

    def disk_of(self, path: str) -> Path:
        return self.of(path).disk_of(path)

    def read_disk(self, rel: str, disk: Path) -> NoteFile:
        return self.of(rel).read_disk(rel, disk)

    def read(self, path: object) -> NoteFile:
        return self.of(path).read(path)

    def read_guide(self) -> NoteFile | None:
        return self.primary.read_guide()

    def is_writable(self, path: object) -> bool:
        try:
            return self.of(path).writable
        except paths.PathError:
            return False

    def atomic_write(self, disk: Path, data: bytes, *, before_replace: Callable[[], None] | None = None) -> None:
        self.primary.atomic_write(disk, data, before_replace=before_replace)

    def create_exclusive(self, directory: Path, filename: str, data: bytes) -> Path:
        return self.primary.create_exclusive(directory, filename, data)

    def ensure_inbox(self, source: str = paths.PRIMARY_SOURCE) -> tuple[str, Path]:
        v = self.by_name.get(source)
        if v is None:
            raise paths.PathNotFound("source inconnue")
        return v.ensure_inbox()

    def walk(
        self, placeholders: list[str] | None = None, dirs: set[str] | None = None
    ) -> Iterator[tuple[str, Path, os.stat_result]]:
        for v in self.by_name.values():
            if not v.root.is_dir():
                log.warning("source_missing", extra={"source": v.name})
                continue
            yield from v.walk(placeholders, dirs)
