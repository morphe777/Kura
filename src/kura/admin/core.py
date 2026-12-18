"""Cœur de l'administration : garde d'accès et logique métier, **une seule fois** (E77).

L'API JSON (:mod:`kura.admin.api`) n'est qu'un adaptateur HTTP de ce module. Rien ici ne connaît
le HTML ni le front.

Garde (toute requête) : Host autorisé, aucun en-tête ``Authorization`` (un jeton agent n'ouvre jamais
l'admin), CIDR admin si les contrôles IP sont actifs ; écriture : ``Origin`` autorisée si présente.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from kura import __version__, auth, paths, policy
from kura.admin import help as help_text
from kura.admin import kpi
from kura.admin.security import AdminSecurity, load_or_create_key
from kura.categories import DESCRIPTION_MAX, LEVEL_LABEL, LEVEL_TONE, LEVELS, effective
from kura.httpsec import client_ip, forwarded_for, host_allowed, origin_allowed, peer_ip
from kura.indexer import UNCLASSIFIED_SQL, note_row_facts_sql
from kura.logs import redact_text
from kura.normalize import pending_count
from kura.notify import WEEKDAYS, Notifier, folder_anomalies, inbox_counts
from kura.roles import CAP_LABEL, RIGHT_LABEL, RIGHT_SHORT
from kura.scheduler import rescan_interval
from kura.services import RESCAN_MAX, RESCAN_MIN, WATCH, Services
from kura.sourcestore import SourceError
from kura.tokens import TokenError, TokenSpec
from kura.util import iso, parse_iso, utcnow

log = logging.getLogger("kura.admin")

PAGE = 100
PAGE_SIZES = (25, 50, 100, 250, 500)  # choix « Lignes par page » de l'audit
AUDIT_STATUSES = (
    "ok", "not_found", "forbidden", "invalid_path", "invalid_argument", "rate_limited", "conflict", "internal",
    "failed", "locked",
)  # fmt: skip
AUDIT_KINDS = ("mcp", "api", "admin", "security")
CONFLICT_STATUSES = ("open", "resolved", "dismissed", "all")
TOKEN_ACTIONS = {
    "revoke": ("Révoquer définitivement", "Le jeton ne pourra plus jamais être utilisé."),
    "suspend": ("Suspendre", "Le jeton est refusé jusqu'à réactivation."),
    "reactivate": ("Réactiver", "Le jeton redevient utilisable."),
    "rotate": ("Faire tourner", "Un nouveau secret est généré ; l'ancien est invalide immédiatement."),
    "delete": ("Supprimer", "Le jeton disparaît de la liste et son nom redevient libre. L'audit garde son historique."),
}
# Ton (couleur) des valeurs techniques, affichées telles quelles (en anglais : ce sont celles des
# logs, de l'audit et de l'export CSV, E48).
TONES = {
    "ok": "ok", "active": "ok", "resolved": "ok",
    "suspended": "warn", "open": "warn", "rate_limited": "warn", "invalid_argument": "warn",
    "conflict": "warn", "invalid_path": "warn", "not_found": "warn",
    "revoked": "err", "forbidden": "err", "internal": "err", "failed": "err", "locked": "err",
    "mcp": "info", "security": "err", "api": "accent",
}  # fmt: skip
ALERT_TONES = {
    "icloud_placeholder": "warn",
    "breaker": "warn",
    "inbox_backlog": "warn",
    "notify_failure": "warn",
    "read_watch": "warn",
    "git_revert": "warn",
}
AUDIT_CSV_COLUMNS = (
    "id", "ts", "kind", "token_id", "token_name", "ip", "tool_or_action", "args_json", "status", "notes_json",
    "bytes_out", "duration_ms", "commit_sha", "request_id", "channel",
)  # fmt: skip
SETTINGS_INTS = (
    "rate_per_min", "rate_per_day", "bytes_per_hour", "breaker_notes", "breaker_window_min", "audit_retention_days",
    "inbox_alert_threshold", "rescan_seconds", *WATCH,
)  # fmt: skip
SETTINGS_OPTIONAL_INTS = ("inbox_alert_threshold", "rescan_seconds", *WATCH)  # absents : valeur actuelle conservée
LATE_FACTOR, LATE_SLACK_S = 3, 30  # index « en retard » : plus de 3 intervalles (+ 30 s) sans scan (E78)


GIT_REVERT_RE = re.compile(r"^retour en arrière possible : (?P<path>.+?) — .*\(commit (?P<sha>[0-9a-f]{7,64})\)")


def alert_view(a: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    """Alerte du tableau de bord (E101) : sujet (jeton ou titre de la note) et lien contextuel.
    ``read_watch`` → audit filtré sur le jeton ; ``git_revert`` → diff du commit de l'agent."""
    a["subject"] = names.get(str(a.get("token_id") or ""))
    a["link"] = None
    if a["kind"] == "read_watch" and a.get("token_id"):
        a["link"] = {"to": "audit", "token": a["token_id"]}
    elif a["kind"] == "git_revert":
        m = GIT_REVERT_RE.match(str(a.get("detail") or ""))
        if m:
            a["subject"] = kpi.note_title_folder(m["path"])[0]
            a["link"] = {"to": "commit", "sha": m["sha"], "path": m["path"]}
    return a


