"""Surveillance des lectures (E98) : repérer un agent qui recoupe beaucoup d'informations anodines.

Le coupe-circuit (``breaker.py``) suspend un jeton qui lit trop de notes en 15 minutes. Un agent qui aspire
lentement, ou qui pioche un peu partout, reste sous ce seuil. Toutes les 10 minutes, d'après l'audit (lectures
réussies de notes entières, ``READS``), pour chaque jeton actif :
- **volume** : notes différentes lues en 24 h (``watch_notes_day``) et en 7 jours (``watch_notes_week``) ;
- **étendue** : dossiers différents (``watch_folders_hour``) et catégories différentes (``watch_categories_hour``)
  lus en 1 h. Un agent normal reste dans son domaine.

Seuil dépassé (strictement) : alerte ``read_watch`` (admin, et Telegram s'il est activé), jamais de suspension.
Tous les seuils valent 0 par défaut (surveillance coupée). Le jeton du classifier (capacité Classement) est
exclu : il lit tout par construction. L'alerte ne contient ni chemin ni nom de catégorie.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from kura.categories import folder_of
from kura.services import READS, Services
from kura.util import iso, utcnow

log = logging.getLogger("kura.watch")

# clé du réglage -> (fenêtre, ce qui est compté, texte de l'alerte)
RULES: dict[str, tuple[dt.timedelta, str, str]] = {
    "watch_notes_day": (dt.timedelta(hours=24), "notes", "plus de {t} notes différentes lues en 24 h"),
    "watch_notes_week": (dt.timedelta(days=7), "notes", "plus de {t} notes différentes lues en 7 jours"),
    "watch_folders_hour": (dt.timedelta(hours=1), "folders", "lectures dans plus de {t} dossiers différents en 1 h"),
    "watch_categories_hour": (
        dt.timedelta(hours=1),
        "categories",
        "lectures dans plus de {t} catégories différentes en 1 h",
    ),
}


def check_reads(svc: Services, now: dt.datetime | None = None) -> list[str]:
    """Un passage. Renvoie les textes des alertes levées (déjà ouvertes comprises : dédupliquées)."""
    thresholds = {k: t for k, t in svc.runtime.watch_thresholds().items() if t > 0}
    if not thresholds:
        return []
    now = now or utcnow()
    oldest = now - max(RULES[k][0] for k in thresholds)
    marks = ",".join("?" * len(READS))
    raised: list[str] = []
    for tok in svc.tokens.list():
        if tok["status"] != "active":
            continue
        _grants, caps = svc.roles.access(tok["id"])
        if "classify" in caps:
            continue
        reads: list[tuple[str, str]] = []  # (horodatage, chemin)
        for ts, raw in svc.db.fetchall(
            "SELECT ts, notes_json FROM audit_log WHERE kind = 'mcp' AND status = 'ok' AND token_id = ? "  # noqa: S608
            f"AND ts >= ? AND tool_or_action IN ({marks})",
            (tok["id"], iso(oldest), *READS),
        ):
            try:
                paths = json.loads(raw or "[]")
            except ValueError:
                continue
            reads += [(ts, p) for p in paths if isinstance(p, str)]
        if not reads:
            continue
        cats = _categories(svc, {p for _, p in reads})
        for key, t in thresholds.items():
            window, what, text = RULES[key]
            since = iso(now - window)
            seen = {p for ts, p in reads if ts >= since}
            if what == "folders":
                n = len({folder_of(p) for p in seen})
            elif what == "categories":
                n = len({cats.get(p, "_unclassified") for p in seen})
            else:
                n = len(seen)
            if n > t:
                detail = f"Jeton {tok['name']} : " + text.format(t=t)
                svc.alerts.raise_alert("read_watch", detail, token_id=tok["id"])
                raised.append(detail)
    if raised:
        log.info("read_watch", extra={"alerts": len(raised)})
    return raised


def _categories(svc: Services, paths: set[str]) -> dict[str, Any]:
    """Catégorie actuelle de chaque note lue (minuscules ; absente = non classée)."""
    out: dict[str, Any] = {}
    items = sorted(paths)
    for i in range(0, len(items), 500):
        chunk = items[i : i + 500]
        for path, sens in svc.db.fetchall(
            f"SELECT path, sensitivity FROM notes WHERE path IN ({','.join('?' * len(chunk))})",  # noqa: S608
            chunk,
        ):
            out[path] = str(sens).lower() if sens else "_unclassified"
    return out
