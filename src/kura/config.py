"""Configuration de Kura.

Sources, par priorité décroissante :
1. arguments explicites (tests) ;
2. variables d'environnement ``KURA_<SECTION>__<CLE>`` (ex. ``KURA_VAULT__PATH``) ;
3. fichier TOML désigné par ``KURA_CONFIG`` (défaut ``/config/config.toml``) ;
4. valeurs par défaut ci-dessous (celles de docs/specs/06).

Aucun secret ne transite par la configuration : le mot de passe admin, le secret TOTP et
les jetons vivent dans la base SQLite ; les clés TLS sont des fichiers montés en lecture seule.
"""

from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from kura.paths import BAD_NAME_RE, validate_rel
from kura.policy import DOMAINS

DEFAULT_CONFIG_PATH = "/config/config.toml"

# Exclusions globales imposées (docs/specs/01, règle non négociable). Elles s'appliquent toujours,
# même si la configuration ou l'admin fournit une autre liste : celle-ci ne peut qu'en ajouter.
BUILTIN_EXCLUDES: tuple[str, ...] = (
    ".obsidian/**",
    ".trash/**",
    ".git/**",
    "Templates/**",
    "Excalidraw/**",
    "**/.*",
)


def _check_cidrs(values: list[str]) -> list[str]:
    for v in values:
        ipaddress.ip_network(v, strict=False)
    return values


class VaultConfig(BaseModel):
    path: Path = Path("/vault")
    inbox_dir: str = "0. Inbox-Agents"
    # Guide des agents (get_guide) : ``guide_path``, sinon ``guide_file`` à la racine (repli, E79).
    guide_path: str = "9. System/_Agents.md"
    guide_file: str = "_Agents.md"
    # Nom du vault dans Obsidian (champ obsidian_uri des réponses, E86) ; vide = pas de lien.
    obsidian_name: str = Field(default="", max_length=200)
    exclude: list[str] = Field(default_factory=lambda: list(BUILTIN_EXCLUDES))
    # Archives (E89) : hors de search_notes, cherchées par search_archives. Mêmes globs que ``exclude``.
    archive_dirs: list[str] = Field(default_factory=lambda: ["4. Archives/**"])
    watch: bool = False
    rescan_seconds: int = Field(default=60, ge=5)


class ProjectsConfig(BaseModel):
    """Projets créés par ``create_project`` (E84)."""

    root: str = "1. Projects"
    templates_dir: str = "9. System/Templates"
    # Domaines acceptés : dossiers de ``root`` ET valeurs du champ ``domain`` (une seule liste, E88).
    domains: list[str] = Field(default_factory=lambda: list(DOMAINS))

    @field_validator("root", "templates_dir")
    @classmethod
    def _check_dir(cls, v: str) -> str:
        return validate_rel(v.rstrip("/"))

    @field_validator("domains")
    @classmethod
    def _check_domains(cls, v: list[str]) -> list[str]:
        for d in v:
            if not d.strip() or d != d.strip() or d.startswith(".") or len(d) > 100 or BAD_NAME_RE.search(d):
                raise ValueError(f"projects.domains : nom de dossier invalide : {d!r}")
        if len({d.casefold() for d in v}) != len(v):
            raise ValueError("projects.domains : doublon")
        return v


# Noms de source : minuscules, chiffres, - et _ (2 à 32 caractères). « vault » = vault principal.
_SOURCE_NAME = r"^[a-z][a-z0-9_-]{1,31}$"
# Forme d'une catégorie ; son existence dans le catalogue (en base, E50) n'est pas vérifiée ici.
_CATEGORY = r"^[a-z][a-z0-9-]{1,31}$"


