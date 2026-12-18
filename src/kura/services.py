"""Assemblage des services (une instance par application) et paramètres effectifs.

Paramètres effectifs = ``config.toml``/``KURA_*`` surchargés par la table ``settings`` (éditée
depuis l'admin, écran Paramètres). Les exclusions intégrées restent toujours actives.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from kura.alerts import Alerts
from kura.audit import Audit
from kura.auth import Limits
from kura.breaker import READ_WEIGHT, CircuitBreaker
from kura.categories import CategoryStore, FolderStore
from kura.config import Settings
from kura.db import Database
from kura.gitwriter import GitWriter
from kura.indexer import Indexer
from kura.paths import PRIMARY_SOURCE, InvalidPath, dir_excluded, validate_rel
from kura.policy import PROTECTED_FIELDS
from kura.ratelimit import RateLimiter
from kura.roles import RoleStore
from kura.sourcestore import SourceStore
from kura.tokens import TokenStore
from kura.util import parse_iso, utcnow
from kura.vault import Sources, Vault

# Surveillance des lectures (E98) : seuils par jeton, 0 = coupé.
WATCH = ("watch_notes_day", "watch_notes_week", "watch_folders_hour", "watch_categories_hour")
# Clés éditables depuis l'admin (écran Paramètres).
EDITABLE_SETTINGS = (
    "extra_excludes",
    "archive_dirs",
    "inbox_dir",
    "rate_per_min",
    "rate_per_day",
    "bytes_per_hour",
    "breaker_notes",
    "breaker_window_min",
    "agent_allowed_cidrs",
    "admin_allowed_cidrs",
    "audit_retention_days",
    "inbox_alert_threshold",
    "protected_fields",
    "auto_frontmatter",
    "ip_controls",
    "trusted_proxies",
    "rescan_seconds",
    "obsidian_name",
    "guide_path",
    "projects_root",
    "templates_dir",
    *WATCH,
)

PATH_SETTINGS = {
    "guide_path": "guide des agents",
    "projects_root": "dossier des projets",
    "templates_dir": "dossier des modèles",
}
DEFAULT_INBOX_ALERT = 20
READS = ("read_note", "get_template")  # outils qui renvoient une note entière (coupe-circuit)
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")  # notes en attente dans l'Inbox des agents avant alerte (E56)


RESCAN_MIN, RESCAN_MAX = 5, 3600  # fréquence du scan de l'index réglable dans l'admin (E78)


class Runtime:
    """Vue des paramètres effectifs, rechargée après chaque modification admin."""

    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self._lock = threading.Lock()
        self._over: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        with self._lock:
            self._over = {k: v for k, v in self.db.all_settings().items() if k in EDITABLE_SETTINGS}

    def get(self, key: str, default: Any) -> Any:
        return self._over.get(key, default)

    def excludes(self, source: str | None = None) -> tuple[str, ...]:
        return self.settings.effective_excludes(list(self.get("extra_excludes", [])), source)

    def archive_dirs(self) -> tuple[str, ...]:
        """Globs des archives (E89) : réglage de l'admin, sinon ``[vault] archive_dirs``."""
        return tuple(str(x) for x in self.get("archive_dirs", self.settings.vault.archive_dirs))

    def obsidian_name(self) -> str:
        """Nom du vault dans Obsidian (E86, E91) ; vide = pas de lien ``obsidian://``."""
        return str(self.get("obsidian_name", self.settings.vault.obsidian_name))

    def guide_path(self) -> str:
        return str(self.get("guide_path", self.settings.vault.guide_path))

    def projects_root(self) -> str:
        return str(self.get("projects_root", self.settings.projects.root))

    def templates_dir(self) -> str:
        return str(self.get("templates_dir", self.settings.projects.templates_dir))

    def inbox_dir(self) -> str:
        return str(self.get("inbox_dir", self.settings.vault.inbox_dir))

    def default_limits(self) -> Limits:
        lim = self.settings.limits
        return Limits(
            rate_per_min=int(self.get("rate_per_min", lim.rate_per_min)),
            rate_per_day=int(self.get("rate_per_day", lim.rate_per_day)),
            bytes_per_hour=int(self.get("bytes_per_hour", lim.bytes_per_hour)),
            breaker_notes=int(self.get("breaker_notes", lim.breaker_notes)),
            breaker_window_min=int(self.get("breaker_window_min", lim.breaker_window_min)),
        )

    def agent_cidrs(self) -> list[str]:
        return list(self.get("agent_allowed_cidrs", self.settings.server.agent_allowed_cidrs))

    def admin_cidrs(self) -> list[str]:
        return list(self.get("admin_allowed_cidrs", self.settings.server.admin_allowed_cidrs))

    def audit_retention_days(self) -> int:
        return int(self.get("audit_retention_days", self.settings.limits.audit_retention_days))

    def protected_fields(self) -> tuple[str, ...]:
        """Champs du front matter protégés EN PLUS du noyau fixe (E62), réglés dans l'administration."""
        return tuple(str(x) for x in self.get("protected_fields", []))

    def auto_frontmatter(self) -> bool:
        """Ajout automatique du front matter (E70) : désactivé par défaut."""
        return bool(self.get("auto_frontmatter", False))

    def rescan_seconds(self) -> int:
        """Fréquence du scan de l'index (E78) : réglage de l'admin, sinon ``[vault] rescan_seconds``."""
        return int(self.get("rescan_seconds", self.settings.vault.rescan_seconds))

    def watch_thresholds(self) -> dict[str, int]:
        """Seuils de surveillance des lectures (E98) ; 0 = surveillance coupée (défaut)."""
        return {k: int(self.get(k, 0)) for k in WATCH}

    def inbox_alert_threshold(self) -> int:
        return int(self.get("inbox_alert_threshold", DEFAULT_INBOX_ALERT))

    @property
    def trust_source_ip(self) -> bool:
        """Contrôles IP applicatifs actifs (E76) : réglage de l'admin, sinon ``trust_source_ip`` de
        ``config.toml``. Lu en base à chaque appel : ``kura admin network-off`` agit sans redémarrage."""
        return bool(self.db.get_setting("ip_controls", self.settings.server.trust_source_ip))

    def trusted_proxies(self) -> list[str]:
        return list(self.get("trusted_proxies", self.settings.server.trusted_proxies))

    def validate_and_save(self, values: dict[str, Any]) -> None:
        """Valide puis enregistre des surcharges (lève ValueError)."""
        clean: dict[str, Any] = {}
        for k, v in values.items():
            if k not in EDITABLE_SETTINGS:
                raise ValueError(f"paramètre inconnu : {k}")
            if k == "inbox_dir":
                try:
                    rel = validate_rel(v)
                except InvalidPath as e:
                    raise ValueError("INBOX_DIR invalide") from e
                if dir_excluded(rel, self.excludes()):
                    raise ValueError("INBOX_DIR est exclu")
                clean[k] = rel
            elif k == "obsidian_name":
                if not isinstance(v, str) or len(v.strip()) > 200 or not v.strip().isprintable():
                    raise ValueError("nom du vault Obsidian : une ligne, 200 caractères au plus")
                clean[k] = v.strip()
            elif k in ("guide_path", "projects_root", "templates_dir"):
                label = PATH_SETTINGS[k]
                try:
                    # Guide vide : repli sur ``guide_file``, à la racine (E79).
                    rel = validate_rel(v.strip().rstrip("/"), allow_empty=k == "guide_path")
                except InvalidPath as e:
                    raise ValueError(f"{label} : chemin invalide ({e.reason})") from e
                if k == "guide_path" and rel and not rel.endswith(".md"):
                    raise ValueError(f"{label} : une note .md est attendue")
                clean[k] = rel
            elif k in ("extra_excludes", "archive_dirs"):
                if not isinstance(v, list) or not all(isinstance(x, str) and 0 < len(x) <= 256 for x in v):
                    raise ValueError("exclusions ou dossiers d'archives invalides")
                clean[k] = v
            elif k == "protected_fields":
                if not isinstance(v, list) or not all(isinstance(x, str) and FIELD_RE.match(x) for x in v):
                    raise ValueError("champs protégés : un nom de champ par ligne (lettres, chiffres, _ et -)")
                clean[k] = sorted(set(v) - PROTECTED_FIELDS)
            elif k in ("auto_frontmatter", "ip_controls"):
                if not isinstance(v, bool):
                    raise ValueError(f"{k} : booléen attendu")
                clean[k] = v
            elif k in ("agent_allowed_cidrs", "admin_allowed_cidrs", "trusted_proxies"):
                if not isinstance(v, list):
                    raise ValueError("liste de CIDR attendue")
                for c in v:
                    try:
                        ipaddress.ip_network(c, strict=False)
                    except ValueError as e:
                        raise ValueError(f"CIDR invalide : {c}") from e
                clean[k] = v
            elif k in WATCH:
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    raise ValueError(f"{k} doit être un entier ≥ 0 (0 = coupé)")
                clean[k] = v
            else:
                if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                    raise ValueError(f"{k} doit être un entier > 0")
                if k == "audit_retention_days" and v < 30:
                    raise ValueError("rétention minimale : 30 jours")
                if k == "rescan_seconds" and not RESCAN_MIN <= v <= RESCAN_MAX:
                    raise ValueError(f"scan de l'index : entre {RESCAN_MIN} et {RESCAN_MAX} secondes")
                clean[k] = v
        for k, v in clean.items():
            self.db.set_setting(k, v)
        self.reload()


