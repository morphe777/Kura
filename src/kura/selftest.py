"""``kura selftest fs`` : partie conteneur du test T-FS (docs/specs/06, 07 « Conteneur »).

S'exécute sur un DOSSIER DE TEST (jamais le vrai vault) préparé par ``tests/tfs/tfs-host.sh`` :
le script hôte crée ``<dir>/kura-selftest/.marker`` ; sans ce marqueur le test refuse de
démarrer. Les deux côtés se synchronisent par des fichiers dans ``kura-selftest/ctl/``.

1. Modif en place côté hôte (``printf x >> note.md``), 20 tours, note déjà lue (en cache) :
   le conteneur doit voir la nouvelle taille IMMÉDIATEMENT (échec si > 2 s).
2. Édition côté hôte (Obsidian, ou ``--auto`` côté script hôte) : visible en < 2 s.
3. Écriture atomique conteneur (tmp + rename) : l'hôte relit le contenu exact, l'édite,
   le conteneur voit l'édition.
4. (``--git-dir``) commit git conteneur : l'hôte voit le commit.
5. (``--rescan-copy``) rescan complet d'une copie du vault < 10 s (index temporaire).
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

SUBDIR = "kura-selftest"
MARKER = ".marker"


class SelftestError(Exception):
    pass


@dataclass
class Report:
    lines: list[tuple[str, str, str]] = field(default_factory=list)

    def add(self, level: str, step: str, detail: str) -> None:
        self.lines.append((level, step, detail))

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _, _ in self.lines)

    def text(self) -> str:
        return "\n".join(f"[{lv:<4}] {st} : {d}" for lv, st, d in self.lines)


def _wait(pred: Callable[[], bool], timeout: float, interval: float = 0.02) -> float | None:
    start = time.monotonic()
    while True:
        if pred():
            return time.monotonic() - start
        if time.monotonic() - start > timeout:
            return None
        time.sleep(interval)


def _read(p: Path) -> bytes:
    # Lecture sans cache applicatif : open/read/close à chaque fois.
    with open(p, "rb") as f:
        return f.read()


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.kura.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _signal(ctl: Path, name: str, value: str = "") -> None:
    _atomic_write(ctl / name, value.encode())


def run_selftest(
    directory: Path,
    *,
    rounds: int = 20,
    host_timeout: float = 300.0,
    git_dir: Path | None = None,
    rescan_copy: Path | None = None,
    wait: float = 0.0,
    say: Callable[[str], None] = print,
) -> Report:
    base = Path(directory) / SUBDIR
    if wait > 0:
        # Attend une session FRAÎCHE du script hôte : marqueur présent et pas de « done » d'un essai précédent
        # (le script hôte supprime le marqueur et ctl/* au démarrage, puis recrée le marqueur).
        say(f"En attente du script hôte (tests/tfs/tfs-host.sh) pendant {wait:.0f} s au plus…")
        _wait(lambda: (base / MARKER).is_file() and not (base / "ctl" / "done").exists(), wait, 0.5)
    if not (base / MARKER).is_file() or (base / "ctl" / "done").exists():
        raise SelftestError(
            f"{base / MARKER} absent : lancer d'abord tests/tfs/tfs-host.sh "
            "sur un DOSSIER DE TEST (jamais le vrai vault)"
        )
    ctl = base / "ctl"
    ctl.mkdir(exist_ok=True)
    rep = Report()
    note = base / "note.md"

    # -- 1. modifs en place, note en cache ------------------------------------------------
    say("Étape 1 : modifications en place côté hôte…")
    worst, late = 0.0, 0
    ok1 = True
    for i in range(1, rounds + 1):
        _read(note)  # la note est lue (donc potentiellement en cache) avant chaque modif
        _signal(ctl, f"ready{i}")
        flag = ctl / f"r{i}"
        if _wait(flag.is_file, host_timeout) is None:
            rep.add("FAIL", "1-modif-en-place", f"script hôte muet au tour {i}")
            ok1 = False
            break
        expected = int(_read(flag).decode().split()[0])
        if len(_read(note)) == expected:
            continue
        late += 1
        delay = _wait(lambda e=expected: len(_read(note)) == e, 2.0)
        if delay is None:
            rep.add(
                "FAIL",
                "1-modif-en-place",
                f"tour {i} : contenu périmé après 2 s (taille {len(_read(note))} ≠ {expected})",
            )
            ok1 = False
            break
        worst = max(worst, delay)
    if ok1:
        if late:
            rep.add(
                "FAIL",
                "1-modif-en-place",
                f"{late}/{rounds} lectures périmées à la première lecture "
                f"(rattrapées en {worst * 1000:.0f} ms max) : cache de métadonnées → pas de mise en service",
            )
        else:
            rep.add("OK", "1-modif-en-place", f"{rounds}/{rounds} modifications visibles immédiatement")

    # -- 2. édition hôte (Obsidian) visible < 2 s -------------------------------------------
    say("Étape 2 : éditer kura-selftest/obsidian.md dans Obsidian et enregistrer…")
    obs = base / "obsidian.md"
    before = _read(obs) if obs.exists() else b""
    _signal(ctl, "s2-ready")
    seen = _wait(lambda: obs.exists() and _read(obs) != before, host_timeout, 0.05)
    if seen is None:
        rep.add("FAIL", "2-edition-obsidian", "aucune modification vue (délai d'attente dépassé)")
    else:
        detected = time.time()
        lag = detected - obs.stat().st_mtime
        stamp = ctl / "s2-saved"
        if stamp.is_file():  # mode --auto : horodatage hôte de l'enregistrement
            lag = detected - float(_read(stamp).decode() or detected)
        level = "OK" if lag < 2.0 else "FAIL"
        rep.add(level, "2-edition-obsidian", f"visible {max(lag, 0) * 1000:.0f} ms après l'enregistrement")

    # -- 3. écriture atomique conteneur ----------------------------------------------------
    say("Étape 3 : écriture atomique depuis le conteneur…")
    payload = f"# Écrit par Kura\n\njeton {secrets.token_hex(8)}\n".encode()
    target = base / "from-container.md"
    _atomic_write(target, payload)
    _signal(ctl, "s3", hashlib.sha256(payload).hexdigest())
    if _wait((ctl / "s3-host").is_file, host_timeout) is None:
        rep.add("FAIL", "3-ecriture-atomique", "pas de retour du script hôte")
    else:
        verdict = _read(ctl / "s3-host").decode().strip()
        if verdict != "ok":
            rep.add("FAIL", "3-ecriture-atomique", f"hôte : {verdict[:200]}")
        elif _wait(lambda: _read(target).startswith(payload) and len(_read(target)) > len(payload), 2.0) is None:
            rep.add("FAIL", "3-ecriture-atomique", "édition hôte du fichier écrit par le conteneur non visible")
        else:
            rep.add(
                "OK",
                "3-ecriture-atomique",
                "contenu exact relu par l'hôte, rééditable, rééditions visibles "
                "(vérifier à la main : Obsidian + propagation iCloud sur l'iPad)",
            )

    # -- 4. git ------------------------------------------------------------------------------
    if git_dir is not None:
        say("Étape 4 : commit git depuis le conteneur…")
        try:
            sha = _git_commit(Path(git_dir), Path(directory), target)
            _signal(ctl, "s4", sha)
            if _wait((ctl / "s4-host").is_file, host_timeout) is None:
                rep.add("FAIL", "4-git", "pas de retour du script hôte")
            else:
                got = _read(ctl / "s4-host").decode().strip()
                rep.add(
                    "OK" if got == sha else "FAIL",
                    "4-git",
                    f"commit {sha[:10]} " + ("visible côté hôte" if got == sha else f"non vu côté hôte ({got[:40]})"),
                )
        except (OSError, subprocess.SubprocessError, SelftestError) as e:
            rep.add("FAIL", "4-git", f"commit impossible : {e}")
    else:
        rep.add("SKIP", "4-git", "--git-dir non fourni")

    # -- 5. rescan --------------------------------------------------------------------------
    if rescan_copy is not None:
        say("Étape 5 : rescan complet d'une copie du vault…")
        secs, n = time_rescan(Path(rescan_copy))
        rep.add("OK" if secs < 10 else "FAIL", "5-rescan", f"{n} notes indexées en {secs:.1f} s (seuil 10 s)")
    else:
        rep.add("SKIP", "5-rescan", "non mesuré ici : la prod journalise la durée de chaque scan (duration_s)")
    _signal(ctl, "done", "FAIL" if rep.failed else "OK")
    return rep


def _git_commit(git_dir: Path, work_tree: Path, file: Path) -> str:
    cfg = subprocess.run(
        ["git", f"--git-dir={git_dir}", "config", "--get", "kura.selftest"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": os.devnull},
    )
    if cfg.stdout.strip() != "true":
        raise SelftestError("dépôt de test attendu (créé par tfs-host.sh) : refus de toucher un vrai dépôt")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": tempfile.gettempdir(),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_LITERAL_PATHSPECS": "1",
        "GIT_AUTHOR_NAME": "kura-selftest",
        "GIT_AUTHOR_EMAIL": "selftest@kura.local",
        "GIT_COMMITTER_NAME": "kura",
        "GIT_COMMITTER_EMAIL": "kura@localhost",
    }
    base = [
        "git",
        f"--git-dir={git_dir}",
        f"--work-tree={work_tree}",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "commit.gpgsign=false",
    ]
    rel = os.path.relpath(file, work_tree)
    subprocess.run([*base, "add", "--", rel], check=True, capture_output=True, env=env, timeout=60)
    subprocess.run(
        [*base, "commit", "--no-verify", "--quiet", "--allow-empty", "-m", "kura selftest fs", "--", rel],
        check=True,
        capture_output=True,
        env=env,
        timeout=60,
    )
    return subprocess.run(
        [*base, "rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=env, timeout=60
    ).stdout.strip()


def time_rescan(copy: Path) -> tuple[float, int]:
    """Indexe une COPIE du vault dans une base temporaire (lecture seule sur la copie)."""
    from kura.config import load_settings
    from kura.db import Database
    from kura.indexer import Indexer
    from kura.vault import Vault

    tmp = Path(tempfile.mkdtemp(prefix="kura-rescan-"))
    try:
        db = Database(tmp / "t.db")
        db.migrate()
        settings = load_settings()
        excludes = settings.effective_excludes()
        vault = Vault(
            copy,
            excludes=lambda: excludes,
            inbox_dir=lambda: settings.vault.inbox_dir,
            guide_file=settings.vault.guide_file,
        )
        start = time.monotonic()
        Indexer(db, vault).scan(force=True)
        secs = time.monotonic() - start
        n = int(db.scalar("SELECT COUNT(*) FROM notes"))
        db.close()
        return secs, n
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
