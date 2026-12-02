"""Accès SQLite (WAL) et migrations versionnées maison.

Un seul processus, un seul worker : une connexion partagée protégée par un verrou suffit
(les accès sont courts). Les fonctions SQL de politique (``kura_visible``) sont enregistrées
sur la connexion pour que le filtrage de visibilité se fasse DANS les requêtes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from kura.policy import SQL_FUNCTIONS
from kura.util import iso, utcnow

log = logging.getLogger("kura.db")

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def _migrations() -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    pkg = resources.files("kura.migrations")
    for entry in pkg.iterdir():
        m = _MIGRATION_RE.match(entry.name)
        if m:
            out.append((int(m.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    out.sort()
    return out


def latest_version() -> int:
    migs = _migrations()
    return migs[-1][0] if migs else 0


class Database:
    def __init__(
        self, path: Path, *, functions: Sequence[tuple[str, int, Callable[..., Any]]] = SQL_FUNCTIONS
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        old_umask = os.umask(0o077)
        try:
            self._conn = sqlite3.connect(
                str(self.path), isolation_level=None, check_same_thread=False, timeout=15
            )
        finally:
            os.umask(old_umask)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=15000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        for name, nargs, fn in functions:
            self._conn.create_function(name, nargs, fn, deterministic=True)

    # -- accès bas niveau -------------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def fetchall(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def fetchone(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> Any:
        row = self.fetchone(sql, params)
        return None if row is None else row[0]

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- migrations ---------------------------------------------------------------------
    def schema_version(self) -> int:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version "
                "(version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
            )
            v = self._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            return int(v or 0)

    def pending_migrations(self) -> list[int]:
        cur = self.schema_version()
        return [v for v, _, _ in _migrations() if v > cur]

    def migrate(self, *, backup_dir: Path | None = None) -> list[int]:
        """Applique les migrations manquantes. Si la base contient déjà des données et
        qu'une migration est en attente, une copie (API backup SQLite) est faite avant."""
        applied: list[int] = []
        cur = self.schema_version()
        pending = [(v, n, sql) for v, n, sql in _migrations() if v > cur]
        if not pending:
            return applied
        if cur > 0:
            dest_dir = backup_dir or self.path.parent
            dest = dest_dir / f"kura-pre-migrate-v{cur}-{utcnow().strftime('%Y%m%dT%H%M%S')}.db"
            self.backup_to(dest)
            log.info("db_backup_before_migration", extra={"dest": str(dest)})
        for v, name, sql in pending:
            with self._lock:
                try:
                    self._conn.executescript("BEGIN IMMEDIATE;\n" + sql + "\nCOMMIT;")
                except Exception:
                    with contextlib.suppress(sqlite3.OperationalError):
                        self._conn.execute("ROLLBACK")
                    raise
                self._conn.execute(
                    "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)", (v, iso())
                )
            log.info("db_migration_applied", extra={"version": v, "migration": name})
            applied.append(v)
        return applied

    def backup_to(self, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        old_umask = os.umask(0o077)
        try:
            target = sqlite3.connect(str(dest))
        finally:
            os.umask(old_umask)
        try:
            with self._lock:
                self._conn.backup(target)
        finally:
            target.close()
        return dest

    # -- table settings (surcharges éditables depuis l'admin) ----------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.fetchone("SELECT value_json FROM settings WHERE key = ?", (key,))
        return default if row is None else json.loads(row[0])

    def all_settings(self) -> dict[str, Any]:
        return {r[0]: json.loads(r[1]) for r in self.fetchall("SELECT key, value_json FROM settings")}

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings (key, value_json) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def delete_setting(self, key: str) -> None:
        self.execute("DELETE FROM settings WHERE key = ?", (key,))