class SourceConfig(BaseModel):
    """Source annexe (dossier de la machine monté dans le conteneur), adressée ``nom:chemin``.

    Lecture seule par défaut. En écriture, un dépôt git dédié (``git_dir``) est exigé : chaque
    écriture est commitée, comme pour le vault. ``default_sensitivity`` (lecture seule
    uniquement) classe les notes sans ``sensitivity`` — sinon elles restent invisibles."""

    name: str = Field(pattern=_SOURCE_NAME)
    path: Path
    description: str = Field(default="", max_length=200)
    writable: bool = False
    git_dir: Path | None = None
    inbox_dir: str = "0. Inbox-Agents"
    exclude: list[str] = Field(default_factory=list)
    default_sensitivity: str | None = None

    @model_validator(mode="after")
    def _check(self) -> SourceConfig:
        if self.name == "vault":
            raise ValueError("source : le nom « vault » est réservé au vault principal")
        if self.default_sensitivity is not None:
            if not re.match(_CATEGORY, self.default_sensitivity):
                raise ValueError(f"source {self.name} : default_sensitivity invalide")
            if self.writable:
                raise ValueError(f"source {self.name} : default_sensitivity réservé aux sources en lecture seule")
        return self


class GitConfig(BaseModel):
    enabled: bool = True
    git_dir: Path = Path("/git")
    sweep_minutes: int = Field(default=60, ge=1)
    sweep_author: str = "mehdi <mehdi@kura.local>"
    committer: str = "kura <kura@localhost>"
    timeout_seconds: int = 60


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"  # noqa: S104 - dans le conteneur ; la restriction LAN = publication Docker + pf
    # Deux portes distinctes : MCP (agents) et administration. /admin n'existe pas sur le port MCP,
    # /mcp n'existe pas sur le port admin : le filtrage réseau (Docker, pf, RP) se fait par port.
    port: int = Field(default=8443, ge=1, le=65535)
    admin_port: int = Field(default=8444, ge=1, le=65535)
    # Ports vus par les clients. Derrière un reverse proxy HTTPS : 443 (défaut : port réel).
    public_port: int | None = Field(default=None, ge=1, le=65535)
    admin_public_port: int | None = Field(default=None, ge=1, le=65535)
    # Noms (et IP) acceptés dans Host/Origin. admin_hostnames vide = mêmes noms que public_hostnames.
    public_hostnames: list[str] = Field(default_factory=lambda: ["kura.lan", "198.51.100.8"])
    admin_hostnames: list[str] = Field(default_factory=list)
    # Certificat fourni (PKI, mkcert…). Absents = certificat AUTO-SIGNÉ géré par Kura dans
    # <data_dir>/tls, régénéré automatiquement avant expiration.
    tls_cert: Path | None = None
    tls_key: Path | None = None
    trust_source_ip: bool = False
    agent_allowed_cidrs: list[str] = Field(default_factory=lambda: ["198.51.100.0/24"])
    admin_allowed_cidrs: list[str] = Field(default_factory=lambda: ["198.51.100.0/24"])
    # Proxys de confiance (E76) : X-Forwarded-For n'est lu que pour une connexion venant d'eux.
    trusted_proxies: list[str] = Field(default_factory=list)
    max_request_bytes: int = 1_000_000

    _v_agent = field_validator("agent_allowed_cidrs", "admin_allowed_cidrs", "trusted_proxies")(_check_cidrs)

    @model_validator(mode="after")
    def _check_ports_and_tls(self) -> ServerConfig:
        if self.port == self.admin_port:
            raise ValueError("server.port et server.admin_port doivent être différents")
        if (self.tls_cert is None) != (self.tls_key is None):
            raise ValueError("tls_cert et tls_key : les deux, ou aucun (certificat auto-signé)")
        return self

    def hostnames(self, admin: bool = False) -> list[str]:
        return (self.admin_hostnames or self.public_hostnames) if admin else self.public_hostnames

    def _ports(self, admin: bool) -> list[int]:
        real = self.admin_port if admin else self.port
        public = self.admin_public_port if admin else self.public_port
        return sorted({real, public or real})

    def allowed_hosts(self, admin: bool = False) -> list[str]:
        """Valeurs acceptées pour l'en-tête Host (sans port, et avec port réel ou public)."""
        hosts: list[str] = []
        for h in self.hostnames(admin):
            hh = f"[{h}]" if ":" in h else h
            hosts += [hh, *(f"{hh}:{p}" for p in self._ports(admin))]
        return hosts

    def allowed_origins(self, admin: bool = False) -> list[str]:
        origins: list[str] = []
        for h in self.hostnames(admin):
            hh = f"[{h}]" if ":" in h else h
            for p in self._ports(admin):
                origins.append(f"https://{hh}" if p == 443 else f"https://{hh}:{p}")
        return origins

    def public_url(self, path: str = "", admin: bool = False) -> str:
        """URL vue par les clients (premier nom, port public)."""
        names = self.hostnames(admin)
        h = names[0] if names else "localhost"
        hh = f"[{h}]" if ":" in h else h
        p = (self.admin_public_port or self.admin_port) if admin else (self.public_port or self.port)
        return f"https://{hh}{'' if p == 443 else f':{p}'}{path}"

    def self_signed_names(self) -> list[str]:
        """SAN du certificat auto-signé : tous les noms publics + accès local."""
        out: list[str] = []
        for h in [*self.public_hostnames, *self.admin_hostnames, "localhost", "127.0.0.1"]:
            if h not in out:
                out.append(h)
        return out


