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
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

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
    guide_file: str = "_Agents.md"
    exclude: list[str] = Field(default_factory=lambda: list(BUILTIN_EXCLUDES))
    watch: bool = False
    rescan_seconds: int = Field(default=60, ge=5)


class GitConfig(BaseModel):
    enabled: bool = True
    git_dir: Path = Path("/git")
    sweep_minutes: int = Field(default=60, ge=1)
    sweep_author: str = "mehdi <mehdi@kura.local>"
    committer: str = "kura <kura@localhost>"
    timeout_seconds: int = 60


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"  # noqa: S104 - dans le conteneur ; la restriction LAN = publication Docker + pf
    port: int = 8443
    # Port vu par les clients. Derrière un reverse proxy HTTPS : 443 (défaut : port).
    public_port: int | None = Field(default=None, ge=1, le=65535)
    public_hostnames: list[str] = Field(default_factory=lambda: ["kura.lan", "198.51.100.8"])
    tls_cert: Path = Path("/config/tls/server.pem")
    tls_key: Path = Path("/config/tls/server-key.pem")
    trust_source_ip: bool = False
    agent_allowed_cidrs: list[str] = Field(default_factory=lambda: ["198.51.100.0/24"])
    admin_allowed_cidrs: list[str] = Field(default_factory=lambda: ["198.51.100.0/24"])
    max_request_bytes: int = 1_000_000

    _v_agent = field_validator("agent_allowed_cidrs", "admin_allowed_cidrs")(_check_cidrs)

    def _ports(self) -> list[int]:
        return sorted({self.port, self.public_port or self.port})

    def allowed_hosts(self) -> list[str]:
        """Valeurs acceptées pour l'en-tête Host (sans port, et avec port interne ou public)."""
        hosts: list[str] = []
        for h in self.public_hostnames:
            hh = f"[{h}]" if ":" in h else h
            hosts += [hh, *(f"{hh}:{p}" for p in self._ports())]
        return hosts

    def allowed_origins(self) -> list[str]:
        origins: list[str] = []
        for h in self.public_hostnames:
            hh = f"[{h}]" if ":" in h else h
            for p in self._ports():
                origins.append(f"https://{hh}" if p == 443 else f"https://{hh}:{p}")
        return origins

    def public_url(self, path: str = "") -> str:
        """URL vue par les clients (premier nom public, port public)."""
        h = self.public_hostnames[0] if self.public_hostnames else "localhost"
        hh = f"[{h}]" if ":" in h else h
        p = self.public_port or self.port
        return f"https://{hh}{'' if p == 443 else f':{p}'}{path}"


class StorageConfig(BaseModel):
    data_dir: Path = Path("/data")
    backup_dir: Path = Path("/backups")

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
    git: GitConfig = Field(default_factory=GitConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    admin: AdminConfig = Field(default_factory=AdminConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    config_file: Path | None = None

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

    def effective_excludes(self, extra: list[str] | None = None) -> tuple[str, ...]:
        """Exclusions intégrées + configurées (+ ajoutées par l'admin), sans doublon."""
        out: list[str] = []
        for p in (*BUILTIN_EXCLUDES, *self.vault.exclude, *(extra or [])):
            if p and p not in out:
                out.append(p)
        return tuple(out)


def load_settings(**overrides: Any) -> Settings:
    s = Settings(**overrides)
    cfg = os.environ.get("KURA_CONFIG", DEFAULT_CONFIG_PATH)
    if cfg and Path(cfg).is_file():
        s.config_file = Path(cfg)
    return s
