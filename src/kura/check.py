"""``kura check`` : vérifie config, droits fichiers, accès vault, git, base, cert TLS (docs/specs/05)."""

from __future__ import annotations

import datetime as dt
import os
import ssl
import stat
from dataclasses import dataclass
from pathlib import Path

from kura import paths
from kura.config import Settings
from kura.db import Database, latest_version
from kura.gitwriter import GitWriter
from kura.tlsutil import cert_info

OK, WARN, FAIL = "OK", "WARN", "FAIL"


@dataclass
class Finding:
    level: str
    name: str
    detail: str

    def line(self) -> str:
        return f"[{self.level:<4}] {self.name} : {self.detail}"


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def check_tls(settings: Settings) -> list[Finding]:
    from kura.tlsmanager import RENEW_BEFORE_DAYS, TlsManager

    out: list[Finding] = []
    mgr = TlsManager(settings)
    cert, key = mgr.cert, mgr.key
    if mgr.auto:
        if not cert.is_file():
            return [Finding(OK, "tls", "auto-signé : sera généré au démarrage de kura serve")]
        reason = mgr.needs_renewal()
        detail = f"auto-signé ({cert}), renouvelé automatiquement {RENEW_BEFORE_DAYS} j avant expiration"
        out.append(Finding(OK, "tls", detail + (f" — régénération au prochain passage : {reason}" if reason else "")))
    if not cert.is_file() or not key.is_file():
        return [Finding(FAIL, "tls", f"certificat ou clé introuvable ({cert}, {key})")]
    try:
        info = cert_info(cert)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
    except Exception as e:
        return [Finding(FAIL, "tls", f"certificat/clé illisibles ou non appariés ({type(e).__name__})")]
    not_after = dt.datetime.fromisoformat(str(info["not_after"]))
    left = not_after - dt.datetime.now(dt.UTC)
    if mgr.auto:
        pass  # expiration et SAN gérés par le renouvellement automatique
    elif info["expired"]:
        out.append(Finding(FAIL, "tls", f"certificat expiré le {not_after:%Y-%m-%d}"))
    elif left < dt.timedelta(days=30):
        out.append(Finding(WARN, "tls", f"certificat expire dans {left.days} j"))
    else:
        out.append(Finding(OK, "tls", f"valide jusqu'au {not_after:%Y-%m-%d}"))
    san = {str(s).lower() for s in info["san"]}  # type: ignore[union-attr]
    missing = [h for h in settings.server.public_hostnames if h.lower() not in san]
    behind_proxy = settings.server.public_port not in (None, settings.server.port)
    if missing and not behind_proxy and not mgr.auto:  # derrière un RP, le certificat ne couvre que l'adresse interne
        out.append(Finding(WARN, "tls", f"noms absents du SAN : {', '.join(missing)}"))
    if _mode(key) & 0o077:
        out.append(Finding(WARN, "tls", f"clé privée lisible par d'autres (mode {_mode(key):o})"))
    return out


def check_vault(settings: Settings) -> list[Finding]:
    root = Path(settings.vault.path)
    if not root.is_dir():
        return [Finding(FAIL, "vault", f"{root} introuvable")]
    try:
        n = sum(1 for _ in zip(range(10_000), root.rglob("*.md"), strict=False))
    except OSError as e:
        return [Finding(FAIL, "vault", f"illisible ({type(e).__name__})")]
    out = [Finding(OK, "vault", f"{root} lisible ({n}{'+' if n >= 10_000 else ''} notes .md)")]
    if not os.access(root, os.W_OK):
        out.append(Finding(FAIL, "vault", "non inscriptible (écritures d'agents impossibles)"))
    try:
        paths.validate_rel(settings.vault.inbox_dir)
    except paths.InvalidPath as e:
        out.append(Finding(FAIL, "inbox", f"inbox_dir invalide : {e.reason}"))
    return out


def check_sources(settings: Settings) -> list[Finding]:
    out: list[Finding] = []
    for src in settings.sources:
        root = Path(src.path)
        tag = f"source {src.name}"
        if not root.is_dir():
            out.append(Finding(FAIL, tag, f"{root} introuvable (montage manquant ?)"))
            continue
        mode = "read-write" if src.writable else "read-only"
        out.append(Finding(OK, tag, f"{root} lisible ({mode})"))
        if src.writable and not os.access(root, os.W_OK):
            out.append(Finding(FAIL, tag, "writable = true mais dossier non inscriptible"))
        if not src.writable and os.access(root, os.W_OK):
            out.append(Finding(WARN, tag, "lecture seule côté Kura : monter le dossier en :ro dans le compose"))
        if src.writable and settings.git.enabled and src.git_dir is not None:
            gw = GitWriter(
                settings.git,
                src.path,
                settings.storage.data_dir / f"git-{src.name}.lock",
                None,
                None,
                source=src.name,
                git_dir=src.git_dir,
            )
            ok, detail = gw.check()
            out.append(Finding(OK if ok else FAIL, tag, f"git {src.git_dir} : {detail}"))
    return out


