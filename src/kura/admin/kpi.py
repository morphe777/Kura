"""KPI du tableau de bord : agrégats de ``audit_log`` (appels MCP) sur 24 h ou 7 jours.

Tout est calculé côté serveur ; les graphiques sont du SVG rendu par le gabarit
(aucun JS, compatible CSP stricte). Les tranches horaires suivent l'heure locale du
conteneur (``TZ``, tzdata dans l'image, cf. E47) ; le stockage reste en UTC.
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


def compute(db: Database, period: Period, now: dt.datetime) -> dict[str, Any]:
    end_dt = now
    start_dt = now - period.span
    start, end, prev_start = iso(start_dt), iso(end_dt), iso(start_dt - period.span)

    cur = _totals(db, start, end)
    prev = _totals(db, prev_start, start)
    durations = [
        int(r[0])
        for r in db.fetchall("SELECT duration_ms FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ?", (start, end))
    ]
    failed = cur["requests"] - cur["ok"]
    tiles = [
        {"label": "Requêtes", "value": cur["requests"], "delta": _delta(cur["requests"], prev["requests"])},
        {"label": "Agents actifs", "value": cur["agents"], "delta": None},
        {
            "label": "Échecs",
            "value": failed,
            "sub": f"{round(failed * 100 / cur['requests'])} %" if cur["requests"] else "—",
            "hint": f"{cur['refusals']} refus · {cur['quotas']} quotas · {cur['errors']} erreurs",
            "alert": failed > 0,
        },
        {"label": "Écritures", "value": cur["writes"], "delta": _delta(cur["writes"], prev["writes"])},
        {
            "label": "Latence p95",
            "value": f"{_percentile(durations, 0.95)} ms",
            "sub": f"médiane {_percentile(durations, 0.5)} ms",
            "hint": None,
        },
        {
            "label": "Données servies",
            "value": human_bytes(cur["bytes_out"]),
            "delta": _delta(cur["bytes_out"], prev["bytes_out"]),
        },
    ]

    # Activité par tranche (heure locale), empilée : succès / échecs.
    local_tz = dt.datetime.now().astimezone().tzinfo
    step_h = int(period.bucket.total_seconds() // 3600)
    first = start_dt.astimezone(local_tz).replace(minute=0, second=0, microsecond=0)
    first -= dt.timedelta(hours=first.hour % step_h)
    n = int((end_dt.astimezone(local_tz) - first) / period.bucket) + 1
    buckets = [{"start": first + i * period.bucket, "ok": 0, "ko": 0} for i in range(n)]
    for hour, ok, ko in db.fetchall(
        "SELECT substr(ts, 1, 13) AS h, SUM(status = 'ok'), SUM(status <> 'ok') FROM audit_log "
        "WHERE kind='mcp' AND ts >= ? AND ts < ? GROUP BY h",
        (start, end),
    ):
        t = dt.datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=dt.UTC).astimezone(local_tz)
        i = int((t - first) / period.bucket)
        if 0 <= i < n:
            buckets[i]["ok"] += int(ok)
            buckets[i]["ko"] += int(ko)
    peak = max((b["ok"] + b["ko"] for b in buckets), default=0)
    chart = _activity_chart(buckets, peak, period)

    # Qui appelle : volume par jeton + ventilation.
    marks = ",".join("?" for _ in WRITE_TOOLS)
    callers = [
        dict(r)
        for r in db.fetchall(
            "SELECT COALESCE(token_name, '(inconnu)') AS name, COUNT(*) AS requests, "  # noqa: S608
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
        c["last"] = _short_local(str(c["last_ts"]), local_tz)

    tools = _bars(
        [
            (str(r[0]), int(r[1]))
            for r in db.fetchall(
                "SELECT tool_or_action, COUNT(*) AS n FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ? "
                "GROUP BY tool_or_action ORDER BY n DESC LIMIT 6",
                (start, end),
            )
        ]
    )
    read_counts: dict[str, int] = {}
    for (notes_json,) in db.fetchall(
        "SELECT notes_json FROM audit_log WHERE kind='mcp' AND ts >= ? AND ts < ? AND status='ok' "
        "AND tool_or_action='read_note'",
        (start, end),
    ):
        for p in json.loads(notes_json or "[]"):
            read_counts[str(p)] = read_counts.get(str(p), 0) + 1
    top_notes = _bars(sorted(read_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5])

    return {
        "period": period,
        "tz_name": dt.datetime.now().astimezone().tzname() or "UTC",
        "periods": list(PERIODS.values()),
        "tiles": tiles,
        "chart": chart,
        "callers": callers,
        "tools": tools,
        "top_notes": top_notes,
    }


def _short_local(ts: str, tz: dt.tzinfo | None) -> str:
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz)
    except ValueError:
        return ts
    return t.strftime("%d/%m %H:%M")


# Géométrie du graphique d'activité (viewBox fixe, mis à l'échelle par CSS).
CHART_W, CHART_H, PAD_L, PAD_B, PAD_T = 1200, 220, 34, 22, 8


def _nice_max(v: int) -> int:
    if v <= 4:
        return 4
    for m in (5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000):
        if v <= m:
            return m
    return int(-(-v // 10000) * 10000)


def _activity_chart(buckets: list[dict[str, Any]], peak: int, period: Period) -> dict[str, Any]:
    top = _nice_max(peak)
    plot_w, plot_h = CHART_W - PAD_L, CHART_H - PAD_B - PAD_T
    slot = plot_w / max(1, len(buckets))
    bar_w = max(2.0, slot - 2)  # 2 px d'espace entre barres
    base_y = PAD_T + plot_h
    bars = []
    for i, b in enumerate(buckets):
        x = PAD_L + i * slot + (slot - bar_w) / 2
        h_ok = plot_h * b["ok"] / top
        h_ko = plot_h * b["ko"] / top
        if h_ok and h_ko:  # 1,5 px de fond entre les deux segments empilés
            h_ko = max(1.0, h_ko - 1.5)
            h_ok_gap = 1.5
        else:
            h_ok_gap = 0.0
        start: dt.datetime = b["start"]
        bars.append(
            {
                "x": round(x, 2),
                "w": round(bar_w, 2),
                "ok_y": round(base_y - h_ok, 2),
                "ok_h": round(h_ok, 2),
                "ko_y": round(base_y - h_ok - h_ok_gap - h_ko, 2),
                "ko_h": round(h_ko, 2),
                "title": f"{start.strftime('%d/%m %Hh')} : {b['ok']} succès, {b['ko']} échecs",
            }
        )
    ticks = [{"y": round(base_y - plot_h * f, 2), "label": int(top * f)} for f in (0, 0.5, 1)]
    every = 6 if period.key == "24h" else 4
    xlabels = [
        {"x": round(PAD_L + i * slot + slot / 2, 2), "label": _xlabel(b["start"], period)}
        for i, b in enumerate(buckets)
        if i % every == 0 and PAD_L + i * slot + slot / 2 < CHART_W - 25  # pas d'étiquette rognée
    ]
    return {
        "w": CHART_W,
        "h": CHART_H,
        "pad_l": PAD_L,
        "base_y": base_y,
        "bars": bars,
        "ticks": ticks,
        "xlabels": xlabels,
        "empty": peak == 0,
    }


JOURS = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")


def _xlabel(t: dt.datetime, period: Period) -> str:
    if period.key == "24h":
        return t.strftime("%Hh")
    return f"{JOURS[t.weekday()]} {t.day}"
