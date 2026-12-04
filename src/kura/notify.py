"""Notifications Telegram (docs/ECARTS.md E57) et contrôle de l'Inbox des agents (E56).

Seul appel réseau SORTANT de Kura, désactivé par défaut, activé depuis l'admin :
``POST https://api.telegram.org/bot<jeton>/sendMessage`` (https://core.telegram.org/bots/api#sendmessage),
texte en ``parse_mode=HTML``. Rien d'autre ne sort : ni contenu de note, ni chemin de note.

- **Alertes** : chaque alerte nouvelle est envoyée (regroupées par passage, toutes les minutes).
- **Rapport hebdomadaire** : quelques KPI d'anomalies, le jour et l'heure choisis (heure du conteneur).
- Une tâche n'est comptée faite que si l'envoi réussit ; sinon elle est relancée au passage suivant,
  et le PREMIER échec lève une alerte ``notify_failure`` (visible dans l'admin).

Le jeton du bot est un secret : stocké en base (comme le secret TOTP), jamais affiché après saisie,
jamais journalisé, jamais en variable d'environnement.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kura.categories import effective, folder_of
from kura.indexer import UNCLASSIFIED_SQL
from kura.services import Services
from kura.util import iso, utcnow

log = logging.getLogger("kura.notify")

API_URL = "https://api.telegram.org/bot{token}/sendMessage"
BOT_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$")
CHAT_ID_RE = re.compile(r"^-?\d{1,20}$|^@[A-Za-z0-9_]{5,64}$")
MAX_TEXT = 3900  # limite Telegram : 4096 caractères
WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")

# Clés en base (table settings). Le jeton du bot n'est jamais renvoyé à l'interface.
K_ENABLED = "telegram_enabled"
K_TOKEN = "telegram_bot_token"  # noqa: S105 - nom de clé, pas un secret
K_CHAT = "telegram_chat_id"
K_ALERTS = "telegram_alerts"
K_REPORT = "telegram_report"
K_DAY = "report_weekday"
K_HOUR = "report_hour"
K_LAST_REPORT = "report_last_week"
K_FAILING = "notify_failing"


class NotifyError(Exception):
    """Échec d'envoi (message sans secret)."""


@dataclass
class TelegramConfig:
    enabled: bool = False
    chat_id: str = ""
    has_token: bool = False
    token_hint: str = ""
    alerts: bool = True
    report: bool = True
    weekday: int = 0  # lundi
    hour: int = 9

    def public(self) -> dict[str, Any]:
        return self.__dict__.copy()


Sender = Callable[[str, str, str], None]


