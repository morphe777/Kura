"""Authentification des agents : jetons bearer opaques (spec 02 « Authentification »).

- Format : ``kura_`` + 43 caractères base64url (32 octets de ``secrets.token_bytes``).
- Stockage : SHA-256 hex uniquement ; comparaison en temps constant.
- Transport : uniquement ``Authorization: Bearer <jeton>`` ; jamais en query string.
- Vérification à chaque requête (pas de cache) ; le principal est posé dans un ``contextvar``.

Module sans I/O (la base est lue par :mod:`kura.tokens`), typé ``mypy --strict``.
"""

from __future__ import annotations

import base64
import contextvars
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qsl

from kura.policy import Scope, classifier_grants

TOKEN_PREFIX: Final = "kura_"  # noqa: S105 - préfixe public, pas un secret
TOKEN_BYTES: Final = 32
TOKEN_RE: Final = re.compile(r"^kura_[A-Za-z0-9_-]{43}$")
DISPLAY_PREFIX_LEN: Final = 8
_QUERY_TOKEN_KEYS: Final = frozenset(
    {"access_token", "token", "api_key", "apikey", "key", "auth", "authorization", "bearer"}
)


def generate_token() -> tuple[str, str, str]:
    """(jeton en clair — affiché une seule fois, hash SHA-256 hex, préfixe affichable)."""
    raw = secrets.token_bytes(TOKEN_BYTES)
    body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    plain = TOKEN_PREFIX + body
    return plain, hash_token(plain), body[:DISPLAY_PREFIX_LEN]


def hash_token(plain: str) -> str:
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def parse_authorization(header: str | None) -> str | None:
    """Extrait le jeton d'un en-tête ``Authorization: Bearer …`` (schéma insensible à la casse).
    Tout autre schéma ou format → None."""
    if not header:
        return None
    parts = header.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    if not TOKEN_RE.match(token):
        return None
    return token


def query_has_token(query_string: bytes | str) -> bool:
    """Vrai si la query string semble porter un jeton (valeur ``kura_…`` ou clé d'authentification)."""
    qs = query_string.decode("latin-1") if isinstance(query_string, bytes) else query_string
    if not qs:
        return False
    if "kura_" in qs.lower():
        return True
    try:
        pairs = parse_qsl(qs, keep_blank_values=True)
    except ValueError:
        return False
    return any("kura_" in v or k.lower() in _QUERY_TOKEN_KEYS for k, v in pairs)


def ip_in_cidrs(ip: str | None, cidrs: Iterable[str]) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for c in cidrs:
        try:
            if addr in ipaddress.ip_network(c, strict=False):
                return True
        except ValueError:
            continue
    return False


def forwarded_ip(peer: str | None, forwarded_for: str | None, trusted: Iterable[str]) -> str | None:
    """IP client retenue (E76). ``X-Forwarded-For`` n'est lu que si la connexion vient d'un proxy de
    confiance (``trusted``) ; on remonte la liste depuis la droite (entrées ajoutées par nos proxys)
    et on garde la première adresse qui n'est pas un proxy de confiance. Entrée illisible : on garde
    ``peer`` (le proxy), jamais une valeur que le client aurait pu choisir."""
    trusted = tuple(trusted)
    if not forwarded_for or not trusted or not ip_in_cidrs(peer, trusted):
        return peer
    hops = [h.strip() for h in forwarded_for.split(",")][-16:]
    for hop in reversed(hops):
        try:
            ip = str(ipaddress.ip_address(hop))
        except ValueError:
            return peer
        if not ip_in_cidrs(ip, trusted):
            return ip
    return peer


@dataclass(frozen=True)
class Limits:
    rate_per_min: int
    rate_per_day: int
    bytes_per_hour: int
    breaker_notes: int
    breaker_window_min: int


@dataclass(frozen=True)
class Principal:
    token_id: str
    name: str
    agent: str
    llm: str
    scope: Scope
    limits: Limits
    allowed_cidrs: tuple[str, ...]
    expires_at: str | None
    ip: str | None


