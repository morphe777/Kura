"""Sécurité de l'admin : mot de passe argon2id, TOTP, lockout progressif, sessions serveur, CSRF.

- Un seul compte. Mot de passe ≥ 14 caractères, défini uniquement par la CLI (et changeable
  depuis l'admin avec l'ancien mot de passe).
- Lockout : 5 échecs consécutifs → 15 min par IP, doublé à chaque récidive.
- Session : identifiant aléatoire 32 octets, cookie signé HMAC, état en base (id haché),
  30 min d'inactivité, 8 h absolues, rotation au login.
- CSRF : jeton synchronisé (par session) ; avant login, jeton HMAC lié à un nonce en cookie.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from kura.config import AdminConfig
from kura.db import Database
from kura.util import iso, parse_iso, utcnow

SESSION_COOKIE = "kura_session"
LOGIN_NONCE_COOKIE = "kura_login_nonce"
_ph = PasswordHasher()  # paramètres par défaut de argon2-cffi (argon2id)


class PasswordPolicyError(ValueError):
    pass


def load_or_create_key(path: Path) -> bytes:
    """Clé de signature des sessions (volume de données, mode 600)."""
    path = Path(path)
    if path.exists():
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@dataclass
class Session:
    sid_hash: str
    csrf: str
    stage: str
    created_at: str
    ip: str | None
    pending_totp_secret: str | None


class AdminSecurity:
    def __init__(self, db: Database, cfg: AdminConfig, key: bytes) -> None:
        self.db = db
        self.cfg = cfg
        self.key = key

    # -- mot de passe -------------------------------------------------------------------
    def has_password(self) -> bool:
        return bool(self.db.scalar("SELECT password_hash FROM admin WHERE id=1"))

    def check_policy(self, password: str) -> None:
        if not isinstance(password, str) or len(password) < self.cfg.min_password_length:
            raise PasswordPolicyError(f"mot de passe trop court (minimum {self.cfg.min_password_length} caractères)")
        if len(password) > 1024:
            raise PasswordPolicyError("mot de passe trop long")

    def set_password(self, password: str) -> None:
        self.check_policy(password)
        self.db.execute(
            "UPDATE admin SET password_hash=?, password_changed_at=? WHERE id=1", (_ph.hash(password), iso())
        )
        self.db.execute("DELETE FROM admin_sessions")  # changement de mot de passe : sessions invalidées

    def verify_password(self, password: str) -> bool:
        stored = self.db.scalar("SELECT password_hash FROM admin WHERE id=1")
        if not stored:
            # Temps comparable : on hache quand même.
            _ph.hash(password or "x")
            return False
        try:
            _ph.verify(stored, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
        if _ph.check_needs_rehash(stored):
            self.db.execute("UPDATE admin SET password_hash=? WHERE id=1", (_ph.hash(password),))
        return True

    # -- TOTP ---------------------------------------------------------------------------
    def totp_enabled(self) -> bool:
        return bool(self.db.scalar("SELECT totp_enabled FROM admin WHERE id=1"))

    @staticmethod
    def new_totp_secret() -> str:
        return pyotp.random_base32()

    @staticmethod
    def provisioning_uri(secret: str) -> str:
        return pyotp.TOTP(secret).provisioning_uri(name="admin", issuer_name="Kura")

    def verify_totp(self, code: str, secret: str | None = None, *, consume: bool = True) -> bool:
        """Vérifie un code (fenêtre ±30 s) ; refuse la réutilisation d'un pas déjà consommé."""
        if secret is None:
            secret = self.db.scalar("SELECT totp_secret FROM admin WHERE id=1")
        code = (code or "").strip().replace(" ", "").replace("-", "")  # collé « 123-456 » (Strongbox)
        if not secret or not code.isdigit() or len(code) != 6:
            return False
        totp = pyotp.TOTP(secret)
        now = utcnow().timestamp()
        last = self.db.scalar("SELECT totp_last_step FROM admin WHERE id=1")
        for offset in (-1, 0, 1):
            step = int(now // 30) + offset
            if hmac.compare_digest(totp.at(step * 30), code):
                if last is not None and step <= int(last):
                    return False
                if consume:
                    self.db.execute("UPDATE admin SET totp_last_step=? WHERE id=1", (step,))
                return True
        return False

    def enable_totp(self, secret: str) -> None:
        self.db.execute("UPDATE admin SET totp_secret=?, totp_enabled=1 WHERE id=1", (secret,))

    def disable_totp(self) -> None:
        self.db.execute("UPDATE admin SET totp_secret=NULL, totp_enabled=0, totp_last_step=NULL WHERE id=1")

    # -- lockout --------------------------------------------------------------------------
    def lockout_until(self, ip: str) -> dt.datetime | None:
        rows = self.db.fetchall(
            "SELECT ts, success FROM login_attempts WHERE ip=? ORDER BY id DESC LIMIT 500", (ip or "?",)
        )
        fails: list[str] = []
        for r in rows:
            if r["success"]:
                break
            fails.append(r["ts"])
        n, t = len(fails), self.cfg.lockout_threshold
        if n < t:
            return None
        k = n // t
        trigger = parse_iso(fails[n - k * t])  # k*t-ième échec (ordre chronologique)
        if trigger is None:
            return None
        until = trigger + dt.timedelta(minutes=self.cfg.lockout_minutes * (2 ** (k - 1)))
        return until if until > utcnow() else None

    def record_attempt(self, ip: str, success: bool) -> bool:
        """Enregistre une tentative. Renvoie True si cet échec déclenche un lockout."""
        self.db.execute(
            "INSERT INTO login_attempts (ip, ts, success) VALUES (?, ?, ?)", (ip or "?", iso(), int(success))
        )
        return not success and self.lockout_until(ip) is not None

    # -- sessions -------------------------------------------------------------------------
    def _sign(self, raw: str) -> str:
        return _b64(hmac.new(self.key, raw.encode(), hashlib.sha256).digest()[:16])

    def _cookie_to_hash(self, cookie: str | None) -> str | None:
        if not cookie or "." not in cookie or len(cookie) > 200:
            return None
        raw, sig = cookie.rsplit(".", 1)
        if not hmac.compare_digest(self._sign(raw), sig):
            return None
        return hashlib.sha256(raw.encode()).hexdigest()

    def create_session(self, ip: str | None, user_agent: str | None, stage: str = "ok") -> str:
        raw = _b64(secrets.token_bytes(32))
        now = iso()
        self.db.execute(
            "INSERT INTO admin_sessions (id, created_at, last_seen_at, ip, user_agent, csrf_token, stage) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                hashlib.sha256(raw.encode()).hexdigest(),
                now,
                now,
                ip,
                (user_agent or "")[:200],
                _b64(secrets.token_bytes(32)),
                stage,
            ),
        )
        return f"{raw}.{self._sign(raw)}"

    def get_session(self, cookie: str | None, *, touch: bool = True) -> Session | None:
        h = self._cookie_to_hash(cookie)
        if h is None:
            return None
        row = self.db.fetchone("SELECT * FROM admin_sessions WHERE id=?", (h,))
        if row is None:
            return None
        now = utcnow()
        created, seen = parse_iso(row["created_at"]), parse_iso(row["last_seen_at"])
        if (
            created is None
            or seen is None
            or now - seen > dt.timedelta(minutes=self.cfg.session_idle_minutes)
            or now - created > dt.timedelta(hours=self.cfg.session_absolute_hours)
        ):
            self.db.execute("DELETE FROM admin_sessions WHERE id=?", (h,))
            return None
        if touch:
            self.db.execute("UPDATE admin_sessions SET last_seen_at=? WHERE id=?", (iso(now), h))
        return Session(h, row["csrf_token"], row["stage"], row["created_at"], row["ip"], row["pending_totp_secret"])

    def destroy(self, sid_hash: str) -> None:
        self.db.execute("DELETE FROM admin_sessions WHERE id=?", (sid_hash,))

    def set_pending_totp(self, sid_hash: str, secret: str | None) -> None:
        self.db.execute("UPDATE admin_sessions SET pending_totp_secret=? WHERE id=?", (secret, sid_hash))

    def list_sessions(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.fetchall(
                "SELECT id, created_at, last_seen_at, ip, user_agent, stage FROM admin_sessions "
                "ORDER BY last_seen_at DESC"
            )
        ]

    # -- CSRF avant login (double soumission signée) -----------------------------------------
    def login_nonce(self) -> str:
        return _b64(secrets.token_bytes(24))

    def login_csrf(self, nonce: str) -> str:
        return _b64(hmac.new(self.key, b"login:" + nonce.encode(), hashlib.sha256).digest())

    def check_login_csrf(self, nonce: str | None, token: str | None) -> bool:
        if not nonce or not token:
            return False
        return hmac.compare_digest(self.login_csrf(nonce), token)
