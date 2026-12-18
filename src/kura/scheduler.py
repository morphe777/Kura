"""Tâches internes : rescan de l'index, balayage git, sauvegarde quotidienne, purges, Inbox, Telegram."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import time
from collections.abc import Awaitable, Callable

import anyio

from kura.config import Settings
from kura.services import Runtime, Services
from kura.tlsmanager import TlsManager
from kura.util import iso, utcnow

log = logging.getLogger("kura.scheduler")

GIT_RETRY_SECONDS = 300.0  # reprise des commits en échec (E87)


def seconds_until(hhmm: str, now: dt.datetime | None = None) -> float:
    """Secondes jusqu'à la prochaine occurrence de ``HH:MM`` (heure locale)."""
    now = now or dt.datetime.now().astimezone()
    h, m = (int(x) for x in hhmm.split(":", 1))
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    return (target - now).total_seconds()


def rescan_interval(settings: Settings, runtime: Runtime) -> float:
    """Intervalle effectif du scan de l'index : 600 s avec le watcher (filet de sécurité), sinon le réglage."""
    return 600.0 if settings.vault.watch else float(runtime.rescan_seconds())


def purge_housekeeping(svc: Services) -> dict[str, int]:
    """Purge de rétention de l'audit + nettoyage des sessions et tentatives de login anciennes."""
    n_audit = svc.audit.purge(svc.runtime.audit_retention_days())
    old = iso(utcnow() - dt.timedelta(days=30))
    n_login = svc.db.execute("DELETE FROM login_attempts WHERE ts < ?", (old,)).rowcount
    idle = iso(utcnow() - dt.timedelta(hours=svc.settings.admin.session_absolute_hours))
    n_sess = svc.db.execute("DELETE FROM admin_sessions WHERE created_at < ?", (idle,)).rowcount
    return {"audit": n_audit, "login_attempts": n_login, "sessions": n_sess}


class Scheduler:
    def __init__(
        self, svc: Services, backup: Callable[[Services], object] | None = None, tls: TlsManager | None = None
    ) -> None:
        self.svc = svc
        self.backup = backup
        self.tls = tls
        self._tasks: list[asyncio.Task[None]] = []

    async def _loop(
        self, name: str, interval: Callable[[], float], fn: Callable[[], object], *, live: bool = False
    ) -> None:
        while True:
            if live:
                # Intervalle relu chaque seconde : un réglage changé dans l'admin s'applique sans attendre
                # la fin de l'attente en cours (E78).
                start = time.monotonic()
                while time.monotonic() - start < max(1.0, interval()):  # noqa: ASYNC110 (relecture voulue)
                    await asyncio.sleep(1.0)
            else:
                await asyncio.sleep(max(1.0, interval()))
            try:
                await anyio.to_thread.run_sync(fn)
            except Exception:
                log.exception("scheduled_task_failed", extra={"task": name})

    def start(self) -> None:
        s = self.svc.settings
        jobs: list[tuple[str, Callable[[], float], Callable[[], object]]] = []
        rt = self.svc.runtime
        self._tasks.append(
            asyncio.create_task(
                self._loop("rescan", lambda: rescan_interval(s, rt), self.svc.indexer.scan, live=True),
                name="kura-rescan",
            )
        )
        # E70 : ajout automatique du front matter (sans effet tant que l'interrupteur est désactivé).
        from kura.normalize import normalize

        jobs.append(("frontmatter", lambda: 60.0, lambda: normalize(self.svc)))
        if s.git.enabled:
            jobs.append(("git_retry", lambda: GIT_RETRY_SECONDS, self._retry_commits))
            jobs.append(("git_sweep", lambda: s.git.sweep_minutes * 60.0, self._sweep))
        jobs.append(("housekeeping", lambda: 6 * 3600.0, lambda: purge_housekeeping(self.svc)))
        if s.backup.enabled and self.backup is not None:
            backup = self.backup
            jobs.append(("backup", lambda: seconds_until(s.backup.time), lambda: backup(self.svc)))
        if self.tls is not None:
            jobs.append(("tls_renew", lambda: 24 * 3600.0, self.tls.maybe_renew))
        # E56 / E57 : Inbox des agents, alertes et rapport hebdomadaire Telegram (inactifs si non configurés).
        from kura.notify import Notifier, check_inbox

        notifier = Notifier(self.svc)
        jobs.append(("inbox_check", lambda: 600.0, lambda: check_inbox(self.svc)))
        from kura.watch import check_reads  # E98 : surveillance des lectures (coupée tant qu'aucun seuil)

        jobs.append(("read_watch", lambda: 600.0, lambda: check_reads(self.svc)))
        jobs.append(("notify_alerts", lambda: 60.0, notifier.push_alerts))
        jobs.append(("weekly_report", lambda: 900.0, notifier.weekly_report))
        for name, iv, fn in jobs:
            self._tasks.append(asyncio.create_task(self._loop(name, iv, fn), name=f"kura-{name}"))

    def _retry_commits(self) -> None:
        """Commits d'agent en attente (E87) : sans effet quand la file est vide."""
        for g in self.svc.gits.values():
            g.retry_pending()

    def _sweep(self) -> None:
        failed: list[str] = []
        for name, g in self.svc.gits.items():
            try:
                g.sweep()
            except Exception as e:
                g.last_error = str(e)
                failed.append(name)
        if failed:
            self.svc.alerts.raise_alert("git_failure", f"balayage horaire en échec ({', '.join(failed)})")
            raise RuntimeError("git sweep")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()


Runner = Callable[[], Awaitable[None]]