@dataclass(frozen=True)
class AuthOutcome:
    principal: Principal | None
    reason: str  # détail pour l'audit uniquement (jamais renvoyé au client)


def _json_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return []
        value = loaded
    if isinstance(value, list):
        return [str(x) for x in value]
    return []


def _opt_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return default


def _parse_ts(value: object) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    v = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        d = dt.datetime.fromisoformat(v)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.UTC)


def evaluate(
    row: Mapping[str, object] | None,
    presented_hash: str,
    *,
    now: dt.datetime,
    ip: str | None,
    trust_source_ip: bool,
    default_limits: Limits,
    excludes: tuple[str, ...],
    grants: frozenset[tuple[str, str]] = frozenset(),
    caps: frozenset[str] = frozenset(),
    catalog: frozenset[str] = frozenset(),
    replaced: tuple[tuple[str, str], ...] = (),
    hidden: frozenset[str] = frozenset(),
    hidden_dirs: tuple[str, ...] = (),
) -> AuthOutcome:
    """Décide si la ligne ``tokens`` trouvée pour ``presented_hash`` authentifie la requête.

    ``grants`` / ``caps`` : union des rôles du jeton (E61) ; ``catalog`` : clés des catégories (E60).
    ``hidden`` / ``hidden_dirs`` : catégories jamais exposées aux IA et leurs dossiers (E94) : aucun droit
    n'y est accordé, même par un rôle ou la capacité Classement."""
    if row is None:
        # Comparaison factice pour un temps comparable au cas « jeton connu ».
        hmac.compare_digest(presented_hash, "0" * 64)
        return AuthOutcome(None, "unknown_token")
    stored = str(row.get("token_hash") or "")
    if not hmac.compare_digest(stored, presented_hash):
        return AuthOutcome(None, "hash_mismatch")
    status = row.get("status")
    if status == "revoked":
        return AuthOutcome(None, "revoked")
    if status == "suspended":
        return AuthOutcome(None, "suspended")
    if status != "active":
        return AuthOutcome(None, "invalid_status")
    expires = _parse_ts(row.get("expires_at"))
    if row.get("expires_at") and expires is None:
        return AuthOutcome(None, "invalid_expiry")
    if expires is not None and expires <= now:
        return AuthOutcome(None, "expired")
    cidrs = tuple(_json_list(row.get("allowed_cidrs")))
    if trust_source_ip and cidrs and not ip_in_cidrs(ip, cidrs):
        return AuthOutcome(None, "ip_not_allowed")
    pa_raw = row.get("projects_allow")
    projects_allow = None if pa_raw is None else frozenset(_json_list(pa_raw))
    scope = Scope(
        grants=frozenset(g for g in classifier_grants(grants, caps, catalog) if g[0] not in hidden),
        caps=caps,
        catalog=catalog,
        replaced=replaced,
        hidden=hidden,
        hidden_dirs=hidden_dirs,
        path_allow=tuple(_json_list(row.get("path_allow"))),
        path_deny=tuple(_json_list(row.get("path_deny"))),
        projects_allow=projects_allow,
        exclude=excludes,
        sources=frozenset(_json_list(row.get("sources", '["vault"]'))),
    )
    limits = Limits(
        rate_per_min=_opt_int(row.get("rate_per_min"), default_limits.rate_per_min),
        rate_per_day=_opt_int(row.get("rate_per_day"), default_limits.rate_per_day),
        bytes_per_hour=_opt_int(row.get("bytes_per_hour"), default_limits.bytes_per_hour),
        breaker_notes=_opt_int(row.get("breaker_notes"), default_limits.breaker_notes),
        breaker_window_min=_opt_int(row.get("breaker_window_min"), default_limits.breaker_window_min),
    )
    principal = Principal(
        token_id=str(row.get("id")),
        name=str(row.get("name")),
        agent=str(row.get("agent") or ""),
        llm=str(row.get("llm") or ""),
        scope=scope,
        limits=limits,
        allowed_cidrs=cidrs,
        expires_at=str(row.get("expires_at")) if row.get("expires_at") else None,
        ip=ip,
    )
    return AuthOutcome(principal, "ok")


current_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar("kura_principal", default=None)
