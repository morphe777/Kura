"""Sauvegarde / restauration (docs/specs/06 « Sauvegardes »).

``kura backup`` → ``<backup_dir>/YYYY-MM-DD/`` :

- ``kura.db.age``      : API ``backup`` de SQLite (jamais de copie brute du volume) ;
- ``git.bundle.age``   : ``git bundle create --all`` de l'historique ;
- ``git-<source>.bundle.age`` : idem pour chaque source annexe en écriture (restauration manuelle :
  ``git clone --bare``) ;
- ``config.tar.age``   : copie du dossier de config (config.toml + tls/) ;
- ``manifest.json``    : version, schéma, empreintes SHA-256 des fichiers chiffrés (pas de contenu).

Chaque fichier est chiffré avec ``age`` (``pyrage``) pour les destinataires publics de la config.
Sans destinataire, la sauvegarde est REFUSÉE (alerte ``backup_failure``) sauf ``allow_unencrypted``.
Rétention : ``keep_days`` jours. Les fichiers en clair intermédiaires vivent dans un dossier
temporaire 0700 du même volume et sont supprimés à la fin (y compris en cas d'échec).

``kura restore`` : déchiffre (identité age lue dans un FICHIER, jamais en variable d'env)
dans un dossier cible VIDE : ``data/kura.db``, ``git/`` (``git clone --bare`` du bundle),
``config/``. Puis ``kura check`` avec les chemins restaurés.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pyrage

from kura import __version__
from kura.config import Settings
from kura.services import Services

log = logging.getLogger("kura.backup")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AGE_SUFFIX = ".age"


class BackupError(Exception):
    pass


@dataclass
class BackupResult:
    path: Path
    files: dict[str, str] = field(default_factory=dict)
    encrypted: bool = True
    pruned: list[str] = field(default_factory=list)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def recipients(settings: Settings) -> list[pyrage.x25519.Recipient]:
    out = []
    for r in settings.backup.age_recipients:
        try:
            out.append(pyrage.x25519.Recipient.from_str(r.strip()))
        except Exception as e:  # pyrage.RecipientError
            raise BackupError(f"destinataire age invalide : {r[:12]}…") from e
    return out


def config_dir(settings: Settings) -> Path | None:
    return settings.config_file.parent if settings.config_file else None


def _tar_config(src: Path, dest: Path) -> None:
    with tarfile.open(dest, "w") as tar:
        for p in sorted(src.rglob("*")):
            if p.is_symlink() or not (p.is_file() or p.is_dir()):
                continue
            tar.add(p, arcname=str(p.relative_to(src)), recursive=False)


def _git_bundle(svc: Services, dest: Path, source: str = "vault") -> bool:
    git = svc.gits.get(source, svc.git)
    if not git.enabled:
        return False
    if git._run("rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
        return False  # dépôt vide : rien à empaqueter
    git.bundle(dest)
    return True


def prune(backup_root: Path, keep_days: int, today: dt.date) -> list[str]:
    removed = []
    limit = today - dt.timedelta(days=keep_days)
    for d in backup_root.iterdir() if backup_root.is_dir() else []:
        if not (d.is_dir() and not d.is_symlink() and DAY_RE.match(d.name)):
            continue
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if day <= limit:
            shutil.rmtree(d)
            removed.append(d.name)
    return sorted(removed)


def run_backup(svc: Services, *, today: dt.date | None = None) -> BackupResult:
    settings = svc.settings
    cfg = settings.backup
    rcpts = recipients(settings)
    if not rcpts and not cfg.allow_unencrypted:
        raise BackupError("aucun destinataire age configuré ([backup].age_recipients) : sauvegarde refusée")
    root = Path(settings.storage.backup_dir)
    root.mkdir(parents=True, exist_ok=True)
    today = today or dt.date.today()
    final = root / today.isoformat()
    old_umask = os.umask(0o077)
    try:
        work = Path(tempfile.mkdtemp(prefix=".kura-backup-", dir=root))
    finally:
        os.umask(old_umask)
    plain = work / "plain"
    out = work / "out"
    plain.mkdir(mode=0o700)
    out.mkdir(mode=0o700)
    try:
        items: list[tuple[str, Path]] = []
        svc.db.backup_to(plain / "kura.db")
        items.append(("kura.db", plain / "kura.db"))
        if _git_bundle(svc, plain / "git.bundle"):
            items.append(("git.bundle", plain / "git.bundle"))
        for source in [n for n in svc.gits if n != "vault"]:  # sources annexes en écriture
            name = f"git-{source}.bundle"
            if _git_bundle(svc, plain / name, source):
                items.append((name, plain / name))
        cdir = config_dir(settings)
        if cfg.include_config and cdir is not None and cdir.is_dir():
            _tar_config(cdir, plain / "config.tar")
            items.append(("config.tar", plain / "config.tar"))
        files: dict[str, str] = {}
        for name, src in items:
            if rcpts:
                dest = out / (name + AGE_SUFFIX)
                pyrage.encrypt_file(str(src), str(dest), rcpts)
            else:
                dest = out / name
                shutil.copy2(src, dest)
            os.chmod(dest, 0o600)
            files[dest.name] = _sha256(dest)
            src.unlink()
        manifest = {
            "kura_version": __version__,
            "schema_version": svc.db.schema_version(),
            "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "encrypted": bool(rcpts),
            "files": files,
        }
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        os.chmod(out / "manifest.json", 0o600)
        if final.exists():
            shutil.rmtree(final)
        out.rename(final)
        os.chmod(final, 0o700)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    pruned = prune(root, cfg.keep_days, today)
    log.info("backup_done", extra={"files": sorted(files), "pruned": pruned, "encrypted": bool(rcpts)})
    return BackupResult(final, files, bool(rcpts), pruned)


def scheduled_backup(svc: Services) -> None:
    """Appelée par le planificateur (03:00). Un échec lève une alerte, jamais d'exception."""
    try:
        res = run_backup(svc)
        svc.audit.admin("backup", "ok", ip="scheduler", files=sorted(res.files), encrypted=res.encrypted)
    except Exception as e:
        log.error("backup_failed", extra={"error": type(e).__name__})
        svc.alerts.raise_alert("backup_failure", f"sauvegarde en échec : {str(e)[:200]}", dedupe=True)
        svc.audit.admin("backup", "error", ip="scheduler", error=type(e).__name__)


