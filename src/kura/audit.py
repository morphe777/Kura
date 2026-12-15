"""Journal d'audit append-only (table ``audit_log``), SANS contenu de note.

Les arguments enregistrés sont filtrés par :func:`sanitize_args` : chemins, requêtes, limites,
noms de clés et TAILLES des textes ; jamais les textes eux-mêmes.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Mapping
from typing import Any

from kura.db import Database
from kura.util import dumps, iso, utcnow

log = logging.getLogger("kura.audit")

# Arguments dont la valeur est conservée telle quelle (métadonnées, pas de contenu).
_KEEP = {
    "path",
    "id",
    "query",
    "limit",
    "path_prefix",
    "type",
    "project",
    "folder",
    "recursive",
    "cursor",
    "section",
    "heading",
    "category",
    "confidence",
    "source",
    "expected_etag",
    "expected_hash",
    "domain",
    "name",
    "new_name",
    "memento_id",
    "area",
    "status",
}
# Arguments textuels dont on ne garde que la longueur.
_SIZE_ONLY = {"old_text", "new_text", "content", "description", "evidence", "title", "new_title"}


def sanitize_args(args: Mapping[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (args or {}).items():
        if k in _KEEP:
            if isinstance(v, str):
                out[k] = v[:512]
            elif isinstance(v, int | float | bool) or v is None:
                out[k] = v
            else:
                out[k] = f"<{type(v).__name__}>"
        elif k in _SIZE_ONLY:
            out[f"{k}_len"] = len(v) if isinstance(v, str) else None
        elif k in ("fields", "frontmatter") and isinstance(v, Mapping):
            out["fields_keys"] = sorted(str(x) for x in v)[:50]
        elif k in ("projects", "tags", "areas"):
            out[f"{k}_count"] = len(v) if isinstance(v, list) else None
        else:
            out[f"{k}_present"] = True
    return out


class Audit:
    def __init__(self, db: Database) -> None:
        self.db = db

    def write(
        self,
        *,
        kind: str,
        action: str,
        channel: str = "mcp",
        status: str,
        token_id: str | None = None,
        token_name: str | None = None,
        ip: str | None = None,
        args: Mapping[str, Any] | None = None,
        notes: list[str] | None = None,
        bytes_out: int = 0,
        duration_ms: int = 0,
        commit_sha: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO audit_log (ts, kind, token_id, token_name, ip, tool_or_action, args_json, status, "
            "notes_json, bytes_out, duration_ms, commit_sha, request_id, channel) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                iso(),
                kind,
                token_id,
                token_name,
                ip,
                action,
                dumps(dict(args or {})),
                status,
                dumps(sorted(set(notes or []))[:500]),
                int(bytes_out),
                int(duration_ms),
                commit_sha,
                request_id,
                channel if channel in ("mcp", "api") else "mcp",
            ),
        )

    def admin(self, action: str, status: str = "ok", ip: str | None = None, **args: Any) -> None:
        self.write(kind="admin", action=action, status=status, ip=ip, args=args)

    def security(
        self,
        action: str,
        status: str,
        ip: str | None = None,
        token_id: str | None = None,
        token_name: str | None = None,
        **args: Any,
    ) -> None:
        self.write(
            kind="security", action=action, status=status, ip=ip, token_id=token_id, token_name=token_name, args=args
        )

    def purge(self, retention_days: int) -> int:
        cutoff = iso(utcnow() - dt.timedelta(days=max(30, retention_days)))
        cur = self.db.execute("DELETE FROM audit_log WHERE ts < ?", (cutoff,))
        return cur.rowcount

    # -- reconstruction des compteurs anti-siphon après redémarrage ----------------------
    def recent_mcp(self, token_id: str, since: dt.datetime) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT ts, tool_or_action, status, notes_json, bytes_out FROM audit_log "
            "WHERE kind='mcp' AND token_id=? AND ts >= ? ORDER BY ts",
            (token_id, iso(since)),
        )
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["notes"] = json.loads(d.pop("notes_json") or "[]")
            except ValueError:
                d["notes"] = []
            out.append(d)
        return out
