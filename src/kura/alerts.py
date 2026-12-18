"""Alertes admin (coupe-circuit, échec git, erreurs d'index, lockout, jeton en query string…)."""

from __future__ import annotations

import logging

from kura.db import Database
from kura.util import iso

log = logging.getLogger("kura.alerts")

KINDS = (
    "circuit_breaker",
    "git_failure",
    "index_error",
    "login_lockout",
    "token_in_query",
    "icloud_placeholder",
    "backup_failure",
    "inbox_backlog",
    "notify_failure",
    "read_watch",
    "git_revert",
)


class Alerts:
    def __init__(self, db: Database) -> None:
        self.db = db

    def raise_alert(
        self, kind: str, detail: str = "", *, token_id: str | None = None, dedupe: bool = True
    ) -> int | None:
        """Crée une alerte. Avec ``dedupe``, une alerte identique non acquittée n'est pas dupliquée."""
        if dedupe:
            existing = self.db.scalar(
                "SELECT id FROM alerts WHERE kind = ? AND detail = ? AND acknowledged_at IS NULL "
                "AND COALESCE(token_id, '') = COALESCE(?, '')",
                (kind, detail, token_id),
            )
            if existing:
                return None
        cur = self.db.execute(
            "INSERT INTO alerts (ts, kind, token_id, detail) VALUES (?, ?, ?, ?)",
            (iso(), kind, token_id, detail[:1000]),
        )
        log.warning("alert", extra={"kind": kind, "alert_token_id": token_id})
        return cur.lastrowid

    def acknowledge(self, alert_id: int) -> None:
        self.db.execute(
            "UPDATE alerts SET acknowledged_at = ? WHERE id = ? AND acknowledged_at IS NULL",
            (iso(), alert_id),
        )

    def open_alerts(self) -> list[dict[str, object]]:
        rows = self.db.fetchall("SELECT * FROM alerts WHERE acknowledged_at IS NULL ORDER BY ts DESC LIMIT 200")
        return [dict(r) for r in rows]
