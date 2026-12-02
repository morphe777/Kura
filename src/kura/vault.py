"""I/O du vault : lecture, etag, écriture atomique, création exclusive, parcours.

Seul module (avec :mod:`kura.paths`) qui touche aux fichiers du vault. Tous les chemins venant
d'un agent passent par :func:`kura.paths.resolve_note` ; les ouvertures se font ensuite avec
``O_NOFOLLOW`` (le dernier composant ne peut pas être devenu un symlink entre-temps).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from kura import frontmatter as fm
from kura import paths
from kura.policy import NoteFacts

MAX_FILE_BYTES = 10_000_000  # au-delà : jamais lu (note considérée invalide)
TMP_SUFFIX = ".kura.tmp"

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


def etag_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class FileTooLarge(Exception):
    pass


@dataclass
class NoteFile:
    rel: str
    disk: Path
    raw: bytes
    etag: str
    text: str | None  # None si non UTF-8
    parsed: fm.ParsedNote
    mtime_ns: int
    size: int

    def facts(self) -> NoteFacts:
        data = self.parsed.frontmatter if self.parsed.ok else None
        if data is None:
            return NoteFacts(self.rel, False, parse_error=self.parsed.error)
        return NoteFacts(
            path=self.rel,
            frontmatter_ok=True,
            sensitivity=data.get("sensitivity"),
            projects=data.get("projects"),
            agent_edit=data.get("agent_edit", True),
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
    ) -> None:
        self.root = Path(root)
        self._excludes = excludes
        self._inbox_dir = inbox_dir
        self.guide_file = guide_file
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

    # -- lecture ------------------------------------------------------------------------
    def resolve(self, path: object) -> tuple[str, Path]:
        return paths.resolve_note(self.root, path, self.excludes())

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
        return NoteFile(rel, disk, raw, etag_of(raw), text, parsed, st.st_mtime_ns, len(raw))

    def read(self, path: object) -> NoteFile:
        rel, disk = self.resolve(path)
        return self.read_disk(rel, disk)

    def read_guide(self) -> NoteFile | None:
        """``_Agents.md`` à la racine (toujours lisible par un jeton valide)."""
        try:
            disk = paths.safe_resolve(self.root, self.guide_file, must_exist=True, expect="file")
        except paths.PathError:
            return None
        return self.read_disk(paths.nfc(self.guide_file), disk)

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

    def ensure_inbox(self) -> tuple[str, Path]:
        """Dossier d'Inbox des agents (créé s'il manque). Renvoie (chemin NFC, chemin disque)."""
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
        return rel, paths.safe_resolve(self.root, rel, expect="dir")

    # -- parcours -----------------------------------------------------------------------
    def walk(self, placeholders: list[str] | None = None) -> Iterator[tuple[str, Path, os.stat_result]]:
        """Toutes les notes candidates (.md hors exclusions, sans symlink), chemins NFC."""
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
                if os.path.islink(full) or paths.dir_excluded(rd, excludes):
                    continue
                keep.append(d)
            dirnames[:] = sorted(keep)
            for f in sorted(filenames):
                rel = f"{rel_dir}/{paths.nfc(f)}" if rel_dir else paths.nfc(f)
                if f.lower().endswith(".icloud"):
                    if placeholders is not None and not paths.dir_excluded(rel_dir, excludes):
                        placeholders.append(rel)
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
                yield rel, full, st
