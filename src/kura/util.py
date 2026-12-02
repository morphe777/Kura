"""Petits utilitaires partagés (horodatage, identifiants, JSON)."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from ulid import ULID


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def iso(ts: dt.datetime | None = None) -> str:
    """ISO 8601 UTC à la milliseconde, format comparable lexicographiquement
    (identique à ``strftime('%Y-%m-%dT%H:%M:%fZ')`` de SQLite)."""
    ts = (ts or utcnow()).astimezone(dt.UTC)
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def parse_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    v = value.strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    d = dt.datetime.fromisoformat(v)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.UTC)
    return d


def today() -> dt.date:
    return dt.datetime.now().astimezone().date()


def new_id() -> str:
    return str(ULID())


def json_default(o: Any) -> Any:
    if isinstance(o, dt.datetime | dt.date | dt.time):
        return o.isoformat()
    if isinstance(o, set | frozenset | tuple):
        return list(o)
    return str(o)


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, default=json_default, separators=(",", ":"))
