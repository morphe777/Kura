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


# Dates du front matter (E63) : format des notes Obsidian de l'utilisateur, à la française,
# heure locale du conteneur. Ex. « 04-12-2026 08:57 » = 4 décembre 2026.
FM_DATE_FORMAT = "%d-%m-%Y %H:%M"
_FM_PARSE_FORMATS = ("%d-%m-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y")


def fm_now(now: dt.datetime | None = None) -> str:
    """Date-heure à écrire dans ``created`` / ``updated`` (heure locale)."""
    return (now or dt.datetime.now()).astimezone().strftime(FM_DATE_FORMAT)


def parse_fm_date(value: object) -> dt.datetime | None:
    """Date d'un front matter → datetime UTC. Accepte le format des notes (``JJ-MM-AAAA HH:mm``),
    ses variantes (sans heure, avec ``/``) et l'ISO ; ``None`` si illisible."""
    if isinstance(value, dt.datetime):
        d = value
    elif isinstance(value, dt.date):
        d = dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, str) and value.strip():
        v = value.strip()
        found: dt.datetime | None = None
        for f in _FM_PARSE_FORMATS:
            try:
                found = dt.datetime.strptime(v, f)
                break
            except ValueError:
                continue
        if found is None:
            try:
                found = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                return None
        d = found
    else:
        return None
    if d.tzinfo is None:
        d = d.astimezone()  # heure locale du conteneur
    return d.astimezone(dt.UTC)