class FullReads:
    """Notes lues EN ENTIER par chaque jeton, dans quelle version du corps (E98). Remplacer tout le corps
    (``edit_note(content=…)``) l'exige : un agent qui n'a lu qu'une section ne peut pas écraser le reste.
    En mémoire (un redémarrage oblige seulement à relire), bornée aux ``MAX`` dernières lectures."""

    MAX = 20_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: OrderedDict[tuple[str, str], str] = OrderedDict()

    def remember(self, token_id: str, path: str, body_etag: str) -> None:
        with self._lock:
            self._seen[(token_id, path)] = body_etag
            self._seen.move_to_end((token_id, path))
            while len(self._seen) > self.MAX:
                self._seen.popitem(last=False)

    def knows(self, token_id: str, path: str, body_etag: str) -> bool:
        with self._lock:
            return self._seen.get((token_id, path)) == body_etag


@dataclass
class Services:
    settings: Settings
    db: Database
    runtime: Runtime
    alerts: Alerts
    audit: Audit
    vault: Sources
    indexer: Indexer
    git: GitWriter  # dépôt du vault principal
    tokens: TokenStore
    limiter: RateLimiter
    breaker: CircuitBreaker
    categories: CategoryStore
    folders: FolderStore
    roles: RoleStore
    source_store: SourceStore
    gits: dict[str, GitWriter] = field(default_factory=dict)  # tous les dépôts, par source
    started_at: float = field(default_factory=time.time)
    http_limiter: RateLimiter = field(default_factory=RateLimiter)
    full_reads: FullReads = field(default_factory=FullReads)

    def access(self, token_id: str) -> dict[str, Any]:
        """Arguments de droits pour :func:`kura.auth.evaluate` : union des rôles + catalogue (E60, E61)."""
        grants, caps = self.roles.access(token_id)
        return {
            "grants": grants,
            "caps": caps,
            "catalog": self.categories.keys(),
            "replaced": self.categories.replacements(),
            "hidden": self.categories.hidden_keys(),
            "hidden_dirs": self.folders.hidden_dirs(),
        }

    def git_for(self, path: str) -> GitWriter:
        """Dépôt git de la source d'un chemin canonique (le principal par défaut)."""
        return self.gits.get(self.vault.of(path).name, self.git)

    def warm_counters(self) -> None:
        """Reconstruit débit / quotas / coupe-circuit depuis l'audit (redémarrage)."""
        now = utcnow()
        for t in self.tokens.list():
            if t["status"] != "active":
                continue
            rows = self.audit.recent_mcp(t["id"], now - dt.timedelta(days=1))
            req, byts, events = [], [], []
            window = (t["breaker_window_min"] or self.runtime.default_limits().breaker_window_min) * 60
            for r in rows:
                d = parse_iso(r["ts"])
                if d is None:
                    continue
                ts = d.timestamp()
                req.append(ts)
                if ts > now.timestamp() - 3600:
                    byts.append((ts, int(r["bytes_out"] or 0)))
                if ts > now.timestamp() - window and r["status"] == "ok":
                    w = READ_WEIGHT if r["tool_or_action"] in READS else self.breaker.snippet_weight
                    if r["tool_or_action"] in (*READS, "search_notes", "search_archives"):
                        events += [(ts, p, w) for p in r["notes"]]
            self.limiter.warm(t["id"], req, byts)
            self.breaker.warm(t["id"], events)