def check_storage(settings: Settings) -> list[Finding]:
    out: list[Finding] = []
    data = Path(settings.storage.data_dir)
    if not data.is_dir() or not os.access(data, os.W_OK):
        return [Finding(FAIL, "data", f"{data} absent ou non inscriptible")]
    db_path = settings.storage.db_path
    if not db_path.exists():
        out.append(Finding(WARN, "db", "base absente (créée au premier démarrage)"))
    else:
        db = Database(db_path)
        try:
            integ = db.scalar("PRAGMA integrity_check")
            ver = db.schema_version()
            ntok = db.scalar("SELECT COUNT(*) FROM tokens WHERE status='active'") if ver else 0
            has_pw = bool(db.scalar("SELECT password_hash FROM admin WHERE id=1")) if ver else False
        finally:
            db.close()
        out.append(Finding(OK if integ == "ok" else FAIL, "db", f"intégrité {integ}, schéma v{ver}/{latest_version()}"))
        if ver < latest_version():
            out.append(Finding(WARN, "db", "migrations en attente (appliquées au démarrage)"))
        out.append(Finding(OK, "tokens", f"{ntok} jeton(s) actif(s)"))
        out.append(
            Finding(
                OK if has_pw else WARN,
                "admin",
                "mot de passe défini" if has_pw else "aucun mot de passe : kura admin set-password",
            )
        )
        for p in data.glob("kura.db*"):
            if _mode(p) & 0o077:
                out.append(Finding(WARN, "db", f"{p.name} lisible par d'autres (mode {_mode(p):o})"))
    key = data / "session.key"
    if key.exists() and _mode(key) & 0o077:
        out.append(Finding(FAIL, "session.key", f"mode {_mode(key):o} (attendu 600)"))
    backup = Path(settings.storage.backup_dir)
    if settings.backup.enabled:
        if not backup.is_dir() or not os.access(backup, os.W_OK):
            out.append(Finding(WARN, "backup", f"{backup} absent ou non inscriptible"))
        if not settings.backup.age_recipients:
            level = WARN if settings.backup.allow_unencrypted else FAIL
            out.append(
                Finding(
                    level,
                    "backup",
                    "aucun destinataire age : sauvegardes "
                    + ("en CLAIR" if settings.backup.allow_unencrypted else "refusées"),
                )
            )
    return out


def check_config(settings: Settings) -> list[Finding]:
    out: list[Finding] = []
    if settings.config_file is None:
        out.append(Finding(WARN, "config", "aucun config.toml chargé (valeurs par défaut + KURA_*)"))
    else:
        cf = settings.config_file
        out.append(Finding(OK, "config", str(cf)))
        if _mode(cf) & 0o022:
            out.append(Finding(WARN, "config", f"{cf.name} modifiable par d'autres (mode {_mode(cf):o})"))
    s = settings.server
    if not s.trust_source_ip:
        out.append(Finding(OK, "réseau", "trust_source_ip=false : contrôles IP applicatifs désactivés (pf sur l'hôte)"))
    else:
        out.append(Finding(WARN, "réseau", "trust_source_ip=true : vérifier que l'IP client est fiable (cf. 02)"))
    if not s.public_hostnames:
        out.append(Finding(FAIL, "réseau", "public_hostnames vide"))
    return out


def check_git(settings: Settings) -> list[Finding]:
    if not settings.git.enabled:
        return [Finding(WARN, "git", "désactivé (aucun historique)")]
    gw = GitWriter(settings.git, settings.vault.path, settings.storage.data_dir / "git.lock", None, None)
    ok, detail = gw.check()
    if not ok:
        return [Finding(FAIL, "git", detail)]
    last = gw.last_commit()
    out = [Finding(OK, "git", f"{settings.git.git_dir} ({'dernier commit ' + last['sha'][:10] if last else 'vide'})")]
    if detail != "ok":
        out.append(Finding(WARN, "git", detail))
    return out


def run_checks(settings: Settings) -> list[Finding]:
    out: list[Finding] = []
    for fn in (check_config, check_tls, check_vault, check_sources, check_storage, check_git):
        try:
            out += fn(settings)
        except Exception as e:  # un contrôle cassé ne masque pas les autres
            out.append(Finding(FAIL, fn.__name__.removeprefix("check_"), f"erreur {type(e).__name__}"))
    return out
