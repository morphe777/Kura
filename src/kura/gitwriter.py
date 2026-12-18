"""Écrivain git unique (spec 02 « Git », 04 « Git »).

- Un commit par écriture d'agent, contenant UNIQUEMENT le fichier écrit (``commit -- <path>``).
- Auteur = jeton ; committer = ``kura`` ; trailers ``KB-Token-Id`` / ``KB-Tool`` / ``KB-Request-Id``.
- Balayage horaire des changements humains (auteur configurable, défaut ``mehdi``).
- ``subprocess`` en liste d'arguments, jamais ``shell=True``, ``--`` avant les chemins,
  pathspecs littéraux (``GIT_LITERAL_PATHSPECS=1`` : un nom contenant ``*`` n'est pas un glob),
  hooks désactivés, environnement minimal, aucun remote, jamais de ``push``.
- Verrou : ``threading.Lock`` + ``flock`` sur un fichier du volume de données (partagé avec la CLI).
- E99 : un changement humain qui retire des lignes écrites par le dernier commit d'agent lève l'alerte
  ``git_revert`` (le commit se fait quand même) ; une entrée de l'index dont le nom n'existe sur le disque
  que sous une autre forme Unicode (NFC / NFD) est retirée de l'index au balayage (seul commit sans
  pathspec : un ``commit -- <chemin>`` relirait l'ancien nom, que le disque du Mac confond avec le vrai).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from kura.alerts import Alerts
from kura.config import GitConfig
from kura.db import Database
from kura.util import iso

log = logging.getLogger("kura.git")

SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n.*?^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)
REVERT_CHECK_MAX = 200  # fichiers examinés par commit humain (E99)
_IDENT_RE = re.compile(r"^\s*(?P<name>[^<>]+?)\s*<(?P<email>[^<>\s]+)>\s*$")


class GitError(Exception):
    pass


def parse_ident(value: str) -> tuple[str, str]:
    m = _IDENT_RE.match(value or "")
    if not m:
        raise ValueError(f"identité git invalide : {value!r}")
    return m.group("name"), m.group("email")


def token_ident(token_name: str) -> tuple[str, str]:
    slug = re.sub(r"[^a-z0-9._+-]", "-", token_name.lower().replace("@", "-"))
    name = re.sub(r"[<>\n]", "", token_name)
    return name, f"{slug}@kura.local"


class GitWriter:
    def __init__(
        self,
        cfg: GitConfig,
        work_tree: Path,
        lock_path: Path,
        db: Database | None,
        alerts: Alerts | None,
        *,
        source: str = "vault",
        git_dir: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.enabled = cfg.enabled
        self.source = source
        self.git_dir = Path(git_dir or cfg.git_dir)
        self.work_tree = Path(work_tree)
        self.lock_path = Path(lock_path)
        self.db = db
        self.alerts = alerts
        self._tlock = threading.Lock()
        self.last_error: str | None = None
        self.last_retry: str | None = None
        self.committer = parse_ident(cfg.committer)
        self.sweep_author = parse_ident(cfg.sweep_author)

    # -- exécution ----------------------------------------------------------------------
    def _env(self, author: tuple[str, str] | None) -> dict[str, str]:
        home = str(self.lock_path.parent) if self.lock_path.parent.is_dir() else "/tmp"  # noqa: S108
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": home,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_COMMITTER_NAME": self.committer[0],
            "GIT_COMMITTER_EMAIL": self.committer[1],
        }
        if author:
            env["GIT_AUTHOR_NAME"], env["GIT_AUTHOR_EMAIL"] = author
        return env

    def _run(
        self, *args: str, author: tuple[str, str] | None = None, check: bool = True, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        cmd = [
            "git",
            f"--git-dir={self.git_dir}",
            f"--work-tree={os.path.realpath(self.work_tree)}",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.quotepath=false",
            *args,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=self._env(author),
                timeout=self.cfg.timeout_seconds,
                check=False,
                input=input_text,
                cwd=os.path.realpath(self.work_tree),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise GitError(f"git {args[0]} : {type(e).__name__}") from e
        if check and proc.returncode != 0:
            # stderr git peut citer des chemins mais pas de contenu de note.
            raise GitError(f"git {args[0]} a échoué ({proc.returncode}) : {proc.stderr.strip()[:300]}")
        return proc

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        with self._tlock:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def disk_rel(self, disk_path: Path) -> str:
        return os.path.relpath(os.path.realpath(disk_path), os.path.realpath(self.work_tree))

    def _has_head(self) -> bool:
        return self._run("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0

    # -- commits ------------------------------------------------------------------------
    def commit_path(
        self,
        disk_path: Path,
        *,
        token_name: str,
        token_id: str | None,
        tool: str,
        request_id: str,
        removed: tuple[Path, ...] = (),
        others: tuple[Path, ...] = (),
    ) -> str | None:
        """Commit du seul fichier ``disk_path`` (et des fichiers ``removed`` disparus : déplacement,
        suppression ; ``others`` : autres fichiers d'un même lot, E70). Renvoie le SHA, ou None si rien
        à commiter. Lève :class:`GitError` en cas d'échec."""
        if not self.enabled:
            return None
        return self._commit_rels(
            [self.disk_rel(d) for d in (disk_path, *others, *removed)],
            token_name=token_name,
            token_id=token_id,
            tool=tool,
            request_id=request_id,
            others=len(others),
        )

    def _clear_stale_locks(self) -> None:
        """Verrou laissé par un ``git`` tué (délai dépassé, arrêt du conteneur) : sans ce nettoyage, aucun
        commit ne repasserait jamais. Kura est le seul écrivain et tient déjà son propre verrou ; seul un
        fichier plus vieux que le délai maximal d'une commande est retiré."""
        limit = self.cfg.timeout_seconds + 60
        for lock in (self.git_dir / "index.lock", self.git_dir / "HEAD.lock", *self.git_dir.glob("refs/heads/*.lock")):
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > limit:
                    lock.unlink()
                    log.warning("git_stale_lock_removed", extra={"lock": lock.name, "source": self.source})

    def _commit_rels(
        self, rels: list[str], *, token_name: str, token_id: str | None, tool: str, request_id: str, others: int = 0
    ) -> str | None:
        if not self.enabled:
            return None
        if any(r.startswith("..") for r in rels):
            raise GitError("chemin hors work-tree")
        more = f" (+{others})" if others else ""
        message = (
            f"kura({tool}): {rels[0]}{more}\n\n"
            f"KB-Token-Id: {token_id or '-'}\nKB-Tool: {tool}\nKB-Request-Id: {request_id}\n"
        )
        with self.locked():
            self._clear_stale_locks()
            # Un chemin absent du disque ET jamais suivi n'a rien à commiter (pathspec refusé par git).
            keep = [
                r
                for r in rels
                if os.path.lexists(Path(os.path.realpath(self.work_tree)) / r)
                or self._run("ls-files", "--", r).stdout.strip()
            ]
            if not keep:
                return None
            self._run("add", "-A", "--", *keep)
            if self._has_head():
                diff = self._run("diff", "--cached", "--quiet", "HEAD", "--", *keep, check=False)
                if diff.returncode == 0:
                    return None
            self._run(
                "commit",
                "--no-verify",
                "--quiet",
                "-F",
                "-",
                "--",
                *keep,
                author=token_ident(token_name),
                input_text=message,
            )
            return self._run("rev-parse", "HEAD").stdout.strip()

    def commit_agent_write(
        self,
        disk_path: Path,
        *,
        token_name: str,
        token_id: str | None,
        tool: str,
        request_id: str,
        removed: tuple[Path, ...] = (),
        others: tuple[Path, ...] = (),
    ) -> tuple[str | None, str | None]:
        """(sha, warning). Un échec git n'annule jamais l'écriture : warning + alerte + file d'attente."""
        try:
            sha = self.commit_path(
                disk_path,
                token_name=token_name,
                token_id=token_id,
                tool=tool,
                request_id=request_id,
                removed=removed,
                others=others,
            )
            self.last_error = None
            return sha, None
        except GitError as e:
            self.last_error = str(e)
            log.error(
                "git_commit_failed",
                extra={"tool": tool, "request_id": request_id, "source": self.source, "error": str(e)[:300]},
            )
            if self.db is not None:
                self.db.execute(
                    "INSERT INTO git_pending "
                    "(ts, path, token_id, token_name, tool, request_id, last_error, source, paths) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        iso(),
                        self.disk_rel(disk_path),
                        token_id,
                        token_name,
                        tool,
                        request_id,
                        str(e)[:500],
                        self.source,
                        json.dumps([self.disk_rel(d) for d in (disk_path, *others, *removed)], ensure_ascii=False),
                    ),
                )
            if self.alerts is not None:
                self.alerts.raise_alert(
                    "git_failure", f"commit en échec ({self.source}, {tool}, requête {request_id})", dedupe=False
                )
            return None, "écriture faite mais commit git en échec (réessai automatique au prochain cycle)"

    def retry_pending(self) -> int:
        """Rejoue les commits d'agent en échec (toutes les 5 minutes, et avant chaque balayage pour garder la
        bonne attribution). Suppressions, déplacements et lots compris ; échec et reprise journalisés (E87)."""
        if not self.enabled or self.db is None:
            return 0
        done = 0
        rows = self.db.fetchall("SELECT * FROM git_pending WHERE source = ? ORDER BY id", (self.source,))
        if rows:
            self.last_retry = iso()
        for row in rows:
            info = {"tool": row["tool"], "request_id": row["request_id"], "source": self.source}
            rels = json.loads(row["paths"]) if row["paths"] else [row["path"]]
            try:
                sha = self._commit_rels(
                    rels,
                    token_name=row["token_name"],
                    token_id=row["token_id"],
                    tool=row["tool"],
                    request_id=row["request_id"],
                )
                self.db.execute("DELETE FROM git_pending WHERE id=?", (row["id"],))
                done += 1
                log.info("git_retry_ok", extra={**info, "commit": sha, "attempts": row["attempts"] + 1})
            except GitError as e:
                self.db.execute(
                    "UPDATE git_pending SET attempts=attempts+1, last_error=? WHERE id=?", (str(e)[:500], row["id"])
                )
                self.last_error = str(e)
                log.warning("git_retry_failed", extra={**info, "attempts": row["attempts"] + 1, "error": str(e)[:300]})
        if rows and done == len(rows):
            self.last_error = None
        return done

    def sweep(self) -> str | None:
        """Commit des changements humains (``add -A``), auteur ``sweep_author``."""
        if not self.enabled:
            return None
        self.retry_pending()
        with self.locked():
            self._clear_stale_locks()
            # Avant le test « rien à commiter » : sur le disque du Mac, git voit un doublon comme propre.
            self._drop_aliases()
            status = self._run("status", "--porcelain", "-z", "--untracked-files=all").stdout
            if not status.strip("\x00").strip():
                return None
            self._run("add", "-A")
            if self._has_head() and self._run("diff", "--cached", "--quiet", "HEAD", check=False).returncode == 0:
                return None
            self._check_reverts(None)
            self._run("commit", "--no-verify", "--quiet", "-m", "auto: changements humains", author=self.sweep_author)
            sha = self._run("rev-parse", "HEAD").stdout.strip()
        log.info("git_sweep", extra={"commit": sha})
        return sha

    def commit_human(self, disks: tuple[Path, ...]) -> str | None:
        """Commit des changements humains de ces seuls fichiers (E97), comme le balayage horaire : avant
        que Kura y pose ses dates, l'historique garde la version écrite hors de Kura, sous son vrai auteur."""
        if not self.enabled or not disks:
            return None
        rels = [self.disk_rel(d) for d in disks]
        if any(r.startswith("..") for r in rels):
            raise GitError("chemin hors work-tree")
        with self.locked():
            self._clear_stale_locks()
            self._run("add", "-A", "--", *rels)
            if (
                self._has_head()
                and self._run("diff", "--cached", "--quiet", "HEAD", "--", *rels, check=False).returncode == 0
            ):
                return None
            self._check_reverts(rels)
            self._run(
                "commit",
                "--no-verify",
                "--quiet",
                "-m",
                "auto: changements humains",
                "--",
                *rels,
                author=self.sweep_author,
            )
            return self._run("rev-parse", "HEAD").stdout.strip()

    # -- E99 : noms Unicode en double, retours en arrière ------------------------------------
    def _real_rel(self, rel: str) -> str | None:
        """Nom réel sur le disque d'une entrée de l'index : chaque composant pris tel que le dossier le liste,
        à défaut le seul dont la forme NFC est la même. ``None`` si absent ou ambigu."""
        current = os.path.realpath(self.work_tree)
        out: list[str] = []
        for part in rel.split("/"):
            try:
                entries = os.listdir(current)
            except OSError:
                return None
            if part not in entries:
                matches = [e for e in entries if unicodedata.normalize("NFC", e) == unicodedata.normalize("NFC", part)]
                if len(matches) != 1:
                    return None
                part = matches[0]
            out.append(part)
            current = os.path.join(current, part)
        return "/".join(out)

    def _drop_aliases(self) -> list[str]:
        """Retire de l'index les entrées dont le nom n'existe sur le disque que sous une autre forme Unicode :
        sur un disque du Mac qui confond NFC et NFD, git garderait l'ancien nom ET ajouterait le vrai.
        Renvoie les entrées retirées. À appeler sous le verrou, avant ``add -A`` du balayage."""
        if not self._has_head():
            return []
        aliases: list[str] = []
        for entry in self._run("ls-files", "-z").stdout.split("\x00"):
            if entry and not entry.isascii():
                real = self._real_rel(entry)
                if real is not None and real != entry:
                    aliases.append(entry)
        if aliases:
            self._run("rm", "--cached", "--quiet", "--", *aliases)
            log.info("git_unicode_alias_removed", extra={"count": len(aliases), "source": self.source})
        return aliases

    def _check_reverts(self, rels: list[str] | None) -> None:
        """Alerte ``git_revert`` pour chaque note indexée (``git add`` fait) dont la version humaine retire des
        lignes que le dernier commit d'agent y avait écrites. Le commit se fait quand même. À appeler sous le verrou."""
        if self.alerts is None or not self._has_head():
            return
        args = ["diff", "--cached", "--name-only", "-z", "--diff-filter=M", "HEAD"]
        changed = self._run(*args, *(["--", *rels] if rels else [])).stdout.split("\x00")
        for rel in [r for r in changed if r.endswith(".md")][:REVERT_CHECK_MAX]:
            try:
                last = self._run("log", "-1", "--format=%H%x1f%an%x1f%s", "HEAD", "--", rel).stdout.strip()
                sha, author, subject = [*last.split("\x1f"), "", ""][:3]
                if not subject.startswith("kura(") or subject.startswith("kura(frontmatter)"):
                    continue
                before = self._run("show", f"{sha}^:{rel}", check=False).stdout
                written = Counter(_body_lines(self._run("show", f"{sha}:{rel}").stdout))
                added = written - Counter(_body_lines(before))
                lost = added - Counter(_body_lines(self._run("show", f":{rel}").stdout))
            except (GitError, UnicodeDecodeError) as e:  # fichier non UTF-8 : pas de contrôle, le commit se fait
                log.warning("git_revert_check_failed", extra={"source": self.source, "error": str(e)[:300]})
                continue
            if lost:
                n = sum(lost.values())
                # Format relu par l'admin (``admin.core.GIT_REVERT_RE``) pour le lien « Voir le diff ».
                self.alerts.raise_alert(
                    "git_revert",
                    f"retour en arrière possible : {rel} — {n} ligne(s) écrite(s) par {author} (commit {sha[:7]}) "
                    "ont disparu dans une modification faite hors de Kura ; l'ancienne version reste dans git",
                )

    # -- lecture --------------------------------------------------------------------------
    def check(self) -> tuple[bool, str]:
        if not self.enabled:
            return True, "git désactivé"
        try:
            self._run("rev-parse", "--git-dir")
            remotes = self._run("remote").stdout.strip()
        except GitError as e:
            return False, str(e)
        if remotes:
            return True, f"ATTENTION : remote(s) configuré(s) ({remotes}) — Kura ne pousse jamais"
        return True, "ok"

    def last_commit(self) -> dict[str, str] | None:
        if not self.enabled:
            return None
        try:
            out = self._run("log", "-1", "--format=%H%x1f%an%x1f%aI%x1f%s", check=False).stdout.strip()
        except GitError:
            return None
        if not out:
            return None
        sha, author, date, subject = [*out.split("\x1f"), "", "", "", ""][:4]
        return {"sha": sha, "author": author, "date": date, "subject": subject}

    def show(self, sha: str, path: str | None = None) -> str:
        if not SHA_RE.match(sha):
            raise GitError("SHA invalide")
        args = ["show", "--no-color", "--stat", "--patch", "--format=fuller", sha]
        if path:
            args += ["--", path]
        return self._run(*args).stdout[:500_000]

    def bundle(self, dest: Path) -> None:
        with self.locked():
            self._run("bundle", "create", str(dest), "--all")


def _body_lines(text: str) -> list[str]:
    """Lignes non vides du corps d'une note, front matter exclu (E99 : dates et clés bougent sans perte)."""
    body = _FRONT_MATTER_RE.sub("", text, count=1)
    return [line.strip() for line in body.splitlines() if line.strip()]