def human_duration(seconds: int) -> str:
    """« 5 h 49 min », « 2 j 3 h », « 12 min »."""
    days, rest = divmod(max(0, seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} j {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min"


def build_commit() -> str | None:
    """Commit court inscrit au build du front (``admin/web/build.json``, E78) ; ``None`` sans build."""
    try:
        raw = (resources.files("kura.admin") / "web" / "build.json").read_text(encoding="utf-8")
        commit = json.loads(raw).get("commit")
    except (OSError, ValueError, AttributeError):
        return None
    return commit if isinstance(commit, str) and commit else None


class AdminError(Exception):
    """Refus métier de l'administration : ``status`` HTTP, ``code`` stable, message français."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Refusal:
    status: int
    code: str
    message: str


def local_tz_name() -> str | None:
    """Fuseau IANA du conteneur (``TZ``, sinon ``/etc/localtime``) : le front affiche les dates à
    l'heure du conteneur, comme l'ancien rendu serveur (E47)."""
    tz = os.environ.get("TZ", "").lstrip(":")
    if tz and "/" in tz:
        return tz
    try:
        target = str(Path("/etc/localtime").resolve())
    except OSError:
        return None
    marker = "/zoneinfo/"
    return target.split(marker, 1)[1] if marker in target else None


def csv_safe(v: Any) -> Any:
    """Neutralise l'injection de formules dans un tableur."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def lines(value: Any) -> list[str]:
    """Texte multiligne ou liste → liste de lignes non vides, sans espaces autour."""
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [x.strip() for x in str(value or "").replace("\r", "").split("\n") if x.strip()]


def opt_int(value: Any) -> int | None:
    s = str(value if value is not None else "").strip()
    if not s:
        return None
    if not s.isdigit():
        raise TokenError("les quotas doivent être des entiers positifs")
    return int(s)


def spec_from_payload(d: dict[str, Any]) -> TokenSpec:
    """Champs du formulaire jeton → :class:`TokenSpec` (lève :class:`TokenError`)."""
    projects = d.get("projects_allow")
    if isinstance(projects, list):
        projects_list = [str(p).strip() for p in projects if str(p).strip()] or None
    else:
        raw = str(projects or "").strip()
        projects_list = [p.strip() for p in raw.split(",") if p.strip()] if raw else None
    expires = str(d.get("expires_at") or "").strip()
    exp_iso = None
    if expires:
        try:
            exp = dt.datetime.fromisoformat(expires)
        except ValueError as e:
            raise TokenError("date d'expiration invalide") from e
        if exp.tzinfo is None:
            exp = exp.astimezone()  # heure locale du conteneur
        exp_iso = iso(exp)
    roles: list[int] = []
    for v in d.get("roles") or []:
        if isinstance(v, bool) or not str(v).isdigit():
            raise TokenError("rôle inconnu")
        roles.append(int(str(v)))
    path_allow = lines(d.get("path_allow")) + [f"{f}/**" for f in lines(d.get("allow_folders"))]
    path_deny = lines(d.get("path_deny")) + [f"{f}/**" for f in lines(d.get("deny_folders"))]
    sources = d.get("sources")
    return TokenSpec(
        name=str(d.get("name") or "").strip(),
        agent=str(d.get("agent") or "").strip(),
        llm=str(d.get("llm") or "").strip(),
        description=str(d.get("description") or "").strip(),
        roles=roles,
        path_allow=list(dict.fromkeys(path_allow)),
        path_deny=list(dict.fromkeys(path_deny)),
        projects_allow=projects_list,
        allowed_cidrs=lines(d.get("allowed_cidrs")),
        expires_at=exp_iso,
        rate_per_min=opt_int(d.get("rate_per_min")),
        rate_per_day=opt_int(d.get("rate_per_day")),
        bytes_per_hour=opt_int(d.get("bytes_per_hour")),
        breaker_notes=opt_int(d.get("breaker_notes")),
        breaker_window_min=opt_int(d.get("breaker_window_min")),
        # Sans liste de sources : vault principal seul.
        sources=[str(x) for x in sources if x] if isinstance(sources, list) else [paths.PRIMARY_SOURCE],
    )


def spec_to_dict(spec: TokenSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "agent": spec.agent,
        "llm": spec.llm,
        "description": spec.description,
        "roles": list(spec.roles),
        "path_allow": list(spec.path_allow),
        "path_deny": list(spec.path_deny),
        "projects_allow": list(spec.projects_allow) if spec.projects_allow else [],
        "allowed_cidrs": list(spec.allowed_cidrs),
        "expires_at": spec.expires_at,
        "rate_per_min": spec.rate_per_min,
        "rate_per_day": spec.rate_per_day,
        "bytes_per_hour": spec.bytes_per_hour,
        "breaker_notes": spec.breaker_notes,
        "breaker_window_min": spec.breaker_window_min,
        "sources": list(spec.sources),
    }


def telegram_args(t: dict[str, Any]) -> dict[str, Any]:
    """Réglages Telegram → arguments de ``Notifier.save`` (ValueError si invalides)."""
    day, hour = str(t.get("report_weekday", 0)), str(t.get("report_hour", 9))
    if not (day.isdigit() and hour.isdigit()):
        raise ValueError("Telegram : jour ou heure invalide")
    return {
        "enabled": bool(t.get("enabled")),
        "chat_id": str(t.get("chat_id") or ""),
        "token": str(t.get("bot_token") or "") or None,
        "alerts": bool(t.get("alerts")),
        "report": bool(t.get("report")),
        "weekday": int(day),
        "hour": int(hour),
    }


def explain_path(svc: Services, scope: policy.Scope, raw: str) -> dict[str, Any]:
    """« Tester un chemin » : décision de la politique serveur sur le fichier ACTUEL, expliquée."""
    try:
        rel, disk = svc.vault.resolve(raw)
    except paths.InvalidPath as e:
        return {"path": raw, "visible": False, "writable": False, "reason": f"chemin refusé : {e.reason}"}
    except paths.PathNotFound as e:
        return {"path": raw, "visible": False, "writable": False, "reason": f"introuvable sur disque ({e.reason})"}
    try:
        nf = svc.vault.read_disk(rel, disk)
    except Exception:
        return {"path": rel, "visible": False, "writable": False, "reason": "illisible"}
    vis = policy.visibility(scope, nf.facts())
    wr = policy.write_access(scope, nf.facts())
    return {"path": rel, "visible": vis.allowed, "writable": wr.allowed, "reason": vis.reason,
            "write_reason": wr.reason}  # fmt: skip


def audit_where(q: dict[str, str]) -> tuple[str, list[Any]]:
    """Filtres de l'audit → clause SQL paramétrée (aucune valeur dans le SQL)."""
    cond, params = ["1=1"], []
    if q.get("since"):
        cond.append("ts >= ?")
        params.append(q["since"])
    if q.get("until"):
        until = q["until"]
        cond.append("ts <= ?")
        params.append(until + "T23:59:59.999Z" if len(until) == 10 else until)
    if q.get("kind") in ("mcp", "api"):  # appel d'agent, par canal (E55)
        cond.append("kind = 'mcp' AND channel = ?")
        params.append(q["kind"])
    for key, col in (("token", "token_id"), ("kind", "kind"), ("tool", "tool_or_action"), ("status", "status")):
        if key == "kind" and q.get(key) in ("mcp", "api"):
            continue
        if q.get(key):
            cond.append(f"{col} = ?")
            params.append(q[key])
    if q.get("path"):
        cond.append("instr(notes_json, ?) > 0")
        params.append(json.dumps(q["path"], ensure_ascii=False)[1:-1])
    return " AND ".join(cond), params


class AdminCore:
    """Garde d'accès et données de l'administration (sans HTML)."""

    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self.sec = AdminSecurity(
            svc.db, svc.settings.admin, load_or_create_key(svc.settings.storage.data_dir / "session.key")
        )
        self.notifier = Notifier(svc)
        server = svc.settings.server
        self.hosts = server.allowed_hosts(admin=True)
        self.origins = server.allowed_origins(admin=True)
        self.build_commit = build_commit()

    # -- garde --------------------------------------------------------------------------------
    def ip(self, scope: Any) -> str | None:
        """IP client retenue (E76) : X-Forwarded-For seulement derrière un proxy de confiance."""
        return client_ip(scope, self.svc.runtime.trusted_proxies())

    def guard(self, scope: Any, headers: Any, method: str) -> Refusal | None:
        """Refus avant toute session : Host (421), Bearer (403), CIDR admin (403), Origin d'une écriture (403)."""
        ip = self.ip(scope)
        if not host_allowed(headers.get("host"), self.hosts):
            got = redact_text(str(headers.get("host")))[:200]
            log.warning("admin_host_rejected", extra={"host": got})
            return Refusal(
                421,
                "HOST_REJECTED",
                f"Hôte non autorisé : {got}\nAcceptés (admin_hostnames + ports) : {', '.join(self.hosts)}",
            )
        if headers.get("authorization"):
            self.svc.audit.security("admin_bearer_rejected", "forbidden", ip=ip)
            return Refusal(403, "BEARER_REJECTED", "Les jetons d'agent n'ouvrent pas l'administration.")
        rt = self.svc.runtime
        if rt.trust_source_ip and not auth.ip_in_cidrs(ip, rt.admin_cidrs()):
            self.svc.audit.security("admin_ip_rejected", "forbidden", ip=ip)
            return Refusal(403, "IP_REJECTED", "Adresse source non autorisée.")
        if method not in ("GET", "HEAD") and not origin_allowed(headers.get("origin"), self.origins):
            got = redact_text(str(headers.get("origin")))[:200]
            log.warning("admin_origin_rejected", extra={"origin": got})
            return Refusal(
                403,
                "ORIGIN_REJECTED",
                f"Origine non autorisée : {got}\nAcceptées (admin_hostnames + admin_public_port) : "
                f"{', '.join(self.origins)}",
            )
        return None

    def audit(self, ip: str | None, action: str, status: str = "ok", **args: Any) -> None:
        self.svc.audit.admin(action, status, ip=ip, **args)

    # -- référentiel (une seule source : Python) ----------------------------------------------
    def meta(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "commit": self.build_commit,
            "tz": local_tz_name(),
            "help": {k: str(help_text.render(k)) for k in help_text.HELP},
            "levels": [{"level": n, "label": label, "tone": tone} for n, label, tone in LEVELS],
            "level_label": {str(k): v for k, v in LEVEL_LABEL.items()},
            "level_tone": {str(k): v for k, v in LEVEL_TONE.items()},
            "rights": list(policy.RIGHTS),
            "right_label": dict(RIGHT_LABEL),
            "right_short": dict(RIGHT_SHORT),
            "cap_label": dict(CAP_LABEL),
            "unclassified": policy.UNCLASSIFIED,
            "description_max": DESCRIPTION_MAX,
            "weekdays": list(WEEKDAYS),
            "tones": TONES,
            "alert_tones": ALERT_TONES,
            "page_sizes": list(PAGE_SIZES),
            "audit_statuses": list(AUDIT_STATUSES),
            "audit_kinds": list(AUDIT_KINDS),
            "token_actions": {k: {"label": v[0], "detail": v[1]} for k, v in TOKEN_ACTIONS.items()},
            "periods": [{"key": p.key, "label": p.label} for p in kpi.PERIODS.values()],
        }

    # -- pied de page (E78) : version, commit, état du scan de l'index ----------------------------
    def status(self) -> dict[str, Any]:
        svc = self.svc
        interval = rescan_interval(svc.settings, svc.runtime)
        stats = svc.indexer.last_stats
        last = parse_iso(svc.indexer.last_scan)
        now = utcnow()
        limit = LATE_FACTOR * interval + LATE_SLACK_S
        since = now.timestamp() - (svc.started_at if last is None else last.timestamp())
        late = since > limit
        missing = (stats.errors + len(stats.placeholders)) if stats is not None else 0
        state = "ko" if late or missing else ("pending" if last is None else "ok")
        return {
            "version": __version__,
            "commit": self.build_commit,
            # Pastilles de la navigation (E101) : notes non classées, conflits ouverts.
            "nav": {
                "unclassified": int(svc.db.scalar(f"SELECT COUNT(*) FROM notes WHERE {UNCLASSIFIED_SQL}") or 0),  # noqa: S608
                "conflicts": int(svc.db.scalar("SELECT COUNT(*) FROM conflicts WHERE status = 'open'") or 0),
            },
            "index": {
                "state": state,
                "notes": svc.indexer.counts()["notes"],
                "last_scan": svc.indexer.last_scan,
                "interval_s": int(interval),
                "missing": missing,
                "late": late,
            },
        }

    # -- tableau de bord -----------------------------------------------------------------------
    def dashboard(self, period: str | None = None) -> dict[str, Any]:
        svc = self.svc
        db = svc.db
        tokens = svc.tokens.list()
        active = [t for t in tokens if t["status"] == "active"]
        visible_any: set[str] = set()
        for t in active:
            visible_any |= set(self.visible_paths(t))
        git = svc.git
        data = kpi.compute(db, kpi.period_of(period), utcnow())
        p = data["period"]
        data["period"] = {"key": p.key, "label": p.label}
        data["periods"] = [{"key": x.key, "label": x.label} for x in data["periods"]]
        # Tuile Agents actifs : un segment par jeton actif, plein s'il a appelé sur la période (E101).
        called = {c["name"] for c in data["callers"]}
        data["kpis"]["agents"]["tokens"] = [{"name": t["name"], "called": t["name"] in called} for t in active]
        data["kpis"]["agents"]["of"] = len(active)
        names = {t["id"]: t["name"] for t in tokens}
        tg = self.notifier.config()
        st = self.status()
        return {
            **data,
            "active_tokens": len(active),
            "sources": self.sources(),
            "alerts": [alert_view(dict(a), names) for a in svc.alerts.open_alerts()],
            "telegram_alerts": tg.enabled and tg.has_token and bool(tg.chat_id) and tg.alerts,
            "counts": svc.indexer.counts(),
            "visible_any": len(visible_any),
            "last_scan": svc.indexer.last_scan,
            "last_stats": svc.indexer.last_stats,
            "index_missing": st["index"]["missing"],
            "git_last": git.last_commit(),
            "git_error": git.last_error,
            "git_pending": db.scalar("SELECT COUNT(*) FROM git_pending"),
            "inbox": sum(inbox_counts(svc).values()),
            "inbox_threshold": svc.runtime.inbox_alert_threshold(),
            "uptime": human_duration(int(utcnow().timestamp() - svc.started_at)),
            "trust_source_ip": svc.runtime.trust_source_ip,
            "read_watch": any(v > 0 for v in svc.runtime.watch_thresholds().values()),
            "version": __version__,
        }

    def ack_all(self, ip: str | None) -> int:
        """Acquitte toutes les alertes ouvertes : une ligne d'audit par alerte (E101)."""
        n = 0
        for a in self.svc.alerts.open_alerts():
            aid = int(str(a["id"]))
            self.svc.alerts.acknowledge(aid)
            self.audit(ip, "alert_ack", alert_id=aid)
            n += 1
        return n

    # -- jetons ------------------------------------------------------------------------------
    def scope_of(self, token_row: dict[str, Any]) -> policy.Scope:
        out = auth.evaluate(
            token_row | {"status": "active", "expires_at": None},
            token_row["token_hash"],
            now=utcnow(),
            ip=None,
            trust_source_ip=False,
            default_limits=self.svc.runtime.default_limits(),
            excludes=self.svc.runtime.excludes(),
            **self.svc.access(token_row["id"]),
        )
        assert out.principal is not None
        return out.principal.scope

    def visible_paths(self, token_row: dict[str, Any], *, writable: bool = False) -> list[str]:
        """Exactement l'ensemble que le serveur exposerait (même fonction SQL de politique)."""
        scope = self.scope_of(token_row)
        fn = "kura_writable" if writable else "kura_visible"
        rows = self.svc.db.fetchall(
            f"SELECT n.path FROM notes n WHERE {fn}(?, {note_row_facts_sql()}) = 1 ORDER BY n.path",  # noqa: S608
            (scope.to_json(),),
        )
        return [r[0] for r in rows]

    @staticmethod
    def public_token(row: dict[str, Any]) -> dict[str, Any]:
        """Ligne de jeton sans son hash."""
        d = {k: v for k, v in dict(row).items() if k != "token_hash"}
        if isinstance(d.get("sources"), str):
            d["sources"] = json.loads(d["sources"] or "null") or [paths.PRIMARY_SOURCE]
        return d

    def tokens(self) -> dict[str, Any]:
        svc = self.svc
        token_roles: dict[str, list[str]] = {}
        for r in svc.roles.list():
            for (tid,) in svc.db.fetchall("SELECT token_id FROM token_roles WHERE role_id=?", (r.id,)):
                token_roles.setdefault(tid, []).append(r.name)
        rows = []
        for t in svc.tokens.list():
            d = self.public_token(t)
            d["roles"] = token_roles.get(t["id"], [])
            rows.append(d)
        return {"tokens": rows, "trust_source_ip": svc.runtime.trust_source_ip}

    def token_form(self, tid: str | None = None) -> dict[str, Any]:
        """Données du formulaire jeton (création ou modification)."""
        svc = self.svc
        token = None
        spec = TokenSpec(name="", agent="")
        if tid is not None:
            row = svc.tokens.get(tid)
            if row is None or row["status"] == "revoked":
                raise AdminError(404, "NOT_FOUND", "Jeton introuvable ou révoqué.")
            token = self.public_token(row)
            spec = svc.tokens.spec_from_row(row)
        return {
            "token": token,
            "spec": spec_to_dict(spec),
            "folders": self.folders(),
            "sources": self.sources(),
            "defaults": svc.runtime.default_limits(),
            "trust_source_ip": svc.runtime.trust_source_ip,
        }

    def token_secret(self, tid: str, plain: str) -> dict[str, Any]:
        row = self.svc.tokens.get(tid)
        assert row is not None
        return {"token": self.public_token(row), "plain": plain, "url": self.svc.settings.server.public_url("/mcp")}

    def token_action(self, tid: str, action: str, ip: str | None) -> dict[str, Any]:
        svc = self.svc
        row = svc.tokens.get(tid)
        if row is None or action not in TOKEN_ACTIONS:
            raise AdminError(404, "NOT_FOUND", "Action ou jeton inconnu.")
        try:
            if action == "revoke":
                svc.tokens.revoke(tid)
            elif action == "suspend":
                svc.tokens.suspend(tid, "admin")
            elif action == "reactivate":
                if svc.tokens.reactivate(tid):
                    svc.limiter.reset(tid)
                    svc.breaker.reset(tid)
            elif action == "delete":
                svc.tokens.delete(tid)
                svc.limiter.reset(tid)
                svc.breaker.reset(tid)
            elif action == "rotate":
                plain = svc.tokens.rotate(tid)
                self.audit(ip, "token_rotate", token_id=tid, name=row["name"])
                return self.token_secret(tid, plain)
        except TokenError as e:
            raise AdminError(400, "TOKEN_INVALID", str(e)) from e
        self.audit(ip, f"token_{action}", token_id=tid, name=row["name"])
        return {"ok": True, "action": action}

    def preview(self, tid: str, q: dict[str, str]) -> dict[str, Any]:
        svc = self.svc
        row = svc.tokens.get(tid)
        if row is None:
            raise AdminError(404, "NOT_FOUND", "Jeton introuvable.")
        visible = self.visible_paths(row)
        writable = set(self.visible_paths(row, writable=True))
        folder = (q.get("folder") or "").strip().rstrip("/")
        sens = q.get("sensitivity") or ""
        meta = {r[0]: r[1] for r in svc.db.fetchall("SELECT path, sensitivity FROM notes")}
        items = [
            p
            for p in visible
            if (not folder or p.startswith(folder + "/")) and (not sens or (meta.get(p) or "").lower() == sens.lower())
        ]
        raw_page = q.get("page") or "1"
        page = max(1, int(raw_page)) if raw_page.isdigit() else 1
        test_path = (q.get("test_path") or "").strip()
        explain = explain_path(svc, self.scope_of(row), test_path) if test_path else None
        return {
            "token": self.public_token(row),
            "total": len(visible),
            "writable_count": len(writable),
            "items": [
                {"path": p, "category": meta.get(p), "writable": p in writable}
                for p in items[(page - 1) * PAGE : page * PAGE]
            ],
            "filtered": len(items),
            "page": page,
            "pages": max(1, math.ceil(len(items) / PAGE)),
            "folder": folder,
            "sensitivity": sens,
            "folders": self.folders(),
            "test_path": test_path,
            "explain": explain,
        }

    # -- audit -------------------------------------------------------------------------------
    def audit_list(self, q: dict[str, str]) -> dict[str, Any]:
        db = self.svc.db
        where, params = audit_where(q)
        total = db.scalar(f"SELECT COUNT(*) FROM audit_log WHERE {where}", params)  # noqa: S608
        raw_page, raw_n = q.get("page") or "", q.get("n") or ""
        page = int(raw_page) if raw_page.isdigit() and int(raw_page) > 0 else 1
        size = int(raw_n) if raw_n.isdigit() and int(raw_n) in PAGE_SIZES else PAGE
        rows = db.fetchall(
            f"SELECT * FROM audit_log WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
            [*params, size, (page - 1) * size],
        )
        out = []
        for r in rows:
            d = dict(r)
            d["notes"] = json.loads(d.pop("notes_json") or "[]")
            d.pop("args_json", None)
            d["bytes_h"] = kpi.human_bytes(d.get("bytes_out") or 0)
            out.append(d)
        filters = {k: q.get(k) or "" for k in ("since", "until", "token", "kind", "tool", "status", "path")}
        return {
            "rows": out,
            "total": total,
            "page": page,
            "pages": max(1, math.ceil(total / size)),
            "size": size,
            "filters": filters,
            "tokens": [{"id": t["id"], "name": t["name"]} for t in self.svc.tokens.list()],
            "trust_source_ip": self.svc.runtime.trust_source_ip,
        }

    def audit_csv(self, q: dict[str, str]) -> tuple[str, int]:
        where, params = audit_where(q)
        rows = self.svc.db.fetchall(
            f"SELECT * FROM audit_log WHERE {where} ORDER BY id LIMIT 100000",  # noqa: S608
            params,
        )
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(AUDIT_CSV_COLUMNS)
        for r in rows:
            w.writerow([csv_safe(r[k]) for k in AUDIT_CSV_COLUMNS])
        return buf.getvalue(), len(rows)

    def audit_entry(self, entry_id: int) -> dict[str, Any]:
        row = self.svc.db.fetchone("SELECT * FROM audit_log WHERE id=?", (entry_id,))
        if row is None:
            raise AdminError(404, "NOT_FOUND", "Entrée introuvable.")
        d = dict(row)
        d["args"] = json.loads(d.pop("args_json") or "{}")
        d["notes"] = json.loads(d.pop("notes_json") or "[]")
        d["bytes_h"] = kpi.human_bytes(d.get("bytes_out") or 0)
        d["trust_source_ip"] = self.svc.runtime.trust_source_ip
        return d

    def git_show(self, sha: str, path: str | None) -> str:
        """``git show`` dans le dépôt de la source du chemin, sinon dans le premier qui connaît le SHA."""
        if path:
            source, local = paths.split_source(path)
            return self.svc.gits[source].show(sha, local)
        last: Exception = KeyError(sha)
        for g in self.svc.gits.values():
            try:
                return g.show(sha)
            except Exception as e:
                last = e
        raise last

    def commit(self, sha: str, path: str | None) -> dict[str, Any]:
        try:
            if path:
                paths.validate_rel(path)
            text = self.git_show(sha, path)
        except Exception as e:
            raise AdminError(404, "NOT_FOUND", "Commit introuvable.") from e
        return {"sha": sha, "path": path, "text": text}

    # -- notes non classées, conflits -----------------------------------------------------------
    def unclassified(self) -> dict[str, Any]:
        rows = self.svc.db.fetchall(
            f"SELECT path, title, sensitivity, parse_error FROM notes WHERE {UNCLASSIFIED_SQL} ORDER BY path"  # noqa: S608
        )
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else "(racine)"
            groups.setdefault(folder, []).append(dict(r))
        return {"groups": [{"folder": f, "notes": n} for f, n in groups.items()], "total": len(rows)}

    def conflicts(self, status: str | None) -> dict[str, Any]:
        st = status if status in CONFLICT_STATUSES else "open"
        rows = self.svc.db.fetchall(
            "SELECT * FROM conflicts WHERE (? = 'all' OR status = ?) ORDER BY id DESC LIMIT 500", (st, st)
        )
        return {"rows": [dict(r) for r in rows], "status": st}

    def conflict_update(self, cid: int, status: str, note: str, ip: str | None) -> None:
        if status not in ("resolved", "dismissed", "open"):
            raise AdminError(400, "INVALID_STATUS", "Statut invalide.")
        if self.svc.db.fetchone("SELECT id FROM conflicts WHERE id=?", (cid,)) is None:
            raise AdminError(404, "NOT_FOUND", "Conflit introuvable.")
        self.svc.db.execute(
            "UPDATE conflicts SET status=?, admin_note=?, resolved_at=? WHERE id=?",
            (status, note[:2000], iso() if status != "open" else None, cid),
        )
        self.audit(ip, "conflict_update", conflict_id=cid, status=status)

    # -- sources -------------------------------------------------------------------------------
    def sources(self) -> list[dict[str, Any]]:
        return [
            {"name": v.name, "writable": v.writable, "description": v.description, "root": str(v.root)}
            for v in self.svc.vault.all()
        ]

    def source_rows(self) -> list[dict[str, Any]]:
        """Sources de Réglages › Sources (E75) : servies maintenant, et changements en attente
        de redémarrage (ajoutée / retirée depuis l'admin)."""
        svc = self.svc
        config_names = {s.name for s in svc.settings.sources}
        stored = {s["name"]: s for s in svc.source_store.list()}
        rows: list[dict[str, Any]] = []
        for v in svc.vault.all():
            origin = "vault" if v.name == paths.PRIMARY_SOURCE else "config" if v.name in config_names else "admin"
            state = "removed" if origin == "admin" and v.name not in stored else "active"
            rows.append({"name": v.name, "root": str(v.root), "writable": v.writable, "description": v.description,
                         "origin": origin, "state": state, "category": v.default_sensitivity})  # fmt: skip
        served = {r["name"] for r in rows}
        for s in stored.values():
            if s["name"] not in served:
                root = svc.source_store.root / s["folder"]
                rows.append({"name": s["name"], "root": str(root), "writable": False, "description": s["description"],
                             "origin": "admin", "state": "pending" if root.is_dir() else "missing",
                             "category": s.get("default_category") or None})  # fmt: skip
        return rows

    def source_remove(self, name: str, ip: str | None) -> None:
        if not self.svc.source_store.remove(name):
            raise AdminError(404, "NOT_FOUND", "Source inconnue (ou déclarée dans config.toml).")
        self.audit(ip, "source_remove", name=name)

    def folders(self) -> list[str]:
        out: set[str] = set()
        for (p,) in self.svc.db.fetchall("SELECT path FROM notes"):
            parts = p.split("/")[:-1]
            if parts:
                out.add(parts[0])
            if len(parts) >= 2:
                out.add("/".join(parts[:2]))
        return sorted(out)

    # -- réglages (E74, E75, E76) --------------------------------------------------------------
    def settings_data(self, scope: Any) -> dict[str, Any]:
        svc = self.svc
        rt = svc.runtime
        ip = self.ip(scope)
        server = svc.settings.server
        return {
            "inbox_dir": rt.inbox_dir(),
            "inbox_alert_threshold": rt.inbox_alert_threshold(),
            "extra_excludes": list(rt.get("extra_excludes", [])),
            "archive_dirs": list(rt.archive_dirs()),
            "obsidian_name": rt.obsidian_name(),
            "guide_path": rt.guide_path(),
            "guide_file": svc.settings.vault.guide_file,
            "projects_root": rt.projects_root(),
            "templates_dir": rt.templates_dir(),
            "builtin_excludes": list(svc.settings.effective_excludes()),
            "core_protected": [f"{policy.KURA_PREFIX}*", *sorted(policy.PROTECTED_FIELDS)],
            "protected_fields": list(rt.protected_fields()),
            "auto_frontmatter": rt.auto_frontmatter(),
            "frontmatter_pending": pending_count(svc),
            "telegram": self.notifier.config().__dict__,
            "sources": self.source_rows(),
            "sources_dir": str(svc.source_store.root),
            "source_folders": svc.source_store.free_folders(),
            "ip_controls": rt.trust_source_ip,
            "trusted_proxies": rt.trusted_proxies(),
            "agent_allowed_cidrs": list(rt.agent_cidrs()),
            "admin_allowed_cidrs": list(rt.admin_cidrs()),
            "public_hostnames": list(server.public_hostnames),
            "port": server.port,
            "conn": {
                "peer": peer_ip(scope),
                "xff": forwarded_for(scope),
                "ip": ip,
                "admin_ok": auth.ip_in_cidrs(ip, rt.admin_cidrs()),
            },
            "limits": rt.default_limits(),
            "audit_retention_days": rt.audit_retention_days(),
            "rescan_seconds": rt.rescan_seconds(),
            "rescan_watch": svc.settings.vault.watch,
            "rescan_bounds": [RESCAN_MIN, RESCAN_MAX],
            **rt.watch_thresholds(),
        }

    def save_settings(self, d: dict[str, Any], scope: Any, ip: str | None) -> dict[str, Any]:
        """Un seul bouton Enregistrer : tout passe, ou rien (une transaction). Lève :class:`AdminError`."""
        svc = self.svc
        try:
            values: dict[str, Any] = {
                "extra_excludes": lines(d.get("extra_excludes")),
                "inbox_dir": str(d.get("inbox_dir") or "").strip(),
                "agent_allowed_cidrs": lines(d.get("agent_allowed_cidrs")),
                "admin_allowed_cidrs": lines(d.get("admin_allowed_cidrs")),
            }
            for k in SETTINGS_INTS:
                if k in SETTINGS_OPTIONAL_INTS and k not in d:
                    continue  # champ absent : valeur actuelle conservée
                v = str(d.get(k) if d.get(k) is not None else "").strip()
                if not v.isdigit():
                    raise ValueError(
                        f"{k} doit être un entier ≥ 0 (0 = coupé)" if k in WATCH else f"{k} doit être un entier > 0"
                    )
                values[k] = int(v)
            if "protected_fields" in d:
                values["protected_fields"] = lines(d.get("protected_fields"))
            if "archive_dirs" in d:
                values["archive_dirs"] = lines(d.get("archive_dirs"))
            for k in ("obsidian_name", "guide_path", "projects_root", "templates_dir"):  # E91
                if d.get(k) is not None:
                    values[k] = str(d[k])
            if "auto_frontmatter" in d:
                values["auto_frontmatter"] = bool(d["auto_frontmatter"])
            if "trusted_proxies" in d:
                values["trusted_proxies"] = lines(d.get("trusted_proxies"))
            if "ip_controls" in d:
                values["ip_controls"] = bool(d["ip_controls"])
            # Garde anti-blocage (E76) : l'admin qui enregistre doit rester admis avec les NOUVEAUX réglages.
            on = values.get("ip_controls", svc.runtime.trust_source_ip)
            new_ip = client_ip(scope, values.get("trusted_proxies", svc.runtime.trusted_proxies()))
            if on and not auth.ip_in_cidrs(new_ip, values["admin_allowed_cidrs"]):
                raise ValueError(
                    f"ces réglages vous couperaient de l'administration : votre IP retenue serait {new_ip}, "
                    "hors des CIDR admin"
                )
            tg = telegram_args(d["telegram"]) if isinstance(d.get("telegram"), dict) else None
            new_src = None
            ns = d.get("new_source") if isinstance(d.get("new_source"), dict) else {}
            if any(str(ns.get(k) or "").strip() for k in ("folder", "name")):
                try:
                    new_src = svc.source_store.validate_new(
                        name=str(ns.get("name") or ""),
                        folder=str(ns.get("folder") or ""),
                        description=str(ns.get("description") or ""),
                        default_category=str(ns.get("category") or ""),
                        categories=svc.categories.names(),
                    )
                except SourceError as e:
                    raise ValueError(f"Source : {e}") from e
            with svc.db.tx():
                svc.runtime.validate_and_save(values)
                if tg is not None:
                    try:
                        self.notifier.save(**tg)
                    except ValueError as e:
                        raise ValueError(f"Telegram : {e}") from e
                if new_src is not None:
                    svc.source_store.add(new_src)
        except ValueError as e:
            svc.runtime.reload()  # surcharges annulées par le ROLLBACK
            raise AdminError(400, "SETTINGS_INVALID", str(e)) from e
        self.audit(ip, "settings_update", keys=sorted(values))
        if tg is not None:
            self.audit(ip, "telegram_update", enabled=tg["enabled"])
        if new_src is not None:
            self.audit(ip, "source_add", name=new_src["name"], folder=new_src["folder"])
        return {"ok": True, "restart_needed": new_src is not None}

    # -- arborescence (E53) ---------------------------------------------------------------------
    def folders_data(self) -> dict[str, Any]:
        svc = self.svc
        assigned = svc.folders.assigned()
        counts: dict[str, int] = {}
        for (path,) in svc.db.fetchall("SELECT path FROM notes"):
            folder = path.rsplit("/", 1)[0] if "/" in path else ""
            counts[folder] = counts.get(folder, 0) + 1
        rows = []
        for d in sorted(svc.indexer.dirs | set(assigned)):
            cat, origin = effective(d, assigned)
            local = d.split(":", 1)[1] if ":" in d.split("/", 1)[0] else d
            rows.append(
                {
                    "path": d,
                    "name": local.rsplit("/", 1)[-1],
                    "depth": local.count("/"),
                    "source": d.split(":", 1)[0] if ":" in d.split("/", 1)[0] else None,
                    "own": assigned.get(d),
                    "effective": cat,
                    "inherited_from": origin if origin != d else None,
                    "notes": counts.get(d, 0),
                    "missing": d not in svc.indexer.dirs,
                }
            )
        return {
            "rows": rows,
            "anomalies": folder_anomalies(svc),
            "inbox": inbox_counts(svc),
            "inbox_threshold": svc.runtime.inbox_alert_threshold(),
        }
