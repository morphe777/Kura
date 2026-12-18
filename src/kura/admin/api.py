"""API JSON de l'administration, ``/admin/api/v1`` (E77) : seul contrat entre le front et le back.

Adaptateur mince de :mod:`kura.admin.core` (aucune règle métier ici). Description OpenAPI :
``GET /admin/api/v1/openapi.json`` (session requise).

Sécurité (au moins le niveau de l'ancien rendu serveur) :
- garde commune : Host autorisé (421), aucun ``Authorization`` (403), CIDR admin si contrôles IP (403) ;
- session par cookie ``kura_session`` (HttpOnly, Secure, SameSite=Strict, Path=/admin), TOTP, verrouillage ;
- toute écriture (POST, PUT, PATCH, DELETE) : ``Content-Type: application/json`` (415 sinon), ``Origin``
  autorisée si présente, et en-tête ``X-CSRF-Token`` égal au jeton CSRF de la session (403 sinon) ;
  avant connexion : jeton CSRF dérivé d'un nonce de connexion (cookie), comme avant.
- erreurs : ``{"code": "...", "message": "..."}``, messages en français, montrés tels quels.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any

import anyio
import segno
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from kura import __version__
from kura.admin.core import TOKEN_ACTIONS, AdminCore, AdminError, spec_from_payload, telegram_args
from kura.admin.security import LOGIN_NONCE_COOKIE, SESSION_COOKIE, PasswordPolicyError, Session
from kura.categories import CategoryError
from kura.notify import NotifyError
from kura.roles import RoleError
from kura.tokens import TokenError

PREFIX = "/admin/api/v1"
COOKIE_PATH = "/admin"
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


class ErrorBody(BaseModel):
    code: str = Field(description="Code stable, à tester par le client.")
    message: str = Field(description="Message en français, à montrer tel quel.")
    details: Any | None = None


ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorBody, "description": "Requête refusée par une règle (message à montrer)."},
    401: {"model": ErrorBody, "description": "UNAUTHENTICATED : session requise."},
    403: {"model": ErrorBody, "description": "Bearer, IP, Origin ou jeton CSRF refusé."},
    404: {"model": ErrorBody, "description": "NOT_FOUND."},
    415: {"model": ErrorBody, "description": "Écriture sans Content-Type: application/json."},
    421: {"model": ErrorBody, "description": "HOST_REJECTED : hôte non autorisé."},
}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(Body):
    password: str = ""


class CodeBody(Body):
    code: str = ""


class PasswordBody(Body):
    old: str = ""
    new: str = ""
    confirm: str = ""


class TotpDisableBody(Body):
    password: str = ""
    code: str = ""


Num = int | str | None


class TokenBody(Body):
    name: str = ""
    agent: str = ""
    llm: str = ""
    description: str = ""
    roles: list[int | str] = []
    sources: list[str] | None = None
    path_allow: list[str] | str = []
    allow_folders: list[str] = []
    path_deny: list[str] | str = []
    deny_folders: list[str] = []
    projects_allow: list[str] | str | None = None
    allowed_cidrs: list[str] | str = []
    expires_at: str | None = Field(None, description="Heure locale du conteneur, AAAA-MM-JJTHH:MM.")
    rate_per_min: Num = None
    rate_per_day: Num = None
    bytes_per_hour: Num = None
    breaker_notes: Num = None
    breaker_window_min: Num = None


class ConflictBody(Body):
    status: str
    admin_note: str = ""


class TelegramBody(Body):
    enabled: bool = False
    chat_id: str = ""
    bot_token: str = Field("", description="Vide : jeton actuel conservé.")
    alerts: bool = False
    report: bool = False
    report_weekday: int | str = 0
    report_hour: int | str = 9


class NewSourceBody(Body):
    folder: str = ""
    name: str = ""
    description: str = ""
    category: str = ""


class SettingsBody(Body):
    inbox_dir: str = ""
    inbox_alert_threshold: Num = None
    extra_excludes: list[str] | str = []
    archive_dirs: list[str] | str | None = None
    obsidian_name: str | None = None
    guide_path: str | None = None
    projects_root: str | None = None
    templates_dir: str | None = None
    protected_fields: list[str] | str | None = None
    auto_frontmatter: bool | None = None
    ip_controls: bool | None = None
    trusted_proxies: list[str] | str | None = None
    agent_allowed_cidrs: list[str] | str = []
    admin_allowed_cidrs: list[str] | str = []
    rate_per_min: Num = None
    rate_per_day: Num = None
    bytes_per_hour: Num = None
    breaker_notes: Num = None
    breaker_window_min: Num = None
    audit_retention_days: Num = None
    rescan_seconds: Num = None
    watch_notes_day: Num = None
    watch_notes_week: Num = None
    watch_folders_hour: Num = None
    watch_categories_hour: Num = None
    telegram: TelegramBody | None = None
    new_source: NewSourceBody | None = None


class CategoryBody(Body):
    name: str = ""
    label: str = ""
    description: str = ""
    level: int | str = 1
    replaced_by: str | None = None
    ai_hidden: bool | None = Field(None, description="Jamais exposée aux IA (E94) ; absent = inchangé.")


class RoleBody(Body):
    name: str = ""
    description: str = ""
    caps: list[str] = []
    grants: list[tuple[str, str]] = Field([], description="Paires [catégorie en minuscules | _unclassified, droit].")


class FoldersBody(Body):
    values: dict[str, str | None] = Field(description="Dossier → nom de catégorie ; vide ou null : aucune.")


@dataclass
class Ctx:
    session: Session
    ip: str | None


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(body, status_code=status)


def _set_session_cookie(resp: Response, value: str) -> None:
    resp.set_cookie(SESSION_COOKIE, value, secure=True, httponly=True, samesite="strict", path=COOKIE_PATH)


def _category(cat: Any) -> dict[str, Any]:
    return {"name": cat.name, "label": cat.label, "description": cat.description, "level": cat.level,
            "replaced_by": cat.replaced_by, "ai_hidden": cat.ai_hidden}  # fmt: skip


def _role(r: Any) -> dict[str, Any]:
    return {"id": r.id, "name": r.name, "description": r.description, "caps": sorted(r.caps),
            "grants": sorted([k, x] for k, x in r.grants), "tokens": list(r.tokens)}  # fmt: skip


def build_admin_api(core: AdminCore) -> FastAPI:
    svc = core.svc
    sec = core.sec
    api = FastAPI(
        title="Kura — API d'administration",
        version=__version__,
        description="Contrat entre le front d'administration et le serveur (E77). Session par cookie ; "
        "écritures en JSON avec l'en-tête X-CSRF-Token.",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses=ERRORS,
    )

    @api.exception_handler(AdminError)
    async def on_admin_error(request: Request, e: AdminError) -> Response:
        return _error(e.status, e.code, e.message)

    @api.exception_handler(RequestValidationError)
    async def on_validation(request: Request, e: RequestValidationError) -> Response:
        details = [{"loc": list(x.get("loc", ())), "msg": x.get("msg")} for x in e.errors()]
        return _error(400, "VALIDATION_ERROR", "Requête invalide.", details)

    # -- garde --------------------------------------------------------------------------------
    def early(request: Request) -> None:
        refusal = core.guard(request.scope, request.headers, request.method)
        if refusal is not None:
            raise AdminError(refusal.status, refusal.code, refusal.message)
        if request.method in WRITE_METHODS:
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise AdminError(415, "JSON_REQUIRED", "Écriture : Content-Type application/json attendu.")

    def check_csrf(request: Request, expected: str) -> None:
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), expected):
            svc.audit.security("admin_csrf_rejected", "forbidden", ip=core.ip(request.scope))
            raise AdminError(403, "CSRF_REJECTED", "Jeton CSRF invalide.")

    def ctx(request: Request) -> Ctx:
        early(request)
        sess = sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage != "ok":
            raise AdminError(401, "UNAUTHENTICATED", "Session requise.")
        if request.method in WRITE_METHODS:
            check_csrf(request, sess.csrf)
        return Ctx(sess, core.ip(request.scope))

    def query(request: Request) -> dict[str, str]:
        return {k: v for k, v in request.query_params.items()}

    # -- session --------------------------------------------------------------------------------
    @api.get("/auth/session", summary="État de la session ; sans session : nonce de connexion")
    async def session_state(request: Request) -> Response:
        early(request)
        sess = sec.get_session(request.cookies.get(SESSION_COOKIE))
        stage = sess.stage if sess is not None and sess.stage in ("ok", "totp") else "none"
        # Toujours un nonce de connexion neuf (re-connexion possible depuis n'importe quel état).
        nonce = sec.login_nonce()
        body: dict[str, Any] = {
            "authenticated": stage == "ok",
            "stage": stage,
            "login_csrf": sec.login_csrf(nonce),
            "no_password": not sec.has_password(),
        }
        if sess is not None and stage != "none":
            body["csrf"] = sess.csrf
        resp = JSONResponse(body)
        resp.set_cookie(
            LOGIN_NONCE_COOKIE, nonce, secure=True, httponly=True, samesite="strict", path=COOKIE_PATH, max_age=900
        )
        return resp

    @api.post("/auth/login", summary="Connexion (X-CSRF-Token = login_csrf)")
    async def login(request: Request, body: LoginBody) -> Response:
        early(request)
        ip = core.ip(request.scope) or "?"
        if not sec.check_login_csrf(request.cookies.get(LOGIN_NONCE_COOKIE), request.headers.get("x-csrf-token")):
            svc.audit.security("admin_csrf_rejected", "forbidden", ip=ip)
            raise AdminError(403, "CSRF_REJECTED", "Jeton CSRF invalide.")
        if sec.lockout_until(ip) is not None:
            svc.audit.security("admin_login", "locked", ip=ip)
            raise AdminError(429, "LOCKED", "Identifiants invalides.")
        ok = await anyio.to_thread.run_sync(sec.verify_password, body.password)
        if not ok:
            locked = sec.record_attempt(ip, False)
            svc.audit.security("admin_login", "failed", ip=ip)
            if locked:
                svc.alerts.raise_alert("login_lockout", f"verrouillage de la connexion admin pour {ip}", dedupe=False)
            raise AdminError(401, "INVALID_CREDENTIALS", "Identifiants invalides.")
        ua = request.headers.get("user-agent")
        if sec.totp_enabled():
            cookie = sec.create_session(ip, ua, stage="totp")
            stage = "totp"
        else:
            sec.record_attempt(ip, True)
            svc.audit.security("admin_login", "ok", ip=ip)
            cookie = sec.create_session(ip, ua)
            stage = "ok"
        new = sec.get_session(cookie, touch=False)
        resp = JSONResponse({"stage": stage, "csrf": new.csrf if new else ""})
        _set_session_cookie(resp, cookie)
        if stage == "ok":
            resp.delete_cookie(LOGIN_NONCE_COOKIE, path=COOKIE_PATH)
        return resp

    @api.post("/auth/totp", summary="Second facteur (session à l'étape totp)")
    async def totp(request: Request, body: CodeBody) -> Response:
        early(request)
        ip = core.ip(request.scope) or "?"
        sess = sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage != "totp":
            raise AdminError(401, "UNAUTHENTICATED", "Session requise.")
        check_csrf(request, sess.csrf)
        if sec.lockout_until(ip) is not None:
            sec.destroy(sess.sid_hash)
            svc.audit.security("admin_totp", "locked", ip=ip)
            raise AdminError(429, "LOCKED", "Trop de tentatives : reconnectez-vous plus tard.")
        if not sec.verify_totp(body.code):
            locked = sec.record_attempt(ip, False)
            svc.audit.security("admin_totp", "failed", ip=ip)
            if locked:
                svc.alerts.raise_alert("login_lockout", f"verrouillage (TOTP) pour {ip}", dedupe=False)
                sec.destroy(sess.sid_hash)
                raise AdminError(429, "LOCKED", "Trop de tentatives : reconnectez-vous plus tard.")
            raise AdminError(401, "INVALID_CODE", "Code invalide.")
        sec.destroy(sess.sid_hash)  # rotation : nouvel identifiant après authentification complète
        sec.record_attempt(ip, True)
        svc.audit.security("admin_login", "ok", ip=ip, totp=True)
        cookie = sec.create_session(ip, request.headers.get("user-agent"))
        new = sec.get_session(cookie, touch=False)
        resp = JSONResponse({"stage": "ok", "csrf": new.csrf if new else ""})
        _set_session_cookie(resp, cookie)
        resp.delete_cookie(LOGIN_NONCE_COOKIE, path=COOKIE_PATH)
        return resp

    @api.post("/auth/logout", summary="Déconnexion")
    async def logout(request: Request) -> Response:
        # Aussi à l'étape TOTP (« Revenir à la connexion ») : CSRF de la session exigé dans les deux cas.
        early(request)
        sess = sec.get_session(request.cookies.get(SESSION_COOKIE))
        if sess is None or sess.stage not in ("ok", "totp"):
            raise AdminError(401, "UNAUTHENTICATED", "Session requise.")
        check_csrf(request, sess.csrf)
        sess_ip = core.ip(request.scope)
        sec.destroy(sess.sid_hash)
        core.audit(sess_ip, "logout")
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path=COOKIE_PATH)
        return resp

    # -- référentiel, contrat --------------------------------------------------------------------
    @api.get("/meta", summary="Version, fuseau, textes d'aide et libellés (source unique : le serveur)")
    async def meta(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.meta()

    @api.get("/status", summary="Pied de page : version, commit, état du scan de l'index (E78)")
    async def status(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.status()

    @api.get("/openapi.json", summary="Ce document", include_in_schema=False)
    async def openapi(request: Request) -> dict[str, Any]:
        ctx(request)
        return api.openapi()

    # -- tableau de bord ---------------------------------------------------------------------------
    @api.get("/dashboard", summary="Tableau de bord (p = 24h | 7d)")
    async def dashboard(request: Request, p: str | None = None) -> dict[str, Any]:
        ctx(request)
        return await anyio.to_thread.run_sync(core.dashboard, p)

    @api.post("/alerts/{alert_id}/ack", summary="Acquitter une alerte")
    async def ack(request: Request, alert_id: int) -> dict[str, Any]:
        c = ctx(request)
        svc.alerts.acknowledge(alert_id)
        core.audit(c.ip, "alert_ack", alert_id=alert_id)
        return {"ok": True}

    @api.post("/alerts/ack-all", summary="Acquitter toutes les alertes ouvertes (une ligne d'audit par alerte)")
    async def ack_all(request: Request) -> dict[str, Any]:
        c = ctx(request)
        return {"ok": True, "count": core.ack_all(c.ip)}

    # -- référentiels partagés par les écrans ------------------------------------------------------
    @api.get("/categories", summary="Catalogue des catégories et leurs usages")
    async def categories(request: Request) -> dict[str, Any]:
        ctx(request)
        return {"categories": [_category(c) for c in svc.categories.list()], "usage": svc.categories.usage()}

    @api.post("/categories", summary="Créer une catégorie")
    async def category_create(request: Request, body: CategoryBody) -> dict[str, Any]:
        c = ctx(request)
        try:
            level = _level(body.level)
            name = svc.categories.create(body.name, body.label, body.description, level, bool(body.ai_hidden))
        except CategoryError as e:
            raise AdminError(400, "CATEGORY_INVALID", str(e)) from e
        core.audit(c.ip, "category_create", name=name, ai_hidden=bool(body.ai_hidden))
        return {"ok": True, "name": name}

    @api.put("/categories/{name}", summary="Modifier une catégorie (nom technique figé)")
    async def category_update(request: Request, name: str, body: CategoryBody) -> dict[str, Any]:
        c = ctx(request)
        if svc.categories.get(name) is None:
            raise AdminError(404, "NOT_FOUND", "Catégorie introuvable.")
        repl = (body.replaced_by or "").strip() or None
        try:
            svc.categories.update(name, body.label, body.description, _level(body.level), repl, body.ai_hidden)
        except CategoryError as e:
            raise AdminError(400, "CATEGORY_INVALID", f"{name} : {e}") from e
        core.audit(c.ip, "category_update", name=name, replaced_by=repl, ai_hidden=body.ai_hidden)
        return {"ok": True}

    @api.delete("/categories/{name}", summary="Supprimer une catégorie inutilisée")
    async def category_delete(request: Request, name: str) -> dict[str, Any]:
        c = ctx(request)
        if svc.categories.get(name) is None:
            raise AdminError(404, "NOT_FOUND", "Catégorie introuvable.")
        try:
            svc.categories.delete(name)
        except CategoryError as e:
            raise AdminError(400, "CATEGORY_INVALID", f"{name} : {e}") from e
        core.audit(c.ip, "category_delete", name=name)
        return {"ok": True}

    @api.get("/roles", summary="Rôles, leurs droits et les jetons qui les portent")
    async def roles(request: Request) -> dict[str, Any]:
        ctx(request)
        return {"roles": [_role(r) for r in svc.roles.list()]}

    @api.post("/roles", summary="Créer un rôle")
    async def role_create(request: Request, body: RoleBody) -> dict[str, Any]:
        c = ctx(request)
        caps, grants = set(body.caps), {(k, r) for k, r in body.grants}
        try:
            rid = svc.roles.create(body.name, body.description, caps, grants)
        except RoleError as e:
            raise AdminError(400, "ROLE_INVALID", str(e)) from e
        core.audit(c.ip, "role_create", role_id=rid, name=body.name)
        return {"ok": True, "id": rid}

    @api.put("/roles/{rid}", summary="Modifier un rôle")
    async def role_update(request: Request, rid: int, body: RoleBody) -> dict[str, Any]:
        c = ctx(request)
        if svc.roles.get(rid) is None:
            raise AdminError(404, "NOT_FOUND", "Rôle introuvable.")
        caps, grants = set(body.caps), {(k, r) for k, r in body.grants}
        try:
            svc.roles.update(rid, body.name, body.description, caps, grants)
        except RoleError as e:
            raise AdminError(400, "ROLE_INVALID", str(e)) from e
        core.audit(c.ip, "role_update", role_id=rid, name=body.name, caps=sorted(caps),
                   grants=sorted("|".join(g) for g in grants))  # fmt: skip
        return {"ok": True}

    @api.delete("/roles/{rid}", summary="Supprimer un rôle qu'aucun jeton ne porte")
    async def role_delete(request: Request, rid: int) -> dict[str, Any]:
        c = ctx(request)
        if svc.roles.get(rid) is None:
            raise AdminError(404, "NOT_FOUND", "Rôle introuvable.")
        try:
            svc.roles.delete(rid)
        except RoleError as e:
            raise AdminError(400, "ROLE_INVALID", str(e)) from e
        core.audit(c.ip, "role_delete", role_id=rid)
        return {"ok": True}

    # -- jetons ------------------------------------------------------------------------------------
    @api.get("/tokens", summary="Jetons (sans hash) et leurs rôles")
    async def tokens(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.tokens()

    @api.get("/tokens/form", summary="Données du formulaire de création")
    async def token_new(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.token_form()

    @api.post("/tokens", summary="Créer un jeton : le secret n'est renvoyé qu'ici")
    async def token_create(request: Request, body: TokenBody) -> dict[str, Any]:
        c = ctx(request)
        try:
            spec = spec_from_payload(body.model_dump())
            tid, plain = svc.tokens.create(spec)
        except TokenError as e:
            raise AdminError(400, "TOKEN_INVALID", str(e)) from e
        core.audit(c.ip, "token_create", token_id=tid, name=spec.name)
        return core.token_secret(tid, plain)

    @api.get("/tokens/{tid}", summary="Données du formulaire de modification")
    async def token_get(request: Request, tid: str) -> dict[str, Any]:
        ctx(request)
        return core.token_form(tid)

    @api.put("/tokens/{tid}", summary="Modifier un jeton")
    async def token_update(request: Request, tid: str, body: TokenBody) -> dict[str, Any]:
        c = ctx(request)
        if svc.tokens.get(tid) is None:
            raise AdminError(404, "NOT_FOUND", "Jeton introuvable.")
        try:
            spec = spec_from_payload(body.model_dump())
            svc.tokens.update(tid, spec)
        except TokenError as e:
            raise AdminError(400, "TOKEN_INVALID", str(e)) from e
        core.audit(c.ip, "token_update", token_id=tid, name=spec.name)
        return {"ok": True}

    @api.post(
        "/tokens/{tid}/{action}",
        summary="revoke | suspend | reactivate | rotate (rotate renvoie le nouveau secret)",
    )
    async def token_action(request: Request, tid: str, action: str) -> dict[str, Any]:
        c = ctx(request)
        if action == "delete":  # suppression : DELETE /tokens/{tid}
            raise AdminError(404, "NOT_FOUND", "Action ou jeton inconnu.")
        return core.token_action(tid, action, c.ip)

    @api.delete("/tokens/{tid}", summary="Supprimer un jeton révoqué (E73)")
    async def token_delete(request: Request, tid: str) -> dict[str, Any]:
        c = ctx(request)
        return core.token_action(tid, "delete", c.ip)

    @api.get("/tokens/{tid}/preview", summary="Aperçu de visibilité, filtres et test d'un chemin")
    async def token_preview(request: Request, tid: str) -> dict[str, Any]:
        ctx(request)
        return await anyio.to_thread.run_sync(core.preview, tid, query(request))

    # -- audit ---------------------------------------------------------------------------------------
    @api.get("/audit", summary="Journal d'audit filtré et paginé")
    async def audit_list(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.audit_list(query(request))

    @api.get("/audit/export.csv", summary="Export CSV (mêmes filtres)", response_class=Response)
    async def audit_csv(request: Request) -> Response:
        c = ctx(request)
        text, n = core.audit_csv(query(request))
        core.audit(c.ip, "audit_export", rows=n)
        return Response(
            text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="kura-audit.csv"'},
        )

    @api.get("/audit/{entry_id}", summary="Une entrée de l'audit")
    async def audit_entry(request: Request, entry_id: int) -> dict[str, Any]:
        ctx(request)
        return core.audit_entry(entry_id)

    @api.get("/commits/{sha}", summary="Diff d'un commit (path : une note)")
    async def commit(request: Request, sha: str, path: str | None = None) -> dict[str, Any]:
        c = ctx(request)
        out = await anyio.to_thread.run_sync(core.commit, sha, path)
        core.audit(c.ip, "commit_view", sha=sha)
        return out

    # -- notes non classées, conflits ------------------------------------------------------------------
    @api.get("/unclassified", summary="Notes non classées, par dossier")
    async def unclassified(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.unclassified()

    @api.get("/conflicts", summary="Conflits signalés (status = open | resolved | dismissed | all)")
    async def conflicts(request: Request, status: str | None = None) -> dict[str, Any]:
        ctx(request)
        return core.conflicts(status)

    @api.patch("/conflicts/{cid}", summary="Changer le statut et la note admin d'un conflit")
    async def conflict_update(request: Request, cid: int, body: ConflictBody) -> dict[str, Any]:
        c = ctx(request)
        core.conflict_update(cid, body.status, body.admin_note, c.ip)
        return {"ok": True}

    # -- arborescence -------------------------------------------------------------------------------------
    @api.get("/folders", summary="Dossiers, catégories propres et effectives, incohérences")
    async def folders(request: Request) -> dict[str, Any]:
        ctx(request)
        return await anyio.to_thread.run_sync(core.folders_data)

    @api.put("/folders", summary="Catégories des dossiers (seules les clés envoyées changent)")
    async def folders_save(request: Request, body: FoldersBody) -> dict[str, Any]:
        c = ctx(request)
        try:
            n = svc.folders.set_many({k: (v or None) for k, v in body.values.items()})
        except CategoryError as e:
            raise AdminError(400, "CATEGORY_INVALID", str(e)) from e
        core.audit(c.ip, "folders_update", changes=n)
        return {"ok": True, "changes": n}

    # -- réglages ---------------------------------------------------------------------------------------------
    @api.get("/settings", summary="Réglages (onglet Réglages)")
    async def settings_get(request: Request) -> dict[str, Any]:
        ctx(request)
        return core.settings_data(request.scope)

    @api.put("/settings", summary="Enregistrer les réglages : tout ou rien (E74)")
    async def settings_put(request: Request, body: SettingsBody) -> dict[str, Any]:
        c = ctx(request)
        return core.save_settings(body.model_dump(exclude_none=True), request.scope, c.ip)

    @api.put("/settings/telegram", summary="Enregistrer les seuls réglages Telegram")
    async def telegram_put(request: Request, body: TelegramBody) -> dict[str, Any]:
        c = ctx(request)
        try:
            core.notifier.save(**telegram_args(body.model_dump()))
        except ValueError as e:
            raise AdminError(400, "SETTINGS_INVALID", f"Telegram : {e}") from e
        core.audit(c.ip, "telegram_update", enabled=body.enabled)
        return {"ok": True}

    @api.post("/settings/telegram/{action}", summary="test | report | forget, avec les réglages enregistrés")
    async def telegram_action(request: Request, action: str) -> dict[str, Any]:
        c = ctx(request)
        notifier = core.notifier
        if action not in ("test", "report", "forget"):
            raise AdminError(404, "NOT_FOUND", "Action inconnue.")
        try:
            if action == "test":
                await anyio.to_thread.run_sync(lambda: notifier.send("<b>Kura</b> : message de test ✅"))
            elif action == "report":
                await anyio.to_thread.run_sync(lambda: notifier.weekly_report(force=True))
            else:
                notifier.forget_token()
        except NotifyError as e:
            core.audit(c.ip, f"telegram_{action}", status="failed")
            raise AdminError(502, "TELEGRAM_FAILED", f"Telegram : {e}") from e
        core.audit(c.ip, f"telegram_{action}")
        return {"ok": True}

    @api.delete("/settings/sources/{name}", summary="Retirer une source ajoutée depuis l'admin (E75)")
    async def source_remove(request: Request, name: str) -> dict[str, Any]:
        c = ctx(request)
        core.source_remove(name, c.ip)
        return {"ok": True, "restart_needed": True}

    # -- compte --------------------------------------------------------------------------------------------------
    @api.get("/account", summary="Onglet Compte : TOTP et sessions")
    async def account(request: Request) -> dict[str, Any]:
        c = ctx(request)
        return {
            "totp_enabled": sec.totp_enabled(),
            "totp_pending": bool(c.session.pending_totp_secret),
            "sessions": sec.list_sessions(),
            "current": c.session.sid_hash,
        }

    @api.post("/account/password", summary="Changer le mot de passe (ferme toutes les sessions)")
    async def password(request: Request, body: PasswordBody) -> Response:
        c = ctx(request)
        if not await anyio.to_thread.run_sync(sec.verify_password, body.old):
            core.audit(c.ip, "password_change", "failed")
            raise AdminError(400, "PASSWORD_INVALID", "Ancien mot de passe incorrect.")
        if body.new != body.confirm:
            raise AdminError(400, "PASSWORD_MISMATCH", "Les deux saisies diffèrent.")
        try:
            await anyio.to_thread.run_sync(sec.set_password, body.new)
        except PasswordPolicyError as e:
            raise AdminError(400, "PASSWORD_POLICY", str(e)) from e
        core.audit(c.ip, "password_change")
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path=COOKIE_PATH)
        return resp

    @api.post("/account/totp/start", summary="Démarrer l'activation du TOTP : secret et QR code (SVG)")
    async def totp_start(request: Request) -> dict[str, Any]:
        c = ctx(request)
        secret = sec.new_totp_secret()
        sec.set_pending_totp(c.session.sid_hash, secret)
        qr = segno.make(sec.provisioning_uri(secret), error="m")
        return {"secret": secret, "svg": qr.svg_inline(scale=5, dark="#000", light="#fff")}

    @api.post("/account/totp/confirm", summary="Confirmer l'activation avec un code")
    async def totp_confirm(request: Request, body: CodeBody) -> dict[str, Any]:
        c = ctx(request)
        secret = c.session.pending_totp_secret
        if not secret or not sec.verify_totp(body.code, secret):
            core.audit(c.ip, "totp_enable", "failed")
            raise AdminError(400, "TOTP_INVALID", "Code TOTP invalide : recommencer l'activation.")
        sec.enable_totp(secret)
        sec.set_pending_totp(c.session.sid_hash, None)
        core.audit(c.ip, "totp_enable")
        return {"ok": True}

    @api.post("/account/totp/disable", summary="Désactiver le TOTP (mot de passe + code)")
    async def totp_disable(request: Request, body: TotpDisableBody) -> dict[str, Any]:
        c = ctx(request)
        ok = await anyio.to_thread.run_sync(sec.verify_password, body.password)
        if not ok or not sec.verify_totp(body.code):
            core.audit(c.ip, "totp_disable", "failed")
            raise AdminError(400, "TOTP_INVALID", "Mot de passe ou code invalide.")
        sec.disable_totp()
        core.audit(c.ip, "totp_disable")
        return {"ok": True}

    @api.delete("/account/sessions/{sid}", summary="Révoquer une session")
    async def session_revoke(request: Request, sid: str) -> dict[str, Any]:
        c = ctx(request)
        sec.destroy(sid)
        core.audit(c.ip, "session_revoke")
        return {"ok": True}

    # Toute autre route de l'API : 404 JSON (jamais la page du front).
    @api.api_route("/{rest:path}", methods=["GET", *WRITE_METHODS], include_in_schema=False)
    async def not_found(request: Request, rest: str) -> Response:
        early(request)
        return _error(404, "NOT_FOUND", "Route inconnue.")

    assert set(TOKEN_ACTIONS) == {"revoke", "suspend", "reactivate", "rotate", "delete"}
    return api


def _level(raw: int | str) -> int:
    s = str(raw)
    if not s.isdigit():
        raise CategoryError("niveau : 0 à 4")
    return int(s)
