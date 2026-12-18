"""KPI du tableau de bord : agrégats de ``audit_log`` (appels MCP) sur 24 h ou 7 jours.

Tous les chiffres sont calculés ici ; le front ne fait que les dessiner (SVG, sans style inline).
Les tranches suivent l'heure locale du conteneur (``TZ``, tzdata dans l'image, cf. E47) ; le
stockage reste en UTC. Refonte du tableau de bord : E101.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any

from kura import policy
from kura.db import Database
from kura.util import iso

REFUSALS = ("forbidden", "not_found")
QUOTAS = ("rate_limited",)
WRITE_TOOLS = sorted(policy.WRITE_TOOLS | policy.CREATE_TOOLS | {"flag_conflict"})


@dataclass(frozen=True)
class Period:
    key: str
    label: str
    span: dt.timedelta
    bucket: dt.timedelta


PERIODS = {
    "24h": Period("24h", "24 h", dt.timedelta(hours=24), dt.timedelta(hours=1)),
    "7d": Period("7d", "7 jours", dt.timedelta(days=7), dt.timedelta(hours=6)),
}
# Mini-histogrammes des tuiles : une barre par heure en 24 h, par jour en 7 jours (E101).
SPARK_BUCKET = {"24h": dt.timedelta(hours=1), "7d": dt.timedelta(days=1)}
FAIL_ALERT_PCT = 2.0  # « Qui appelle » : taux d'échec affiché en rouge au-delà (E101)
LATENCY_SCALE_MS = 200  # réglette de la tuile Latence, étendue à la centaine supérieure si le p95 dépasse
RECENT = dt.timedelta(hours=1)  # dernier appel « récent » (point vert)


def period_of(raw: str | None) -> Period:
    return PERIODS.get(raw or "", PERIODS["24h"])


def human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("o", "Ko", "Mo", "Go"):
        if size < 1024 or unit == "Go":
            return f"{size:.0f} {unit}" if unit == "o" else f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024
    return f"{n} o"  # pragma: no cover


def _delta(cur: int, prev: int) -> dict[str, Any] | None:
    """Variation vs période précédente ; None si rien à comparer."""
    if prev == 0:
        return None
    pct = round((cur - prev) * 100 / prev)
    return {"pct": pct, "sign": "up" if pct > 0 else "down" if pct < 0 else "flat"}


def _percentile(values: list[int], q: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def _totals(db: Database, start: str, end: str) -> dict[str, int]:
    marks = ",".join("?" for _ in WRITE_TOOLS)
    row = db.fetchone(
        "SELECT COUNT(*) AS requests, "  # noqa: S608
        "COUNT(DISTINCT token_name) AS agents, "
        "COALESCE(SUM(status = 'ok'), 0) AS ok, "
        "COALESCE(SUM(status IN ('forbidden','not_found')), 0) AS refusals, "
        "COALESCE(SUM(status = 'rate_limited'), 0) AS quotas, "
        f"COALESCE(SUM(status = 'ok' AND tool_or_action IN ({marks})), 0) AS writes, "
        "COALESCE(SUM(bytes_out), 0) AS bytes_out "
        "FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ?",
        [*WRITE_TOOLS, start, end],
    )
    out = {k: int(v or 0) for k, v in dict(row).items()} if row else {}
    out["errors"] = out.get("requests", 0) - out.get("ok", 0) - out.get("refusals", 0) - out.get("quotas", 0)
    return out


def _bars(items: list[tuple[str, int]], width: float = 100.0) -> list[dict[str, Any]]:
    top = max((v for _, v in items), default=0) or 1
    return [{"label": k, "value": v, "w": round(v * width / top, 2)} for k, v in items]


def _pct(part: int, whole: int) -> float:
    """Pourcentage à une décimale ; 0 si rien à diviser."""
    return round(part * 100 / whole, 1) if whole else 0.0


def _series(
    db: Database, start_dt: dt.datetime, end_dt: dt.datetime, bucket: dt.timedelta, tz: dt.tzinfo | None
) -> list[dict[str, Any]]:
    """Tranches de ``bucket`` (heure locale, alignées sur l'heure ou le jour) : requêtes, succès, échecs,
    écritures, octets servis. Une seule requête SQL, par heure UTC, ventilée ensuite."""
    step_h = int(bucket.total_seconds() // 3600)
    first = start_dt.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    first -= dt.timedelta(hours=first.hour % step_h)
    n = int((end_dt.astimezone(tz) - first) / bucket) + 1
    out: list[dict[str, Any]] = [
        {"start": first + i * bucket, "ok": 0, "ko": 0, "writes": 0, "bytes": 0} for i in range(n)
    ]
    marks = ",".join("?" for _ in WRITE_TOOLS)
    for hour, ok, ko, writes, nbytes in db.fetchall(
        "SELECT substr(ts, 1, 13) AS h, SUM(status = 'ok'), SUM(status <> 'ok'), "  # noqa: S608
        f"SUM(status = 'ok' AND tool_or_action IN ({marks})), COALESCE(SUM(bytes_out), 0) FROM audit_log "
        "WHERE kind='mcp' AND ts >= ? AND ts < ? GROUP BY h",
        [*WRITE_TOOLS, iso(start_dt), iso(end_dt)],
    ):
        t = dt.datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=dt.UTC).astimezone(tz)
        i = int((t - first) / bucket)
        if 0 <= i < n:
            b = out[i]
            b["ok"] += int(ok)
            b["ko"] += int(ko)
            b["writes"] += int(writes or 0)
            b["bytes"] += int(nbytes or 0)
    return out


def compute(db: Database, period: Period, now: dt.datetime) -> dict[str, Any]:
    end_dt = now
    start_dt = now - period.span
    start, end, prev_start = iso(start_dt), iso(end_dt), iso(start_dt - period.span)
    local_tz = dt.datetime.now().astimezone().tzinfo

    cur = _totals(db, start, end)
    prev = _totals(db, prev_start, start)
    durations = [
        int(r[0])
        for r in db.fetchall("SELECT duration_ms FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ?", (start, end))
    ]
    failed = cur["requests"] - cur["ok"]
    spark = _series(db, start_dt, end_dt, SPARK_BUCKET[period.key], local_tz)
    p50, p95 = _percentile(durations, 0.5), _percentile(durations, 0.95)
    kpis = {
        "requests": {
            "value": cur["requests"],
            "delta": _delta(cur["requests"], prev["requests"]),
            "spark": [b["ok"] + b["ko"] for b in spark],
        },
        "agents": {"value": cur["agents"]},  # segments par jeton actif : ajoutés par AdminCore.dashboard
        "failures": {
            "value": failed,
            "rate": _pct(failed, cur["requests"]),
            "refusals": cur["refusals"],
            "quotas": cur["quotas"],
            "errors": cur["errors"],
        },
        "writes": {
            "value": cur["writes"],
            "delta": _delta(cur["writes"], prev["writes"]),
            "spark": [b["writes"] for b in spark],
        },
        "latency": {"p50": p50, "p95": p95, "scale": max(LATENCY_SCALE_MS, -(-p95 // 100) * 100)},
        "bytes": {
            "value": human_bytes(cur["bytes_out"]),
            "raw": cur["bytes_out"],
            "delta": _delta(cur["bytes_out"], prev["bytes_out"]),
            "spark": [b["bytes"] for b in spark],
        },
    }

    # Activité par tranche (heure locale), empilée : succès / échecs.
    chart = _activity_chart(_series(db, start_dt, end_dt, period.bucket, local_tz), period)

    # Qui appelle : volume par jeton + ventilation.
    marks = ",".join("?" for _ in WRITE_TOOLS)
    callers = [
        dict(r)
        for r in db.fetchall(
            "SELECT COALESCE(token_name, '(inconnu)') AS name, MAX(token_id) AS token_id, COUNT(*) AS requests, "  # noqa: S608
            "SUM(status <> 'ok') AS failed, "
            f"SUM(status = 'ok' AND tool_or_action IN ({marks})) AS writes, MAX(ts) AS last_ts "
            "FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ? GROUP BY token_name ORDER BY requests DESC",
            [*WRITE_TOOLS, start, end],
        )
    ]
    distinct = {
        r[0]: r[1]
        for r in db.fetchall(
            "SELECT COALESCE(a.token_name, '(inconnu)'), COUNT(DISTINCT j.value) "
            "FROM audit_log a, json_each(a.notes_json) j "
            "WHERE a.kind='mcp' AND a.ts >= ? AND a.ts < ? AND a.status='ok' AND a.tool_or_action='read_note' "
            "GROUP BY a.token_name",
            (start, end),
        )
    }
    bars = _bars([(c["name"], int(c["requests"])) for c in callers])
    for c, b in zip(callers, bars, strict=True):
        c["w"] = b["w"]
        c["share"] = round(int(c["requests"]) * 100 / cur["requests"]) if cur["requests"] else 0
        c["distinct"] = distinct.get(c["name"], 0)
        c["fail_rate"] = _pct(int(c["failed"]), int(c["requests"]))
        c["fail_alert"] = c["fail_rate"] > FAIL_ALERT_PCT
        last = _parse(str(c["last_ts"]))
        c["recent"] = last is not None and now - last < RECENT

    tool_rows = [
        (str(r[0]), int(r[1]))
        for r in db.fetchall(
            "SELECT tool_or_action, COUNT(*) AS n FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ? "
            "GROUP BY tool_or_action ORDER BY n DESC LIMIT 6",
            (start, end),
        )
    ]
    tools = _bars(tool_rows)
    for t in tools:
        t["pct"] = round(t["value"] * 100 / cur["requests"]) if cur["requests"] else 0
    read_counts: dict[str, int] = {}
    for (notes_json,) in db.fetchall(
        "SELECT notes_json FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ? AND status='ok' "
        "AND tool_or_action='read_note'",
        (start, end),
    ):
        for p in json.loads(notes_json or "[]"):
            read_counts[str(p)] = read_counts.get(str(p), 0) + 1
    top_notes = _bars(sorted(read_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5])
    for t in top_notes:
        t["title"], t["folder"] = note_title_folder(t["label"])

    return {
        "period": period,
        "now": iso(now),
        "tz_name": dt.datetime.now().astimezone().tzname() or "UTC",
        "periods": list(PERIODS.values()),
        "totals": cur,
        "kpis": kpis,
        "chart": chart,
        "callers": callers,
        "tools": tools,
        "tools_total": cur["requests"],
        "top_notes": top_notes,
    }


def note_title_folder(path: str) -> tuple[str, str]:
    """« source:Dossier/Sous/Note.md » → (« Note », « source:Dossier/Sous ») ; racine : dossier vide."""
    prefix, _, rel = path.rpartition(":") if ":" in path.split("/", 1)[0] else ("", "", path)
    folder, _, name = rel.rpartition("/")
    title = name[:-3] if name.lower().endswith(".md") else name
    if prefix:
        folder = f"{prefix}:{folder}"
    return title, folder


def _parse(ts: str) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def _nice_max(v: int) -> int:
    """Haut de l'axe Y : divisible en 4 intervalles entiers (5 lignes de grille), au plus près de ``v``."""
    if v <= 4:
        return 4
    scale = 1
    while True:
        for m in (4, 8, 12, 16, 20, 40, 60, 80):
            if v <= m * scale:
                return m * scale
        scale *= 10


JOURS = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")


def _activity_chart(buckets: list[dict[str, Any]], period: Period) -> dict[str, Any]:
    """Données du graphique d'activité ; la géométrie (largeur réelle) est faite par le front."""
    peak_b = max(buckets, key=lambda b: b["ok"] + b["ko"], default=None)
    peak = (peak_b["ok"] + peak_b["ko"]) if peak_b else 0
    top = _nice_max(peak)
    step_h = int(period.bucket.total_seconds() // 3600)
    bars = []
    for b in buckets:
        start: dt.datetime = b["start"]
        if period.key == "24h":
            label = f"{start:%H}h"
            axis = start.hour % 3 == 0
        else:
            end_h = (start.hour + step_h) % 24
            label = f"{JOURS[start.weekday()]} {start.day} · {start:%H}h–{end_h:02d}h"
            axis = start.hour == 0
        bars.append(
            {
                "label": label,
                "axis": (f"{start:%H}h" if period.key == "24h" else f"{JOURS[start.weekday()]} {start.day}")
                if axis
                else None,
                "ok": b["ok"],
                "ko": b["ko"],
            }
        )
    peak_label = None
    if peak_b and peak:
        peak_label = f"{peak_b['start']:%H}h" if period.key == "24h" else bars[buckets.index(peak_b)]["label"]
    return {
        "bars": bars,
        "max": top,
        "ticks": [top * i // 4 for i in range(5)],
        "step_h": step_h,
        "peak": {"label": peak_label, "value": peak},
        "total": sum(b["ok"] + b["ko"] for b in buckets),
        "empty": peak == 0,
    }
