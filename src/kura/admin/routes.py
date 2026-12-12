"""Routes /admin : rendu serveur Jinja2 (autoescape) + HTMX local (docs/specs/05).

Toute route passe par :func:`AdminApp.ctx` : Host autorisé, aucun en-tête ``Authorization``
(un jeton agent n'ouvre jamais l'admin), CIDR admin si ``trust_source_ip``, session valide ;
tout POST exige en plus le jeton CSRF de la session et une ``Origin`` autorisée si présente.
"""

from __future__ import annotations

import csv
import datetime as dt
import hmac
import io
import json
import logging
import math
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import anyio
import segno
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, PackageLoader
from markupsafe import Markup
from starlette.templating import Jinja2Templates

from kura import __version__, auth, paths, policy
from kura.admin import help as help_text
from kura.admin import kpi
from kura.admin.security import (
    LOGIN_NONCE_COOKIE,
    SESSION_COOKIE,
    AdminSecurity,
    PasswordPolicyError,
    Session,
    load_or_create_key,
)
from kura.categories import DESCRIPTION_MAX, LEVEL_LABEL, LEVEL_TONE, LEVELS, CategoryError, effective
from kura.httpsec import client_ip, forwarded_for, host_allowed, origin_allowed, peer_ip
from kura.indexer import UNCLASSIFIED_SQL, note_row_facts_sql
from kura.logs import redact_text
from kura.normalize import pending_count
from kura.notify import WEEKDAYS, Notifier, NotifyError, folder_anomalies, inbox_counts
from kura.roles import CAP_LABEL, RIGHT_LABEL, RIGHT_SHORT, RoleError
from kura.services import Services
from kura.sourcestore import SourceError
from kura.tokens import TokenError, TokenSpec
from kura.util import iso, parse_iso, utcnow

PAGE = 100
PAGE_SIZES = (25, 50, 100, 250, 500)  # choix « Lignes par page » de l'audit
ACTIONS = {
    "revoke": ("Révoquer définitivement", "Le jeton ne pourra plus jamais être utilisé."),
    "suspend": ("Suspendre", "Le jeton est refusé jusqu'à réactivation."),
    "reactivate": ("Réactiver", "Le jeton redevient utilisable."),
    "rotate": ("Faire tourner", "Un nouveau secret est généré ; l'ancien est invalide immédiatement."),
    "delete": ("Supprimer", "Le jeton disparaît de la liste et son nom redevient libre. L'audit garde son historique."),
}
MESSAGES = {
    "saved": "Enregistré.",
    "revoked": "Jeton révoqué.",
    "deleted": "Jeton supprimé.",
    "suspended": "Jeton suspendu.",
    "reactivated": "Jeton réactivé.",
    "ack": "Alerte acquittée.",
    "password": "Mot de passe modifié : reconnectez-vous.",
    "totp_on": "TOTP activé.",
    "totp_off": "TOTP désactivé.",
    "session_revoked": "Session révoquée.",
    "conflict": "Conflit mis à jour.",
    "category": "Catégorie enregistrée.",
    "category_deleted": "Catégorie supprimée.",
    "role": "Rôle enregistré.",
    "role_deleted": "Rôle supprimé.",
    "folders": "Catégories des dossiers enregistrées.",
    "telegram": "Notifications enregistrées.",
    "saved_restart": "Enregistré. Nouvelle source : redémarrer le conteneur pour la servir.",
    "source_removed": "Source retirée : redémarrer le conteneur pour l'appliquer.",
    "telegram_test": "Message de test envoyé.",
    "telegram_report": "Rapport envoyé.",
    "telegram_forget": "Jeton du bot oublié, Telegram désactivé.",
}
log = logging.getLogger("kura.admin")


# Ton (couleur) des valeurs techniques, affichées telles quelles (en anglais : ce sont celles des
# logs, de l'audit et de l'export CSV).
TONES = {
    "ok": "ok", "active": "ok", "resolved": "ok",
    "suspended": "warn", "open": "warn", "rate_limited": "warn", "invalid_argument": "warn",
    "conflict": "warn", "invalid_path": "warn", "not_found": "warn",
    "revoked": "err", "forbidden": "err", "internal": "err", "failed": "err", "locked": "err",
    "mcp": "info", "security": "err", "api": "accent",
}  # fmt: skip
ALERT_TONES = {"icloud_placeholder": "warn", "breaker": "warn", "inbox_backlog": "warn", "notify_failure": "warn"}


def fmt_dt(value: Any, mode: str = "short") -> Markup:
    """Date ISO UTC → ``<time>`` à l'heure locale du serveur (TZ du conteneur, cf. E47).
    ``short`` : 02/12 21:12 (année ajoutée si ≠ année courante) ; ``full`` : 2026-12-02 21:12:03.
    Infobulle : valeur UTC exacte."""
    d = parse_iso(str(value)) if value else None
    if d is None:
        return Markup("—")
    local = d.astimezone()
    if mode == "full":
        txt = local.strftime("%Y-%m-%d %H:%M:%S")
    elif local.year != dt.datetime.now().year:
        txt = local.strftime("%d/%m/%Y %H:%M")
    else:
        txt = local.strftime("%d/%m %H:%M")
    return Markup('<time datetime="{}" title="{} UTC">{}</time>').format(value, d.strftime("%Y-%m-%d %H:%M:%S"), txt)


def _env() -> Environment:
    env = Environment(loader=PackageLoader("kura.admin", "templates"), autoescape=True)
    env.filters["fromjson"] = lambda s: json.loads(s) if s else None
    env.filters["dt"] = fmt_dt
    env.filters["bytes"] = kpi.human_bytes
    env.globals["TONES"] = TONES
    env.globals["ALERT_TONES"] = ALERT_TONES
    env.globals["help"] = help_text.render
    env.globals["LEVELS"] = LEVELS
    env.globals["LEVEL_TONE"] = LEVEL_TONE
    env.globals["DESCRIPTION_MAX"] = DESCRIPTION_MAX
    env.globals["LEVEL_LABEL"] = LEVEL_LABEL
    env.globals["WEEKDAYS"] = WEEKDAYS
    env.globals["RIGHTS"] = policy.RIGHTS
    env.globals["RIGHT_LABEL"] = RIGHT_LABEL
    env.globals["RIGHT_SHORT"] = RIGHT_SHORT
    env.globals["CAP_LABEL"] = CAP_LABEL
    env.globals["UNCLASSIFIED"] = policy.UNCLASSIFIED
    env.globals["version"] = __version__
    return env


@dataclass
class Ctx:
    session: Session
    ip: str | None