def build_services(settings: Settings) -> Services:
    db = Database(settings.storage.db_path)
    db.migrate(backup_dir=settings.storage.data_dir)
    runtime = Runtime(settings, db)
    alerts = Alerts(db)
    audit = Audit(db)
    primary = Vault(
        settings.vault.path,
        excludes=runtime.excludes,
        inbox_dir=runtime.inbox_dir,
        guide_file=settings.vault.guide_file,
        guide_path=runtime.guide_path,
    )
    vaults = [primary]
    git = GitWriter(settings.git, settings.vault.path, settings.storage.data_dir / "git.lock", db, alerts)
    gits = {PRIMARY_SOURCE: git}
    source_store = SourceStore(db, settings)
    for src in [*settings.sources, *source_store.configs()]:
        vaults.append(
            Vault(
                src.path,
                excludes=lambda name=src.name: runtime.excludes(name),
                inbox_dir=lambda d=src.inbox_dir: d,
                name=src.name,
                writable=src.writable,
                default_sensitivity=src.default_sensitivity,
                description=src.description,
            )
        )
        if src.writable:
            gits[src.name] = GitWriter(
                settings.git,
                src.path,
                settings.storage.data_dir / f"git-{src.name}.lock",
                db,
                alerts,
                source=src.name,
                git_dir=src.git_dir,
            )
    vault = Sources(vaults)
    indexer = Indexer(db, vault, alerts)
    categories = CategoryStore(db)
    categories.normalize_names()
    return Services(
        settings=settings,
        db=db,
        runtime=runtime,
        alerts=alerts,
        audit=audit,
        vault=vault,
        indexer=indexer,
        git=git,
        gits=gits,
        tokens=TokenStore(db),
        limiter=RateLimiter(),
        breaker=CircuitBreaker(snippet_weight=settings.limits.search_snippet_weight),
        categories=categories,
        folders=FolderStore(db, categories),
        roles=RoleStore(db, categories),
        source_store=source_store,
    )