def http_send(token: str, chat_id: str, text: str) -> None:
    """Envoi réel (urllib, sans dépendance). Lève NotifyError sans jamais inclure le jeton."""
    body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML"}).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310 - URL https fixe
        API_URL.format(token=token), data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        desc = ""
        try:
            desc = str(json.loads(e.read() or b"{}").get("description", ""))[:200]
        except (ValueError, OSError):
            desc = "(détail illisible)"
        raise NotifyError(f"HTTP {e.code} {desc}".strip()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise NotifyError(f"réseau : {type(e).__name__}") from None
    except ValueError:
        raise NotifyError("réponse illisible") from None
    if not data.get("ok"):
        raise NotifyError(str(data.get("description", "refus de Telegram"))[:200])


class Notifier:
    def __init__(self, svc: Services, sender: Sender | None = None) -> None:
        self.svc = svc
        self.sender = sender or http_send

    # -- configuration --------------------------------------------------------------------
    def config(self) -> TelegramConfig:
        g = self.svc.db.get_setting
        token = str(g(K_TOKEN, "") or "")
        return TelegramConfig(
            enabled=bool(g(K_ENABLED, False)),
            chat_id=str(g(K_CHAT, "") or ""),
            has_token=bool(token),
            token_hint=f"…{token[-4:]}" if token else "",
            alerts=bool(g(K_ALERTS, True)),
            report=bool(g(K_REPORT, True)),
            weekday=int(g(K_DAY, 0)),
            hour=int(g(K_HOUR, 9)),
        )

    def save(
        self,
        *,
        enabled: bool,
        chat_id: str,
        token: str | None,
        alerts: bool,
        report: bool,
        weekday: int,
        hour: int,
    ) -> None:
        """Valide puis enregistre (ValueError sinon). ``token`` vide ou None = inchangé."""
        chat_id = chat_id.strip()
        if chat_id and not CHAT_ID_RE.match(chat_id):
            raise ValueError("chat_id invalide (nombre, éventuellement négatif, ou @nom_de_canal)")
        if token:
            token = token.strip()
            if not BOT_TOKEN_RE.match(token):
                raise ValueError("jeton de bot invalide (format 123456789:ABC…)")
        if not 0 <= weekday <= 6 or not 0 <= hour <= 23:
            raise ValueError("jour (lundi à dimanche) ou heure (0 à 23) invalide")
        cfg = self.config()
        if enabled and not (chat_id and (token or cfg.has_token)):
            raise ValueError("pour activer Telegram : jeton du bot et chat_id requis")
        db = self.svc.db
        if enabled and not cfg.enabled:
            # Activation : les alertes déjà présentes ne sont pas renvoyées en rafale.
            db.execute("UPDATE alerts SET notified_at = ? WHERE notified_at IS NULL", (iso(),))
        db.set_setting(K_ENABLED, enabled)
        db.set_setting(K_CHAT, chat_id)
        if token:
            db.set_setting(K_TOKEN, token)
        db.set_setting(K_ALERTS, alerts)
        db.set_setting(K_REPORT, report)
        db.set_setting(K_DAY, weekday)
        db.set_setting(K_HOUR, hour)

    def forget_token(self) -> None:
        self.svc.db.delete_setting(K_TOKEN)
        self.svc.db.set_setting(K_ENABLED, False)

    # -- envoi ----------------------------------------------------------------------------
    def send(self, text: str) -> None:
        token = str(self.svc.db.get_setting(K_TOKEN, "") or "")
        chat = str(self.svc.db.get_setting(K_CHAT, "") or "")
        if not token or not chat:
            raise NotifyError("Telegram non configuré")
        if len(text) > MAX_TEXT:
            text = text[: MAX_TEXT - 1] + "…"
        self.sender(token, chat, text)

    def _ok(self) -> None:
        if self.svc.db.get_setting(K_FAILING, False):
            self.svc.db.set_setting(K_FAILING, False)
            log.info("notify_recovered")

    def _failed(self, what: str, err: Exception) -> None:
        log.warning("notify_failed", extra={"what": what, "reason": str(err)[:200]})
        if not self.svc.db.get_setting(K_FAILING, False):
            self.svc.db.set_setting(K_FAILING, True)
            # Premier échec : signalé une fois (l'alerte elle-même sera envoyée quand Telegram répondra).
            self.svc.alerts.raise_alert("notify_failure", f"envoi Telegram en échec ({what}) : {str(err)[:200]}")

    # -- tâches planifiées ----------------------------------------------------------------
    def push_alerts(self) -> int:
        """Envoie les alertes non encore notifiées. Renvoie le nombre envoyé (0 si désactivé)."""
        cfg = self.config()
        if not cfg.enabled or not cfg.alerts:
            return 0
        rows = self.svc.db.fetchall(
            "SELECT id, ts, kind, detail FROM alerts WHERE notified_at IS NULL ORDER BY id LIMIT 20"
        )
        if not rows:
            return 0
        lines = [f"<b>Kura — {len(rows)} alerte(s)</b>"]
        for r in rows:
            lines.append(f"• <code>{html.escape(r['kind'])}</code> {html.escape(str(r['detail'])[:300])}")
        try:
            self.send("\n".join(lines))
        except NotifyError as e:
            self._failed("alertes", e)
            return 0
        self._ok()
        ids = [int(r["id"]) for r in rows]
        marks = ",".join("?" for _ in ids)
        self.svc.db.execute(f"UPDATE alerts SET notified_at = ? WHERE id IN ({marks})", [iso(), *ids])  # noqa: S608
        return len(ids)

    @staticmethod
    def week_key(local: dt.datetime) -> str:
        y, w, _ = local.isocalendar()
        return f"{y}-W{w:02d}"

    def report_due(self, now_local: dt.datetime) -> bool:
        cfg = self.config()
        if not cfg.enabled or not cfg.report:
            return False
        if self.svc.db.get_setting(K_LAST_REPORT, "") == self.week_key(now_local):
            return False
        return (now_local.weekday(), now_local.hour) >= (cfg.weekday, cfg.hour)

    def weekly_report(self, now_local: dt.datetime | None = None, *, force: bool = False) -> bool:
        """Envoie le rapport s'il est dû (ou ``force``). Renvoie True si envoyé."""
        now_local = now_local or dt.datetime.now().astimezone()
        if not force and not self.report_due(now_local):
            return False
        try:
            self.send(render_report(report_kpis(self.svc)))
        except NotifyError as e:
            self._failed("rapport hebdomadaire", e)
            if force:
                raise
            return False
        self._ok()
        if not force:
            self.svc.db.set_setting(K_LAST_REPORT, self.week_key(now_local))
        return True


# -- Inbox des agents (E56) -------------------------------------------------------------------


def inbox_counts(svc: Services) -> dict[str, int]:
    """Notes en attente dans l'Inbox de chaque source inscriptible (chemin canonique → nombre)."""
    out: dict[str, int] = {}
    for v in svc.vault.all():
        if not v.writable:
            continue
        prefix = v.canon(v.inbox_dir().strip("/")) + "/"
        out[prefix[:-1]] = int(
            svc.db.scalar("SELECT COUNT(*) FROM notes WHERE substr(path, 1, ?) = ?", (len(prefix), prefix)) or 0
        )
    return out


def check_inbox(svc: Services) -> int:
    """Alerte ``inbox_backlog`` si l'Inbox dépasse le seuil réglé dans l'admin. Renvoie le total."""
    total = sum(inbox_counts(svc).values())
    threshold = svc.runtime.inbox_alert_threshold()
    if total > threshold:
        svc.alerts.raise_alert("inbox_backlog", f"Inbox des agents : plus de {threshold} notes à ranger")
    return total


# -- anomalies d'arborescence (E53) -----------------------------------------------------------


def folder_anomalies(svc: Services) -> dict[str, list[dict[str, Any]]]:
    """Incohérences entre dossiers et catégories des notes. Kura signale, ne corrige rien.

    - ``mismatch`` : note dont la catégorie diffère de celle (propre ou héritée) de son dossier ;
    - ``unclassified_folders`` : dossiers sans catégorie (ni propre, ni héritée)."""
    assigned = svc.folders.assigned()
    known = svc.categories.keys()
    mismatch = []
    for r in svc.db.fetchall("SELECT path, title, sensitivity FROM notes WHERE sensitivity IS NOT NULL ORDER BY path"):
        if str(r["sensitivity"]).lower() not in known:
            continue
        folder = folder_of(r["path"])
        cat, origin = effective(folder, assigned)
        if cat is not None and cat.lower() != str(r["sensitivity"]).lower():  # E60 : casse ignorée
            mismatch.append(
                {"path": r["path"], "title": r["title"], "note": r["sensitivity"], "folder": cat, "origin": origin}
            )
    unclassified = [{"path": d} for d in sorted(svc.indexer.dirs) if effective(d, assigned)[0] is None]
    return {"mismatch": mismatch, "unclassified_folders": unclassified}


# -- rapport hebdomadaire ---------------------------------------------------------------------


def report_kpis(svc: Services, now: dt.datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    since = iso(now - dt.timedelta(days=7))
    db = svc.db

    def n(sql: str, params: tuple[Any, ...] = ()) -> int:
        return int(db.scalar(sql, params) or 0)

    calls = n("SELECT COUNT(*) FROM audit_log WHERE kind='mcp' AND ts >= ?", (since,))
    failed = n("SELECT COUNT(*) FROM audit_log WHERE kind='mcp' AND ts >= ? AND status <> 'ok'", (since,))
    anomalies = folder_anomalies(svc)
    soon = iso(now + dt.timedelta(days=14))
    return {
        "calls": calls,
        "failed": failed,
        "denied": n(
            "SELECT COUNT(*) FROM audit_log WHERE kind='mcp' AND ts >= ? AND status IN ('forbidden','not_found')",
            (since,),
        ),
        "rate_limited": n(
            "SELECT COUNT(*) FROM audit_log WHERE kind='mcp' AND ts >= ? AND status='rate_limited'", (since,)
        ),
        "auth_failed": n(
            "SELECT COUNT(*) FROM audit_log WHERE kind='security' AND ts >= ? AND tool_or_action='auth_failed'",
            (since,),
        ),
        "writes": n(
            "SELECT COUNT(*) FROM audit_log WHERE kind='mcp' AND ts >= ? AND status='ok' AND commit_sha IS NOT NULL",
            (since,),
        ),
        "alerts_new": n("SELECT COUNT(*) FROM alerts WHERE ts >= ?", (since,)),
        "alerts_open": n("SELECT COUNT(*) FROM alerts WHERE acknowledged_at IS NULL"),
        "unclassified": n(f"SELECT COUNT(*) FROM notes WHERE {UNCLASSIFIED_SQL}"),  # noqa: S608
        "inbox": sum(inbox_counts(svc).values()),
        "inbox_threshold": svc.runtime.inbox_alert_threshold(),
        "mismatch": len(anomalies["mismatch"]),
        "folders_unclassified": len(anomalies["unclassified_folders"]),
        "conflicts_open": n("SELECT COUNT(*) FROM conflicts WHERE status='open'"),
        "git_pending": n("SELECT COUNT(*) FROM git_pending"),
        "tokens_expiring": n(
            "SELECT COUNT(*) FROM tokens WHERE status='active' AND expires_at IS NOT NULL AND expires_at <= ?",
            (soon,),
        ),
        "suspended": n("SELECT COUNT(*) FROM tokens WHERE status='suspended'"),
    }


def render_report(k: dict[str, Any]) -> str:
    def line(label: str, value: int, warn: bool) -> str:
        mark = "⚠️" if warn else "✅"
        return f"{mark} {html.escape(label)} : <b>{value}</b>"

    rate = round(100 * k["failed"] / k["calls"]) if k["calls"] else 0
    return "\n".join(
        [
            "<b>Kura — rapport hebdomadaire</b> <i>(7 derniers jours)</i>",
            "",
            f"Appels d'agents : <b>{k['calls']}</b> (échecs {rate} %), écritures : <b>{k['writes']}</b>",
            "",
            "<b>Anomalies</b>",
            line("alertes ouvertes", k["alerts_open"], k["alerts_open"] > 0),
            line("refus (forbidden / not_found)", k["denied"], k["denied"] > 0),
            line("débit dépassé", k["rate_limited"], k["rate_limited"] > 0),
            line("échecs d'authentification", k["auth_failed"], k["auth_failed"] > 0),
            line("jetons suspendus", k["suspended"], k["suspended"] > 0),
            line("jetons expirant sous 14 j", k["tokens_expiring"], k["tokens_expiring"] > 0),
            "",
            "<b>Rangement</b>",
            line(f"Inbox des agents (seuil {k['inbox_threshold']})", k["inbox"], k["inbox"] > k["inbox_threshold"]),
            line("notes non classées", k["unclassified"], k["unclassified"] > 0),
            line("notes hors catégorie de leur dossier", k["mismatch"], k["mismatch"] > 0),
            line("dossiers sans catégorie", k["folders_unclassified"], k["folders_unclassified"] > 0),
            line("conflits ouverts", k["conflicts_open"], k["conflicts_open"] > 0),
            line("commits git en attente", k["git_pending"], k["git_pending"] > 0),
        ]
    )