class AdminApp:
    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self.sec = AdminSecurity(
            svc.db, svc.settings.admin, load_or_create_key(svc.settings.storage.data_dir / "session.key")
        )
        self.templates = Jinja2Templates(env=_env())
        server = svc.settings.server
        self.hosts = server.allowed_hosts(admin=True)
        self.origins = server.allowed_origins(admin=True)

    # -- garde --------------------------------------------------------------------------
    def ip(self, request: Request) -> str | None:
        """IP client retenue (E76) : X-Forwarded-For seulement derrière un proxy de confiance."""
        return client_ip(request.scope, self.svc.runtime.trusted_proxies())

    def precheck(self, request: Request) -> Response | None:
        ip = self.ip(request)
        if not host_allowed(request.headers.get("host"), self.hosts):
            got = redact_text(str(request.headers.get("host")))[:200]
            log.warning("admin_host_rejected", extra={"host": got})
            return PlainTextResponse(
                f"Hôte non autorisé : {got}\nAcceptés (admin_hostnames + ports) : {', '.join(self.hosts)}",
                status_code=421,
            )
        if request.headers.get("authorization"):
            self.svc.audit.security("admin_bearer_rejected", "forbidden", ip=ip)
            return PlainTextResponse("Les jetons d'agent n'ouvrent pas l'administration.", status_code=403)
        rt = self.svc.runtime
        if rt.trust_source_ip and not auth.ip_in_cidrs(ip, rt.admin_cidrs()):
            self.svc.audit.security("admin_ip_rejected", "forbidden", ip=ip)
            return PlainTextResponse("Adresse source non autorisée.", status_code=403)
        if request.method == "POST" and not origin_allowed(request.headers.get("origin"), self.origins):
            got = redact_text(str(request.headers.get("origin")))[:200]
            log.warning("admin_origin_rejected", extra={"origin": got})
            return PlainTextResponse(
                f"Origine non autorisée : {got}\nAcceptées (admin_hostnames + admin_public_port) : "
                f"{', '.join(self.origins)}",
                status_code=403,
            )
        return None

    def _login_redirect(self, request: Request) -> Response:
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/admin/login"})
        return RedirectResponse("/admin/login", status_code=303)

    async def ctx(self, request: Request, *, post: bool = False) -> Ctx | Response:
        early = self.precheck(request)
        if early is not None:
            return early
        sess = self.sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage != "ok":
            if post:
                return PlainTextResponse("Session requise.", status_code=403)
            return self._login_redirect(request)
        if post:
            form = await request.form()
            token = str(form.get("csrf_token") or request.headers.get("x-csrf-token") or "")
            if not hmac.compare_digest(token, sess.csrf):
                self.svc.audit.security("admin_csrf_rejected", "forbidden", ip=self.ip(request))
                return PlainTextResponse("Jeton CSRF invalide.", status_code=403)
        return Ctx(sess, self.ip(request))

    def render(self, request: Request, name: str, ctx: Ctx | None, status: int = 200, **kw: Any) -> HTMLResponse:
        data = {
            "csrf": ctx.session.csrf if ctx else "",
            "msg": MESSAGES.get(str(request.query_params.get("ok", ""))),
            "trust_source_ip": self.svc.runtime.trust_source_ip,
            "nav": name,
            "theme": _theme(request),
            "status_code": status,
            "categories": self.svc.categories.list(),
            "roles": self.svc.roles.list(),
            **kw,
        }
        return self.templates.TemplateResponse(request, name, data, status_code=status)

    def audit(self, ctx: Ctx | None, action: str, status: str = "ok", **args: Any) -> None:
        self.svc.audit.admin(action, status, ip=ctx.ip if ctx else None, **args)

    # -- données ------------------------------------------------------------------------
    def dashboard_data(self, period: str | None = None) -> dict[str, Any]:
        db = self.svc.db
        counts = self.svc.indexer.counts()
        visible_any: set[str] = set()
        for t in self.svc.tokens.list():
            if t["status"] == "active":
                visible_any |= set(self.visible_paths(t))
        git = self.svc.git
        return {
            **kpi.compute(db, kpi.period_of(period), utcnow()),
            "active_tokens": sum(1 for t in self.svc.tokens.list() if t["status"] == "active"),
            "sources": self.sources(),
            "alerts": self.svc.alerts.open_alerts(),
            "counts": counts,
            "visible_any": len(visible_any),
            "last_scan": self.svc.indexer.last_scan,
            "last_stats": self.svc.indexer.last_stats,
            "git_last": git.last_commit(),
            "git_error": git.last_error,
            "git_pending": db.scalar("SELECT COUNT(*) FROM git_pending"),
            "inbox": sum(inbox_counts(self.svc).values()),
            "inbox_threshold": self.svc.runtime.inbox_alert_threshold(),
            "uptime": str(dt.timedelta(seconds=int(utcnow().timestamp() - self.svc.started_at))),
        }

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

    def sources(self) -> list[dict[str, Any]]:
        return [
            {"name": v.name, "writable": v.writable, "description": v.description, "root": str(v.root)}
            for v in self.svc.vault.all()
        ]

    def source_rows(self) -> list[dict[str, Any]]:
        """Sources du tableau Réglages › Sources (E75) : servies maintenant, et changements en attente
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

    def folders(self) -> list[str]:
        out: set[str] = set()
        for (p,) in self.svc.db.fetchall("SELECT path FROM notes"):
            parts = p.split("/")[:-1]
            if parts:
                out.add(parts[0])
            if len(parts) >= 2:
                out.add("/".join(parts[:2]))
        return sorted(out)


THEME_COOKIE = "kura_theme"


def _telegram_args(f: Any) -> dict[str, Any]:
    """Champs Telegram du formulaire → arguments de ``Notifier.save`` (ValueError si invalides)."""
    day, hour = str(f.get("report_weekday") or "0"), str(f.get("report_hour") or "9")
    if not (day.isdigit() and hour.isdigit()):
        raise ValueError("Telegram : jour ou heure invalide")
    return {
        "enabled": bool(f.get("telegram_enabled")),
        "chat_id": str(f.get("telegram_chat_id") or ""),
        "token": str(f.get("telegram_bot_token") or "") or None,
        "alerts": bool(f.get("telegram_alerts")),
        "report": bool(f.get("telegram_report")),
        "weekday": int(day),
        "hour": int(hour),
    }


def _theme(request: Request) -> str:
    """Thème choisi (cookie non sensible posé par admin.js) : auto, light ou dark."""
    value = request.cookies.get(THEME_COOKIE, "auto")
    return value if value in ("light", "dark") else "auto"


def _lines(value: Any) -> list[str]:
    return [x.strip() for x in str(value or "").replace("\r", "").split("\n") if x.strip()]


def _opt_int(value: Any) -> int | None:
    s = str(value or "").strip()
    if not s:
        return None
    if not s.isdigit():
        raise TokenError("les quotas doivent être des entiers positifs")
    return int(s)


def _role_ids(values: list[Any]) -> list[int]:
    out = []
    for v in values:
        if not str(v).isdigit():
            raise TokenError("rôle inconnu")
        out.append(int(str(v)))
    return out


def spec_from_form(form: Any) -> TokenSpec:
    projects = str(form.get("projects_allow") or "").strip()
    expires = str(form.get("expires_at") or "").strip()
    exp_iso = None
    if expires:
        try:
            exp = dt.datetime.fromisoformat(expires)
        except ValueError as e:
            raise TokenError("date d'expiration invalide") from e
        if exp.tzinfo is None:
            exp = exp.astimezone()
        exp_iso = iso(exp)
    path_allow = _lines(form.get("path_allow")) + [f"{f}/**" for f in form.getlist("allow_folders")]
    path_deny = _lines(form.get("path_deny")) + [f"{f}/**" for f in form.getlist("deny_folders")]
    return TokenSpec(
        name=str(form.get("name") or "").strip(),
        agent=str(form.get("agent") or "").strip(),
        llm=str(form.get("llm") or "").strip(),
        description=str(form.get("description") or "").strip(),
        roles=_role_ids(form.getlist("roles")),
        path_allow=list(dict.fromkeys(path_allow)),
        path_deny=list(dict.fromkeys(path_deny)),
        projects_allow=[p.strip() for p in projects.split(",") if p.strip()] if projects else None,
        allowed_cidrs=_lines(form.get("allowed_cidrs")),
        expires_at=exp_iso,
        rate_per_min=_opt_int(form.get("rate_per_min")),
        rate_per_day=_opt_int(form.get("rate_per_day")),
        bytes_per_hour=_opt_int(form.get("bytes_per_hour")),
        breaker_notes=_opt_int(form.get("breaker_notes")),
        breaker_window_min=_opt_int(form.get("breaker_window_min")),
        # Formulaire sans le bloc Sources (anciens clients) : vault principal seul.
        sources=[x for x in form.getlist("sources") if x] if form.get("sources_shown") else [paths.PRIMARY_SOURCE],
    )


def _set_session_cookie(resp: Response, value: str) -> None:
    resp.set_cookie(SESSION_COOKIE, value, secure=True, httponly=True, samesite="strict", path="/admin")


def mount_admin(app: FastAPI, svc: Services) -> None:
    A = AdminApp(svc)
    app.state.admin = A
    notifier = Notifier(svc)
    app.state.notifier = notifier  # les tests y remplacent l'envoi réseau
    # API JSON (E77) : montée AVANT la page 404 attrape-tout de l'ancienne interface.
    from kura.admin.api import PREFIX, build_admin_api
    from kura.admin.core import AdminCore

    core = AdminCore(svc)
    core.sec, core.notifier = A.sec, notifier
    app.state.admin_core = core
    app.mount(PREFIX, build_admin_api(core))
    from importlib import resources

    static_dir = resources.files("kura.admin") / "static"
    app.mount("/admin/static", StaticFiles(directory=str(static_dir)), name="admin-static")

    # -- login ----------------------------------------------------------------------------
    @app.get("/admin", include_in_schema=False)
    async def admin_root(request: Request) -> Response:
        early = A.precheck(request)
        return early or RedirectResponse("/admin/", status_code=307)

    @app.get("/admin/login", include_in_schema=False)
    async def login_form(request: Request) -> Response:
        early = A.precheck(request)
        if early:
            return early
        nonce = A.sec.login_nonce()
        resp = A.render(
            request, "login.html", None, login_csrf=A.sec.login_csrf(nonce), no_password=not A.sec.has_password()
        )
        resp.set_cookie(
            LOGIN_NONCE_COOKIE, nonce, secure=True, httponly=True, samesite="strict", path="/admin", max_age=900
        )
        return resp

    @app.post("/admin/login", include_in_schema=False)
    async def login_submit(request: Request) -> Response:
        early = A.precheck(request)
        if early:
            return early
        ip = A.ip(request) or "?"
        form = await request.form()
        if not A.sec.check_login_csrf(request.cookies.get(LOGIN_NONCE_COOKIE), str(form.get("csrf_token") or "")):
            svc.audit.security("admin_csrf_rejected", "forbidden", ip=ip)
            return PlainTextResponse("Jeton CSRF invalide.", status_code=403)

        def fail(status: int = 200) -> Response:
            nonce = A.sec.login_nonce()
            resp = A.render(
                request,
                "login.html",
                None,
                status=status,
                error="Identifiants invalides.",
                login_csrf=A.sec.login_csrf(nonce),
                no_password=not A.sec.has_password(),
            )
            resp.set_cookie(
                LOGIN_NONCE_COOKIE, nonce, secure=True, httponly=True, samesite="strict", path="/admin", max_age=900
            )
            return resp

        if A.sec.lockout_until(ip) is not None:
            svc.audit.security("admin_login", "locked", ip=ip)
            return fail(429)
        password = str(form.get("password") or "")
        ok = await anyio.to_thread.run_sync(A.sec.verify_password, password)
        if not ok:
            locked = A.sec.record_attempt(ip, False)
            svc.audit.security("admin_login", "failed", ip=ip)
            if locked:
                svc.alerts.raise_alert("login_lockout", f"verrouillage de la connexion admin pour {ip}", dedupe=False)
            return fail()
        if A.sec.totp_enabled():
            cookie = A.sec.create_session(ip, request.headers.get("user-agent"), stage="totp")
            resp = RedirectResponse("/admin/totp", status_code=303)
            _set_session_cookie(resp, cookie)
            return resp
        A.sec.record_attempt(ip, True)
        svc.audit.security("admin_login", "ok", ip=ip)
        cookie = A.sec.create_session(ip, request.headers.get("user-agent"))
        resp = RedirectResponse("/admin/", status_code=303)
        _set_session_cookie(resp, cookie)
        resp.delete_cookie(LOGIN_NONCE_COOKIE, path="/admin")
        return resp

    @app.get("/admin/totp", include_in_schema=False)
    async def totp_form(request: Request) -> Response:
        early = A.precheck(request)
        if early:
            return early
        sess = A.sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage != "totp":
            return RedirectResponse("/admin/login", status_code=303)
        return A.render(request, "totp.html", Ctx(sess, A.ip(request)))

    @app.post("/admin/totp", include_in_schema=False)
    async def totp_submit(request: Request) -> Response:
        early = A.precheck(request)
        if early:
            return early
        ip = A.ip(request) or "?"
        sess = A.sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage != "totp":
            return RedirectResponse("/admin/login", status_code=303)
        form = await request.form()
        if not hmac.compare_digest(str(form.get("csrf_token") or ""), sess.csrf):
            return PlainTextResponse("Jeton CSRF invalide.", status_code=403)
        if A.sec.lockout_until(ip) is not None:
            A.sec.destroy(sess.sid_hash)
            svc.audit.security("admin_totp", "locked", ip=ip)
            return RedirectResponse("/admin/login", status_code=303)
        if not A.sec.verify_totp(str(form.get("totp") or "")):
            locked = A.sec.record_attempt(ip, False)
            svc.audit.security("admin_totp", "failed", ip=ip)
            if locked:
                svc.alerts.raise_alert("login_lockout", f"verrouillage (TOTP) pour {ip}", dedupe=False)
                A.sec.destroy(sess.sid_hash)
                return RedirectResponse("/admin/login", status_code=303)
            return A.render(request, "totp.html", Ctx(sess, ip), error="Code invalide.")
        A.sec.destroy(sess.sid_hash)  # rotation : nouvel identifiant après authentification complète
        A.sec.record_attempt(ip, True)
        svc.audit.security("admin_login", "ok", ip=ip, totp=True)
        cookie = A.sec.create_session(ip, request.headers.get("user-agent"))
        resp = RedirectResponse("/admin/", status_code=303)
        _set_session_cookie(resp, cookie)
        return resp

    @app.post("/admin/logout", include_in_schema=False)
    async def logout(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        A.sec.destroy(c.session.sid_hash)
        A.audit(c, "logout")
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE, path="/admin")
        return resp

    # -- tableau de bord ------------------------------------------------------------------
    @app.get("/admin/", include_in_schema=False)
    async def dashboard(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        data = await anyio.to_thread.run_sync(A.dashboard_data, request.query_params.get("p"))
        return A.render(request, "dashboard.html", c, **data)

    @app.post("/admin/alerts/{alert_id}/ack", include_in_schema=False)
    async def ack(request: Request, alert_id: int) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        svc.alerts.acknowledge(alert_id)
        A.audit(c, "alert_ack", alert_id=alert_id)
        return RedirectResponse("/admin/?ok=ack", status_code=303)

    # -- jetons ---------------------------------------------------------------------------
    @app.get("/admin/tokens", include_in_schema=False)
    async def tokens(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        token_roles: dict[str, list[str]] = {}
        for r in svc.roles.list():
            for tid in [row[0] for row in svc.db.fetchall("SELECT token_id FROM token_roles WHERE role_id=?", (r.id,))]:
                token_roles.setdefault(tid, []).append(r.name)
        return A.render(request, "tokens.html", c, tokens=svc.tokens.list(), token_roles=token_roles)

    @app.get("/admin/empty", include_in_schema=False)
    async def empty(request: Request) -> Response:
        c = await A.ctx(request)
        return c if isinstance(c, Response) else HTMLResponse("")

    @app.get("/admin/tokens/new", include_in_schema=False)
    async def token_new(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return A.render(
            request,
            "token_form.html",
            c,
            spec=TokenSpec(name="", agent=""),
            token=None,
            folders=A.folders(),
            sources=A.sources(),
            defaults=svc.runtime.default_limits(),
        )

    @app.post("/admin/tokens/new", include_in_schema=False)
    async def token_create(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        form = await request.form()
        try:
            spec = spec_from_form(form)
            tid, plain = svc.tokens.create(spec)
        except TokenError as e:
            return A.render(
                request,
                "token_form.html",
                c,
                status=400,
                error=str(e),
                spec=locals().get("spec"),
                token=None,
                folders=A.folders(),
                sources=A.sources(),
                defaults=svc.runtime.default_limits(),
            )
        A.audit(c, "token_create", token_id=tid, name=spec.name)
        return A.render(
            request,
            "token_secret.html",
            c,
            plain=plain,
            token=svc.tokens.get(tid),
            url=svc.settings.server.public_url("/mcp"),
        )

    @app.get("/admin/tokens/{tid}/edit", include_in_schema=False)
    async def token_edit(request: Request, tid: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        row = svc.tokens.get(tid)
        if row is None or row["status"] == "revoked":
            return A.render(request, "error.html", c, status=404, error="Jeton introuvable ou révoqué.")
        return A.render(
            request,
            "token_form.html",
            c,
            spec=svc.tokens.spec_from_row(row),
            token=row,
            folders=A.folders(),
            sources=A.sources(),
            defaults=svc.runtime.default_limits(),
        )

    @app.post("/admin/tokens/{tid}/edit", include_in_schema=False)
    async def token_update(request: Request, tid: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        form = await request.form()
        row = svc.tokens.get(tid)
        try:
            spec = spec_from_form(form)
            svc.tokens.update(tid, spec)
        except TokenError as e:
            return A.render(
                request,
                "token_form.html",
                c,
                status=400,
                error=str(e),
                spec=locals().get("spec"),
                token=row,
                folders=A.folders(),
                sources=A.sources(),
                defaults=svc.runtime.default_limits(),
            )
        A.audit(c, "token_update", token_id=tid, name=spec.name)
        return RedirectResponse("/admin/tokens?ok=saved", status_code=303)

    @app.get("/admin/tokens/{tid}/confirm/{action}", include_in_schema=False)
    async def token_confirm(request: Request, tid: str, action: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        row = svc.tokens.get(tid)
        if row is None or action not in ACTIONS:
            return HTMLResponse("", status_code=404)
        label, detail = ACTIONS[action]
        return A.render(request, "confirm.html", c, token=row, action=action, label=label, detail=detail)

    @app.post("/admin/tokens/{tid}/{action}", include_in_schema=False)
    async def token_action(request: Request, tid: str, action: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        row = svc.tokens.get(tid)
        if row is None or action not in ACTIONS:
            return A.render(request, "error.html", c, status=404, error="Action ou jeton inconnu.")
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
                A.audit(c, "token_rotate", token_id=tid, name=row["name"])
                return A.render(
                    request,
                    "token_secret.html",
                    c,
                    plain=plain,
                    token=svc.tokens.get(tid),
                    url=svc.settings.server.public_url("/mcp"),
                )
        except TokenError as e:
            return A.render(request, "error.html", c, status=400, error=str(e))
        A.audit(c, f"token_{action}", token_id=tid, name=row["name"])
        ok = {"revoke": "revoked", "suspend": "suspended", "reactivate": "reactivated", "delete": "deleted"}[action]
        return RedirectResponse(f"/admin/tokens?ok={ok}", status_code=303)

    @app.get("/admin/tokens/{tid}/preview", include_in_schema=False)
    async def token_preview(request: Request, tid: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        row = svc.tokens.get(tid)
        if row is None:
            return A.render(request, "error.html", c, status=404, error="Jeton introuvable.")
        q = request.query_params
        visible = A.visible_paths(row)
        writable = set(A.visible_paths(row, writable=True))
        folder = (q.get("folder") or "").strip().rstrip("/")
        sens = q.get("sensitivity") or ""
        meta = {r[0]: r[1] for r in svc.db.fetchall("SELECT path, sensitivity FROM notes")}
        items = [
            p
            for p in visible
            if (not folder or p.startswith(folder + "/")) and (not sens or (meta.get(p) or "").lower() == sens.lower())
        ]
        page = max(1, int(q.get("page") or 1)) if (q.get("page") or "1").isdigit() else 1
        explain = None
        test_path = (q.get("test_path") or "").strip()
        if test_path:
            explain = await anyio.to_thread.run_sync(explain_path, svc, A.scope_of(row), test_path)
        return A.render(
            request,
            "preview.html",
            c,
            token=row,
            total=len(visible),
            writable_count=len(writable),
            items=items[(page - 1) * PAGE : page * PAGE],
            filtered=len(items),
            page=page,
            pages=max(1, math.ceil(len(items) / PAGE)),
            writable=writable,
            meta=meta,
            folder=folder,
            sens=sens,
            folders=A.folders(),
            sources=A.sources(),
            test_path=test_path,
            explain=explain,
        )

    # -- audit ----------------------------------------------------------------------------
    def audit_query(q: Any) -> tuple[str, list[Any]]:
        cond, params = ["1=1"], []
        if q.get("since"):
            cond.append("ts >= ?")
            params.append(q.get("since"))
        if q.get("until"):
            cond.append("ts <= ?")
            params.append(q.get("until") + "T23:59:59.999Z" if len(q.get("until")) == 10 else q.get("until"))
        if q.get("kind") in ("mcp", "api"):  # appel d'agent, par canal (E55)
            cond.append("kind = 'mcp' AND channel = ?")
            params.append(q.get("kind"))
        for key, col in (("token", "token_id"), ("kind", "kind"), ("tool", "tool_or_action"), ("status", "status")):
            if key == "kind" and q.get(key) in ("mcp", "api"):
                continue
            if q.get(key):
                cond.append(f"{col} = ?")
                params.append(q.get(key))
        if q.get("path"):
            cond.append("instr(notes_json, ?) > 0")
            params.append(json.dumps(q.get("path"), ensure_ascii=False)[1:-1])
        return " AND ".join(cond), params

    @app.get("/admin/audit", include_in_schema=False)
    async def audit_list(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        q = request.query_params
        where, params = audit_query(q)
        total = svc.db.scalar(f"SELECT COUNT(*) FROM audit_log WHERE {where}", params)  # noqa: S608
        page = int(q.get("page")) if (q.get("page") or "").isdigit() and int(q.get("page")) > 0 else 1
        size = int(q.get("n")) if (q.get("n") or "").isdigit() and int(q.get("n")) in PAGE_SIZES else PAGE
        rows = svc.db.fetchall(
            f"SELECT * FROM audit_log WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
            [*params, size, (page - 1) * size],
        )
        filters = {k: q.get(k) or "" for k in ("since", "until", "token", "kind", "tool", "status", "path")}
        qs = urlencode({k: v for k, v in filters.items() if v})
        return A.render(
            request,
            "audit.html",
            c,
            rows=[dict(r) for r in rows],
            total=total,
            page=page,
            pages=max(1, math.ceil(total / size)),
            size=size,
            sizes=PAGE_SIZES,
            f=filters,
            qs=qs,
            tokens=svc.tokens.list(),
        )

    @app.get("/admin/audit/export.csv", include_in_schema=False)
    async def audit_csv(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        where, params = audit_query(request.query_params)
        rows = svc.db.fetchall(f"SELECT * FROM audit_log WHERE {where} ORDER BY id LIMIT 100000", params)  # noqa: S608
        buf = io.StringIO()
        w = csv.writer(buf)
        cols = [
            "id",
            "ts",
            "kind",
            "token_id",
            "token_name",
            "ip",
            "tool_or_action",
            "args_json",
            "status",
            "notes_json",
            "bytes_out",
            "duration_ms",
            "commit_sha",
            "request_id",
            "channel",
        ]
        w.writerow(cols)
        for r in rows:
            w.writerow([_csv_safe(r[k]) for k in cols])
        A.audit(c, "audit_export", rows=len(rows))
        return Response(
            buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="kura-audit.csv"'},
        )

    @app.get("/admin/audit/{entry_id}", include_in_schema=False)
    async def audit_detail(request: Request, entry_id: int) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        row = svc.db.fetchone("SELECT * FROM audit_log WHERE id=?", (entry_id,))
        if row is None:
            return A.render(request, "error.html", c, status=404, error="Entrée introuvable.")
        d = dict(row)
        d["args"] = json.loads(d["args_json"] or "{}")
        d["notes"] = json.loads(d["notes_json"] or "[]")
        return A.render(request, "audit_detail.html", c, e=d)

    @app.get("/admin/commit/{sha}", include_in_schema=False)
    async def commit_view(request: Request, sha: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        path = request.query_params.get("path")
        try:
            if path:
                paths.validate_rel(path)
            text = await anyio.to_thread.run_sync(lambda: A.git_show(sha, path))
        except Exception:
            return A.render(request, "error.html", c, status=404, error="Commit introuvable.")
        A.audit(c, "commit_view", sha=sha)
        return A.render(request, "commit.html", c, sha=sha, path=path, text=text)

    # -- notes non classées / conflits --------------------------------------------------
    @app.get("/admin/unclassified", include_in_schema=False)
    async def unclassified(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        rows = svc.db.fetchall(
            f"SELECT path, title, sensitivity, parse_error FROM notes WHERE {UNCLASSIFIED_SQL} ORDER BY path"  # noqa: S608
        )
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else "(racine)"
            groups.setdefault(folder, []).append(dict(r))
        return A.render(request, "unclassified.html", c, groups=groups, total=len(rows))

    @app.get("/admin/conflicts", include_in_schema=False)
    async def conflicts(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        status = request.query_params.get("status") or "open"
        if status not in ("open", "resolved", "dismissed", "all"):
            status = "open"
        rows = svc.db.fetchall(
            "SELECT * FROM conflicts WHERE (? = 'all' OR status = ?) ORDER BY id DESC LIMIT 500", (status, status)
        )
        return A.render(request, "conflicts.html", c, rows=[dict(r) for r in rows], cstatus=status)

    @app.post("/admin/conflicts/{cid}", include_in_schema=False)
    async def conflict_update(request: Request, cid: int) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        form = await request.form()
        status = str(form.get("status") or "")
        if status not in ("resolved", "dismissed", "open"):
            return A.render(request, "error.html", c, status=400, error="Statut invalide.")
        note = str(form.get("admin_note") or "")[:2000]
        svc.db.execute(
            "UPDATE conflicts SET status=?, admin_note=?, resolved_at=? WHERE id=?",
            (status, note, iso() if status != "open" else None, cid),
        )
        A.audit(c, "conflict_update", conflict_id=cid, status=status)
        return RedirectResponse("/admin/conflicts?ok=conflict", status_code=303)

    # -- paramètres ---------------------------------------------------------------------
    def settings_view(request: Request, c: Ctx, status: int = 200, **kw: Any) -> Response:
        rt = svc.runtime
        return A.render(
            request,
            "settings.html",
            c,
            status=status,
            source_rows=A.source_rows(),
            sources_dir=svc.source_store.root,
            source_folders=svc.source_store.free_folders(),
            extra_excludes="\n".join(rt.get("extra_excludes", [])),
            builtin_excludes=svc.settings.effective_excludes(),
            inbox_dir=rt.inbox_dir(),
            lim=rt.default_limits(),
            agent_cidrs="\n".join(rt.agent_cidrs()),
            admin_cidrs="\n".join(rt.admin_cidrs()),
            retention=rt.audit_retention_days(),
            inbox_threshold=rt.inbox_alert_threshold(),
            core_protected=[f"{policy.KURA_PREFIX}*", *sorted(policy.PROTECTED_FIELDS)],
            protected_fields="\n".join(rt.protected_fields()),
            auto_frontmatter=rt.auto_frontmatter(),
            frontmatter_pending=pending_count(svc),
            telegram=notifier.config(),
            server=svc.settings.server,
            trusted_proxies="\n".join(rt.trusted_proxies()),
            conn={
                "peer": peer_ip(request.scope),
                "xff": forwarded_for(request.scope),
                "ip": c.ip,
                "admin_ok": auth.ip_in_cidrs(c.ip, rt.admin_cidrs()),
            },
            **kw,
        )

    def account_view(request: Request, c: Ctx, status: int = 200, **kw: Any) -> Response:
        """Page « Compte » : mot de passe, TOTP, sessions (actions immédiates, hors formulaire Réglages)."""
        return A.render(
            request,
            "account.html",
            c,
            status=status,
            totp_enabled=A.sec.totp_enabled(),
            sessions=A.sec.list_sessions(),
            current=c.session.sid_hash,
            **kw,
        )

    @app.get("/admin/settings", include_in_schema=False)
    async def settings_get(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return settings_view(request, c)

    @app.get("/admin/settings/account", include_in_schema=False)
    async def account_get(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return account_view(request, c)

    @app.post("/admin/settings", include_in_schema=False)
    async def settings_post(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            values: dict[str, Any] = {
                "extra_excludes": _lines(f.get("extra_excludes")),
                "inbox_dir": str(f.get("inbox_dir") or "").strip(),
                "agent_allowed_cidrs": _lines(f.get("agent_allowed_cidrs")),
                "admin_allowed_cidrs": _lines(f.get("admin_allowed_cidrs")),
            }
            for k in (
                "rate_per_min",
                "rate_per_day",
                "bytes_per_hour",
                "breaker_notes",
                "breaker_window_min",
                "audit_retention_days",
                "inbox_alert_threshold",
            ):
                v = str(f.get(k) or "").strip()
                if k == "inbox_alert_threshold" and k not in f:
                    continue  # champ absent du formulaire : valeur actuelle conservée
                if not v.isdigit():
                    raise ValueError(f"{k} doit être un entier > 0")
                values[k] = int(v)
            if "protected_fields" in f:
                values["protected_fields"] = _lines(f.get("protected_fields"))
            if "auto_frontmatter_shown" in f:  # case à cocher : absente du formulaire quand décochée
                values["auto_frontmatter"] = "auto_frontmatter" in f
            if "trusted_proxies" in f:
                values["trusted_proxies"] = _lines(f.get("trusted_proxies"))
            if "ip_controls_shown" in f:  # case à cocher : absente du formulaire quand décochée
                values["ip_controls"] = "ip_controls" in f
            # Garde anti-blocage (E76) : l'admin qui enregistre doit rester admis avec les NOUVEAUX réglages.
            on = values.get("ip_controls", svc.runtime.trust_source_ip)
            new_ip = client_ip(request.scope, values.get("trusted_proxies", svc.runtime.trusted_proxies()))
            if on and not auth.ip_in_cidrs(new_ip, values["admin_allowed_cidrs"]):
                raise ValueError(
                    f"ces réglages vous couperaient de l'administration : votre IP retenue serait {new_ip}, "
                    "hors des CIDR admin"
                )
            tg = _telegram_args(f) if "telegram_shown" in f else None
            new_src = None
            if any(str(f.get(k) or "").strip() for k in ("new_source_folder", "new_source_name")):
                try:
                    new_src = svc.source_store.validate_new(
                        name=str(f.get("new_source_name") or ""),
                        folder=str(f.get("new_source_folder") or ""),
                        description=str(f.get("new_source_description") or ""),
                        default_category=str(f.get("new_source_category") or ""),
                        categories=svc.categories.names(),
                    )
                except SourceError as e:
                    raise ValueError(f"Source : {e}") from e
            # Un seul bouton Enregistrer : tout le formulaire passe, ou rien (une transaction).
            with svc.db.tx():
                svc.runtime.validate_and_save(values)
                if tg is not None:
                    try:
                        notifier.save(**tg)
                    except ValueError as e:
                        raise ValueError(f"Telegram : {e}") from e
                if new_src is not None:
                    svc.source_store.add(new_src)
        except ValueError as e:
            svc.runtime.reload()  # surcharges annulées par le ROLLBACK
            return settings_view(request, c, status=400, error=str(e))
        A.audit(c, "settings_update", keys=sorted(values))
        if tg is not None:
            A.audit(c, "telegram_update", enabled=tg["enabled"])
        if new_src is not None:
            A.audit(c, "source_add", name=new_src["name"], folder=new_src["folder"])
            return RedirectResponse("/admin/settings?ok=saved_restart#sources", status_code=303)
        return RedirectResponse("/admin/settings?ok=saved", status_code=303)

    @app.get("/admin/settings/sources/{name}/confirm-remove", include_in_schema=False)
    async def source_confirm_remove(request: Request, name: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        if name not in {s["name"] for s in svc.source_store.list()}:
            return HTMLResponse("", status_code=404)
        return A.render(
            request,
            "confirm_generic.html",
            c,
            title=f"Retirer la source « {name} » ?",
            detail="Les agents ne la verront plus après le redémarrage du conteneur. Le dossier n'est pas touché.",
            action=f"/admin/settings/sources/{name}/remove",
            label="Retirer",
            danger=True,
        )

    @app.post("/admin/settings/sources/{name}/remove", include_in_schema=False)
    async def source_remove(request: Request, name: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        if not svc.source_store.remove(name):
            return A.render(
                request, "error.html", c, status=404, error="Source inconnue (ou déclarée dans config.toml)."
            )
        A.audit(c, "source_remove", name=name)
        return RedirectResponse("/admin/settings?ok=source_removed#sources", status_code=303)

    @app.post("/admin/settings/password", include_in_schema=False)
    async def password_post(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        old, new, confirm = (str(f.get(k) or "") for k in ("old", "new", "confirm"))
        if not await anyio.to_thread.run_sync(A.sec.verify_password, old):
            A.audit(c, "password_change", "failed")
            return account_view(request, c, status=400, error="Ancien mot de passe incorrect.")
        if new != confirm:
            return account_view(request, c, status=400, error="Les deux saisies diffèrent.")
        try:
            await anyio.to_thread.run_sync(A.sec.set_password, new)
        except PasswordPolicyError as e:
            return account_view(request, c, status=400, error=str(e))
        A.audit(c, "password_change")
        resp = RedirectResponse("/admin/login?ok=password", status_code=303)
        resp.delete_cookie(SESSION_COOKIE, path="/admin")
        return resp

    @app.post("/admin/settings/totp/start", include_in_schema=False)
    async def totp_start(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        secret = A.sec.new_totp_secret()
        A.sec.set_pending_totp(c.session.sid_hash, secret)
        qr = segno.make(A.sec.provisioning_uri(secret), error="m")
        svg = qr.svg_inline(scale=5, dark="#000", light="#fff")
        return account_view(request, c, totp_setup={"secret": secret, "svg": svg})

    @app.post("/admin/settings/totp/confirm", include_in_schema=False)
    async def totp_confirm(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        secret = c.session.pending_totp_secret
        if not secret or not A.sec.verify_totp(str(f.get("code") or ""), secret):
            A.audit(c, "totp_enable", "failed")
            return account_view(request, c, status=400, error="Code TOTP invalide : recommencer l'activation.")
        A.sec.enable_totp(secret)
        A.sec.set_pending_totp(c.session.sid_hash, None)
        A.audit(c, "totp_enable")
        return RedirectResponse("/admin/settings/account?ok=totp_on", status_code=303)

    @app.post("/admin/settings/totp/disable", include_in_schema=False)
    async def totp_disable(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        if not await anyio.to_thread.run_sync(A.sec.verify_password, str(f.get("password") or "")) or not (
            A.sec.verify_totp(str(f.get("code") or ""))
        ):
            A.audit(c, "totp_disable", "failed")
            return account_view(request, c, status=400, error="Mot de passe ou code invalide.")
        A.sec.disable_totp()
        A.audit(c, "totp_disable")
        return RedirectResponse("/admin/settings/account?ok=totp_off", status_code=303)

    @app.post("/admin/settings/sessions/{sid}/revoke", include_in_schema=False)
    async def session_revoke(request: Request, sid: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        A.sec.destroy(sid)
        A.audit(c, "session_revoke")
        return RedirectResponse("/admin/settings/account?ok=session_revoked", status_code=303)

    # -- notifications Telegram (E57) -----------------------------------------------------
    @app.post("/admin/settings/telegram", include_in_schema=False)
    async def telegram_post(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            notifier.save(**_telegram_args(f))
        except ValueError as e:
            return settings_view(request, c, status=400, error=f"Telegram : {e}")
        A.audit(c, "telegram_update", enabled=bool(f.get("telegram_enabled")))
        return RedirectResponse("/admin/settings?ok=telegram#notifications", status_code=303)

    @app.post("/admin/settings/telegram/{action}", include_in_schema=False)
    async def telegram_action(request: Request, action: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        try:
            if action == "test":
                await anyio.to_thread.run_sync(lambda: notifier.send("<b>Kura</b> : message de test ✅"))
            elif action == "report":
                await anyio.to_thread.run_sync(lambda: notifier.weekly_report(force=True))
            elif action == "forget":
                notifier.forget_token()
            else:
                return A.render(request, "error.html", c, status=404, error="Action inconnue.")
        except NotifyError as e:
            A.audit(c, f"telegram_{action}", status="failed")
            return settings_view(request, c, status=502, error=f"Telegram : {e}")
        A.audit(c, f"telegram_{action}")
        return RedirectResponse(f"/admin/settings?ok=telegram_{action}#notifications", status_code=303)

    # -- catégories (E50) ------------------------------------------------------------------
    def categories_view(request: Request, c: Ctx, status: int = 200, **kw: Any) -> Response:
        return A.render(request, "categories.html", c, status=status, usage=svc.categories.usage(), **kw)

    def category_modal(request: Request, c: Ctx, cat: Any, status: int = 200, **kw: Any) -> Response:
        usage = svc.categories.usage().get(cat.name, {}) if cat else {}
        return A.render(request, "category_modal.html", c, status=status, cat=cat, usage=usage, **kw)

    def _category_form(f: Any) -> tuple[str, str, int, str | None]:
        lvl = str(f.get("level") or "1")
        if not lvl.isdigit():
            raise CategoryError("niveau : 0 à 4")
        repl = str(f.get("replaced_by") or "").strip() or None
        return str(f.get("label") or ""), str(f.get("description") or ""), int(lvl), repl

    @app.get("/admin/categories", include_in_schema=False)
    async def categories_get(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return categories_view(request, c)

    @app.get("/admin/categories/new", include_in_schema=False)
    async def category_new(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return category_modal(request, c, None)

    @app.post("/admin/categories", include_in_schema=False)
    async def category_create(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            label, desc, level, _ = _category_form(f)
            name = svc.categories.create(str(f.get("name") or ""), label, desc, level)
        except CategoryError as e:
            return categories_view(request, c, status=400, error=str(e))
        A.audit(c, "category_create", name=name)
        return RedirectResponse("/admin/categories?ok=category", status_code=303)

    @app.get("/admin/categories/{name}/edit", include_in_schema=False)
    async def category_edit(request: Request, name: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        cat = svc.categories.get(name)
        if cat is None:
            return HTMLResponse("", status_code=404)
        return category_modal(request, c, cat)

    @app.post("/admin/categories/{name}", include_in_schema=False)
    async def category_update(request: Request, name: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            label, desc, level, repl = _category_form(f)
            svc.categories.update(name, label, desc, level, repl)
        except CategoryError as e:
            return categories_view(request, c, status=400, error=f"{name} : {e}")
        A.audit(c, "category_update", name=name, replaced_by=repl)
        return RedirectResponse("/admin/categories?ok=category", status_code=303)

    @app.get("/admin/categories/{name}/confirm-delete", include_in_schema=False)
    async def category_confirm(request: Request, name: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        cat = svc.categories.get(name)
        if cat is None:
            return HTMLResponse("", status_code=404)
        return A.render(
            request,
            "confirm_generic.html",
            c,
            title=f"Supprimer la catégorie « {cat.label} » ?",
            detail="Refusé tant qu'une note, un rôle, un dossier ou une catégorie l'utilise encore.",
            action=f"/admin/categories/{cat.name}/delete",
            label="Supprimer",
            danger=True,
        )

    @app.post("/admin/categories/{name}/delete", include_in_schema=False)
    async def category_delete(request: Request, name: str) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        try:
            svc.categories.delete(name)
        except CategoryError as e:
            return categories_view(request, c, status=400, error=f"{name} : {e}")
        A.audit(c, "category_delete", name=name)
        return RedirectResponse("/admin/categories?ok=category_deleted", status_code=303)

    # -- rôles (E61) -------------------------------------------------------------------------
    def roles_view(request: Request, c: Ctx, status: int = 200, **kw: Any) -> Response:
        return A.render(request, "roles.html", c, status=status, **kw)

    def _role_form(f: Any) -> tuple[str, str, set[str], set[tuple[str, str]]]:
        grants: set[tuple[str, str]] = set()
        for v in f.getlist("g"):
            key, _, right = str(v).partition("|")
            grants.add((key, right))
        caps = {str(x) for x in f.getlist("caps")}
        return str(f.get("name") or ""), str(f.get("description") or ""), caps, grants

    @app.get("/admin/roles", include_in_schema=False)
    async def roles_get(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return roles_view(request, c)

    @app.get("/admin/roles/new", include_in_schema=False)
    async def role_new(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return A.render(request, "role_modal.html", c, role=None)

    @app.post("/admin/roles", include_in_schema=False)
    async def role_create(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            name, desc, caps, grants = _role_form(f)
            rid = svc.roles.create(name, desc, caps, grants)
        except RoleError as e:
            return roles_view(request, c, status=400, error=str(e))
        A.audit(c, "role_create", role_id=rid, name=name)
        return RedirectResponse("/admin/roles?ok=role", status_code=303)

    @app.get("/admin/roles/{rid}/edit", include_in_schema=False)
    async def role_edit(request: Request, rid: int) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        role = svc.roles.get(rid)
        if role is None:
            return HTMLResponse("", status_code=404)
        return A.render(request, "role_modal.html", c, role=role)

    @app.post("/admin/roles/{rid}", include_in_schema=False)
    async def role_update(request: Request, rid: int) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        try:
            name, desc, caps, grants = _role_form(f)
            svc.roles.update(rid, name, desc, caps, grants)
        except RoleError as e:
            return roles_view(request, c, status=400, error=str(e))
        A.audit(c, "role_update", role_id=rid, name=name, caps=sorted(caps), grants=sorted("|".join(g) for g in grants))
        return RedirectResponse("/admin/roles?ok=role", status_code=303)

    @app.get("/admin/roles/{rid}/confirm-delete", include_in_schema=False)
    async def role_confirm(request: Request, rid: int) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        role = svc.roles.get(rid)
        if role is None:
            return HTMLResponse("", status_code=404)
        return A.render(
            request,
            "confirm_generic.html",
            c,
            title=f"Supprimer le rôle « {role.name} » ?",
            detail="Refusé tant qu'un jeton porte ce rôle.",
            action=f"/admin/roles/{rid}/delete",
            label="Supprimer",
            danger=True,
        )

    @app.post("/admin/roles/{rid}/delete", include_in_schema=False)
    async def role_delete(request: Request, rid: int) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        try:
            svc.roles.delete(rid)
        except RoleError as e:
            return roles_view(request, c, status=400, error=str(e))
        A.audit(c, "role_delete", role_id=rid)
        return RedirectResponse("/admin/roles?ok=role_deleted", status_code=303)

    # -- arborescence (E53) ----------------------------------------------------------------
    def folders_view(request: Request, c: Ctx, status: int = 200, **kw: Any) -> Response:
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
                    "own": assigned.get(d),
                    "effective": cat,
                    "inherited_from": origin if origin != d else None,
                    "notes": counts.get(d, 0),
                    "missing": d not in svc.indexer.dirs,
                }
            )
        return A.render(
            request,
            "folders.html",
            c,
            status=status,
            rows=rows,
            anomalies=folder_anomalies(svc),
            inbox=inbox_counts(svc),
            inbox_threshold=svc.runtime.inbox_alert_threshold(),
            **kw,
        )

    @app.get("/admin/folders", include_in_schema=False)
    async def folders_get(request: Request) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return folders_view(request, c)

    @app.post("/admin/folders", include_in_schema=False)
    async def folders_post(request: Request) -> Response:
        c = await A.ctx(request, post=True)
        if isinstance(c, Response):
            return c
        f = await request.form()
        values = {str(k)[4:]: (str(v) or None) for k, v in f.multi_items() if str(k).startswith("cat:")}
        try:
            n = svc.folders.set_many(values)
        except CategoryError as e:
            return folders_view(request, c, status=400, error=str(e))
        A.audit(c, "folders_update", changes=n)
        return RedirectResponse("/admin/folders?ok=folders", status_code=303)

    # Toujours en dernier : une page inconnue de l'admin s'affiche dans l'interface, pas en JSON brut.
    @app.get("/admin/{rest:path}", include_in_schema=False)
    async def admin_not_found(request: Request, rest: str) -> Response:
        c = await A.ctx(request)
        if isinstance(c, Response):
            return c
        return A.render(request, "error.html", c, status=404, error="Page introuvable.")


def _csv_safe(v: Any) -> Any:
    """Neutralise l'injection de formules dans un tableur."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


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
    return {
        "path": rel,
        "visible": vis.allowed,
        "writable": wr.allowed,
        "reason": vis.reason,
        "write_reason": wr.reason,
    }