class StorageConfig(BaseModel):
    data_dir: Path = Path("/data")
    backup_dir: Path = Path("/backups")
    # Dossier parent des sources ajoutées depuis l'admin (E75), monté en lecture seule.
    sources_dir: Path = Path("/mnt/sources")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kura.db"


class LimitsConfig(BaseModel):
    rate_per_min: int = Field(default=60, ge=1)
    rate_per_day: int = Field(default=2000, ge=1)
    bytes_per_hour: int = Field(default=5_000_000, ge=1)
    breaker_notes: int = Field(default=150, ge=1)
    breaker_window_min: int = Field(default=15, ge=1)
    audit_retention_days: int = Field(default=365, ge=30)
    search_max_results: int = 20
    snippet_max_chars: int = 300
    list_max: int = 100
    read_max_bytes: int = 200_000
    search_snippet_weight: float = 0.2


class AdminConfig(BaseModel):
    session_idle_minutes: int = 30
    session_absolute_hours: int = 8
    lockout_threshold: int = 5
    lockout_minutes: int = 15
    min_password_length: int = 14


class BackupConfig(BaseModel):
    enabled: bool = True
    time: str = "03:00"  # heure locale du conteneur (variable TZ)
    keep_days: int = 14
    # Clés publiques age (« age1… »). Sans clé, aucune sauvegarde n'est écrite en clair
    # sauf si allow_unencrypted = true (choix explicite, cf. docs/ECARTS.md).
    age_recipients: list[str] = Field(default_factory=list)
    allow_unencrypted: bool = False
    include_config: bool = True


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KURA_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    vault: VaultConfig = Field(default_factory=VaultConfig)
    projects: ProjectsConfig = Field(default_factory=ProjectsConfig)
    git: GitConfig = Field(default_factory=GitConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    admin: AdminConfig = Field(default_factory=AdminConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    sources: list[SourceConfig] = Field(default_factory=list)
    config_file: Path | None = None

    @model_validator(mode="after")
    def _check_sources(self) -> Settings:
        names = [s.name for s in self.sources]
        if len(names) != len(set(names)):
            raise ValueError("sources : noms en double")
        gits = [Path(self.git.git_dir)]
        for src in self.sources:
            if src.writable and self.git.enabled:
                if src.git_dir is None:
                    raise ValueError(f"source {src.name} : writable = true exige git_dir")
                if Path(src.git_dir) in gits:
                    raise ValueError(f"source {src.name} : git_dir déjà utilisé")
                gits.append(Path(src.git_dir))
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        toml_path = os.environ.get("KURA_CONFIG", DEFAULT_CONFIG_PATH)
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        if toml_path and Path(toml_path).is_file():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_path))
        return tuple(sources)

    def effective_excludes(self, extra: list[str] | None = None, source: str | None = None) -> tuple[str, ...]:
        """Exclusions intégrées + configurées (+ ajoutées par l'admin), sans doublon.
        Avec ``source`` : celles de la source annexe en plus."""
        out: list[str] = []
        own = next((s.exclude for s in self.sources if s.name == source), [])
        for p in (*BUILTIN_EXCLUDES, *self.vault.exclude, *own, *(extra or [])):
            if p and p not in out:
                out.append(p)
        return tuple(out)


def load_settings(**overrides: Any) -> Settings:
    s = Settings(**overrides)
    cfg = os.environ.get("KURA_CONFIG", DEFAULT_CONFIG_PATH)
    if cfg and Path(cfg).is_file():
        s.config_file = Path(cfg)
    return s
