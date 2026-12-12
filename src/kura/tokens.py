"""Gestion des jetons en base (création, rotation, révocation, suspension, édition)."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from kura import auth
from kura.db import Database
from kura.paths import PRIMARY_SOURCE, SOURCE_NAME_RE, InvalidPath, split_source, validate_rel
from kura.util import iso, new_id, parse_iso

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}$")


class TokenError(ValueError):
    pass


@dataclass
class TokenSpec:
    name: str
    agent: str
    llm: str = ""
    description: str = ""
    # Rôles du jeton (E61) : ses droits sont l'union de ces rôles.
    roles: list[int] = field(default_factory=list)
    path_allow: list[str] = field(default_factory=list)
    path_deny: list[str] = field(default_factory=list)
    projects_allow: list[str] | None = None
    allowed_cidrs: list[str] = field(default_factory=list)
    expires_at: str | None = None
    rate_per_min: int | None = None
    rate_per_day: int | None = None
    bytes_per_hour: int | None = None
    breaker_notes: int | None = None
    breaker_window_min: int | None = None
    sources: list[str] = field(default_factory=lambda: [PRIMARY_SOURCE])

    def validate(self, known_roles: frozenset[int] | None = None) -> None:
        """``known_roles`` = identifiants des rôles existants (``None`` : non vérifié)."""
        if not NAME_RE.match(self.name or ""):
            raise TokenError("nom invalide (lettres, chiffres, . _ @ + -, 64 max)")
        if not self.agent or len(self.agent) > 64:
            raise TokenError("agent requis (64 caractères max)")
        if len(self.llm) > 64 or len(self.description) > 500:
            raise TokenError("llm ou description trop long")
        self.roles = sorted(set(self.roles))
        if known_roles is not None and any(r not in known_roles for r in self.roles):
            raise TokenError("rôle inconnu")
        if not self.sources or not all(isinstance(x, str) and SOURCE_NAME_RE.match(x) for x in self.sources):
            raise TokenError("au moins une source, noms valides")
        self.sources = sorted(set(self.sources))
        for g in [*self.path_allow, *self.path_deny]:
            try:
                split_source(g)
            except InvalidPath as e:
                raise TokenError(f"glob invalide (préfixe de source) : {g!r}") from e
            if len(g) > 512 or "\x00" in g or "\\" in g or ".." in g.split("/"):
                raise TokenError(f"glob invalide : {g!r}")
            core = g.replace("**", "x").replace("*", "x").replace("?", "x").rstrip("/")
            if core:
                try:
                    validate_rel(core)
                except InvalidPath as e:
                    raise TokenError(f"glob invalide : {g!r}") from e
        for c in self.allowed_cidrs:
            try:
                ipaddress.ip_network(c, strict=False)
            except ValueError as e:
                raise TokenError(f"CIDR invalide : {c!r}") from e
        if self.expires_at:
            d = parse_iso(self.expires_at)
            if d is None:
                raise TokenError("date d'expiration invalide")
            self.expires_at = iso(d)
        for k in ("rate_per_min", "rate_per_day", "bytes_per_hour", "breaker_notes", "breaker_window_min"):
            v = getattr(self, k)
            if v is not None and (not isinstance(v, int) or v <= 0):
                raise TokenError(f"{k} doit être un entier > 0")


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if row is None else dict(row)


class TokenStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def _roles(self) -> frozenset[int]:
        return frozenset(int(r[0]) for r in self.db.fetchall("SELECT id FROM roles"))

    def _check_classifier(self, roles: list[int]) -> None:
        """E70 : un jeton qui a Classement ne porte aucun autre droit que la Lecture (jeton dédié)."""
        if not roles:
            return
        marks = ",".join("?" for _ in roles)
        caps: set[str] = set()
        for (raw,) in self.db.fetchall(f"SELECT caps FROM roles WHERE id IN ({marks})", roles):  # noqa: S608
            caps |= set(json.loads(raw or "[]"))
        if "classify" not in caps:
            return
        other = self.db.scalar(
            f"SELECT COUNT(*) FROM role_rights WHERE role_id IN ({marks}) AND \"right\" <> 'read'",  # noqa: S608
            roles,
        )
        if other or caps - {"classify"}:
            raise TokenError("jeton Classement : aucun autre droit que la Lecture (jeton dédié au classifier)")

    @staticmethod
    def _set_roles(conn: Any, token_id: str, roles: list[int]) -> None:
        conn.execute("DELETE FROM token_roles WHERE token_id=?", (token_id,))
        conn.executemany("INSERT INTO token_roles (token_id, role_id) VALUES (?,?)", [(token_id, r) for r in roles])

    def _params(self, spec: TokenSpec) -> dict[str, Any]:
        return {
            "name": spec.name,
            "agent": spec.agent,
            "llm": spec.llm,
            "description": spec.description,
            "path_allow": json.dumps(spec.path_allow, ensure_ascii=False),
            "path_deny": json.dumps(spec.path_deny, ensure_ascii=False),
            "projects_allow": None if spec.projects_allow is None else json.dumps(spec.projects_allow),
            "allowed_cidrs": json.dumps(spec.allowed_cidrs),
            "expires_at": spec.expires_at,
            "rate_per_min": spec.rate_per_min,
            "rate_per_day": spec.rate_per_day,
            "bytes_per_hour": spec.bytes_per_hour,
            "breaker_notes": spec.breaker_notes,
            "breaker_window_min": spec.breaker_window_min,
            "sources": json.dumps(sorted(set(spec.sources))),
        }

    def create(self, spec: TokenSpec) -> tuple[str, str]:
        """Crée un jeton. Renvoie (id, jeton en clair) — le clair n'est jamais stocké."""
        spec.validate(self._roles())
        self._check_classifier(spec.roles)
        plain, h, prefix = auth.generate_token()
        tid = new_id()
        p = self._params(spec) | {"id": tid, "token_hash": h, "token_prefix": prefix, "created_at": iso()}
        try:
            with self.db.tx() as conn:
                conn.execute(
                    "INSERT INTO tokens (id, name, agent, llm, description, token_hash, token_prefix, "
                    "path_allow, path_deny, projects_allow, allowed_cidrs, "
                    "rate_per_min, rate_per_day, bytes_per_hour, breaker_notes, breaker_window_min, created_at, "
                    "expires_at, sources) VALUES (:id, :name, :agent, :llm, :description, :token_hash, "
                    ":token_prefix, :path_allow, :path_deny, :projects_allow, "
                    ":allowed_cidrs, :rate_per_min, :rate_per_day, :bytes_per_hour, :breaker_notes, "
                    ":breaker_window_min, :created_at, :expires_at, :sources)",
                    p,
                )
                self._set_roles(conn, tid, spec.roles)
        except sqlite3.IntegrityError as e:
            raise TokenError("un jeton porte déjà ce nom") from e
        return tid, plain

    def update(self, token_id: str, spec: TokenSpec) -> None:
        spec.validate(self._roles())
        self._check_classifier(spec.roles)
        p = self._params(spec) | {"id": token_id}
        try:
            with self.db.tx() as conn:
                cur = conn.execute(
                    "UPDATE tokens SET name=:name, agent=:agent, llm=:llm, description=:description, "
                    "path_allow=:path_allow, path_deny=:path_deny, projects_allow=:projects_allow, "
                    "allowed_cidrs=:allowed_cidrs, expires_at=:expires_at, rate_per_min=:rate_per_min, "
                    "rate_per_day=:rate_per_day, bytes_per_hour=:bytes_per_hour, breaker_notes=:breaker_notes, "
                    "breaker_window_min=:breaker_window_min, sources=:sources WHERE id=:id AND status <> 'revoked'",
                    p,
                )
                if cur.rowcount != 1:
                    raise TokenError("jeton introuvable ou révoqué")
                self._set_roles(conn, token_id, spec.roles)
        except sqlite3.IntegrityError as e:
            raise TokenError("un jeton porte déjà ce nom") from e

    def rotate(self, token_id: str) -> str:
        """Nouveau secret, même id et scopes ; l'ancien est invalide immédiatement."""
        plain, h, prefix = auth.generate_token()
        cur = self.db.execute(
            "UPDATE tokens SET token_hash=?, token_prefix=? WHERE id=? AND status <> 'revoked'", (h, prefix, token_id)
        )
        if cur.rowcount != 1:
            raise TokenError("jeton introuvable ou révoqué")
        return plain

    def revoke(self, token_id: str) -> None:
        self.db.execute(
            "UPDATE tokens SET status='revoked', status_reason='admin', revoked_at=? WHERE id=? AND status<>'revoked'",
            (iso(), token_id),
        )

    def delete(self, token_id: str) -> None:
        """E73 : supprime un jeton RÉVOQUÉ (et ses liens aux rôles). L'audit garde ses lignes et son nom."""
        cur = self.db.execute("DELETE FROM tokens WHERE id=? AND status='revoked'", (token_id,))
        if cur.rowcount != 1:
            raise TokenError("seul un jeton révoqué peut être supprimé")

    def suspend(self, token_id: str, reason: str = "admin") -> bool:
        cur = self.db.execute(
            "UPDATE tokens SET status='suspended', status_reason=? WHERE id=? AND status='active'", (reason, token_id)
        )
        return cur.rowcount == 1

    def reactivate(self, token_id: str) -> bool:
        cur = self.db.execute(
            "UPDATE tokens SET status='active', status_reason=NULL WHERE id=? AND status='suspended'", (token_id,)
        )
        return cur.rowcount == 1

    def get(self, token_id: str) -> dict[str, Any] | None:
        return _row_dict(self.db.fetchone("SELECT * FROM tokens WHERE id=?", (token_id,)))

    def by_name(self, name: str) -> dict[str, Any] | None:
        return _row_dict(self.db.fetchone("SELECT * FROM tokens WHERE name=?", (name,)))

    def by_hash(self, token_hash: str) -> dict[str, Any] | None:
        return _row_dict(self.db.fetchone("SELECT * FROM tokens WHERE token_hash=?", (token_hash,)))

    def list(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.fetchall("SELECT * FROM tokens ORDER BY status, name")]

    def touch(self, token_id: str, ip: str | None) -> None:
        """Met à jour last_used_at / last_ip (au plus une écriture toutes les 5 s)."""
        now = iso()
        cutoff = iso(dt.datetime.now(dt.UTC) - dt.timedelta(seconds=5))
        self.db.execute(
            "UPDATE tokens SET last_used_at=?, last_ip=? WHERE id=? AND "
            "(last_used_at IS NULL OR last_used_at < ? OR COALESCE(last_ip,'') <> COALESCE(?,''))",
            (now, ip, token_id, cutoff, ip),
        )

    def spec_from_row(self, row: dict[str, Any]) -> TokenSpec:
        def jl(v: Any) -> list[str]:
            return list(json.loads(v)) if v else []

        return TokenSpec(
            name=row["name"],
            agent=row["agent"],
            llm=row["llm"] or "",
            description=row["description"] or "",
            roles=[
                int(r[0]) for r in self.db.fetchall("SELECT role_id FROM token_roles WHERE token_id=?", (row["id"],))
            ],
            path_allow=jl(row["path_allow"]),
            path_deny=jl(row["path_deny"]),
            projects_allow=None if row["projects_allow"] is None else jl(row["projects_allow"]),
            allowed_cidrs=jl(row["allowed_cidrs"]),
            expires_at=row["expires_at"],
            rate_per_min=row["rate_per_min"],
            rate_per_day=row["rate_per_day"],
            bytes_per_hour=row["bytes_per_hour"],
            breaker_notes=row["breaker_notes"],
            breaker_window_min=row["breaker_window_min"],
            sources=jl(row.get("sources")) or [PRIMARY_SOURCE],
        )