# -- restauration -----------------------------------------------------------------------
def load_identities(identity_file: Path) -> list[pyrage.x25519.Identity]:
    ids = []
    for line in Path(identity_file).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            try:
                ids.append(pyrage.x25519.Identity.from_str(line))
            except Exception as e:
                raise BackupError("fichier d'identité age invalide") from e
    if not ids:
        raise BackupError("aucune identité age dans le fichier")
    return ids


def verify_manifest(src: Path) -> dict[str, object]:
    manifest = json.loads((src / "manifest.json").read_text())
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise BackupError("manifest invalide")
    for name, digest in files.items():
        if "/" in name or name.startswith("."):
            raise BackupError("manifest invalide")
        if _sha256(src / name) != digest:
            raise BackupError(f"empreinte invalide : {name}")
    return manifest


def run_restore(src: Path, target: Path, identity_file: Path | None) -> dict[str, Path]:
    src, target = Path(src), Path(target)
    if target.exists() and any(target.iterdir()):
        raise BackupError("le dossier cible doit être vide (aucun écrasement)")
    manifest = verify_manifest(src)
    files: dict[str, str] = manifest["files"]  # type: ignore[assignment]
    encrypted = bool(manifest.get("encrypted"))
    if encrypted and identity_file is None:
        raise BackupError("sauvegarde chiffrée : --identity requis")
    ids = load_identities(identity_file) if encrypted and identity_file is not None else []
    old_umask = os.umask(0o077)
    try:
        target.mkdir(parents=True, exist_ok=True)
        tmp = target / ".restore-tmp"
        tmp.mkdir()
        plain: dict[str, Path] = {}
        for name in files:
            base = name[: -len(AGE_SUFFIX)] if encrypted and name.endswith(AGE_SUFFIX) else name
            dest = tmp / base
            if encrypted:
                pyrage.decrypt_file(str(src / name), str(dest), ids)
            else:
                shutil.copy2(src / name, dest)
            plain[base] = dest
        out: dict[str, Path] = {}
        if "kura.db" in plain:
            (target / "data").mkdir()
            db_path = target / "data" / "kura.db"
            plain["kura.db"].rename(db_path)
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise BackupError("base restaurée corrompue")
            out["data"] = target / "data"
        if "git.bundle" in plain:
            git_dir = target / "git"
            subprocess.run(
                [
                    "git",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "clone",
                    "--quiet",
                    "--bare",
                    "--",
                    str(plain["git.bundle"]),
                    str(git_dir),
                ],
                check=True,
                capture_output=True,
                timeout=600,
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "HOME": str(target),
                    "GIT_TERMINAL_PROMPT": "0",
                },
            )
            out["git"] = git_dir
        if "config.tar" in plain:
            cdir = target / "config"
            cdir.mkdir()
            with tarfile.open(plain["config.tar"]) as tar:
                tar.extractall(cdir, filter="data")
            out["config"] = cdir
        shutil.rmtree(tmp)
    finally:
        os.umask(old_umask)
    return out
