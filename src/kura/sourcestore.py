"""Sources ajoutées depuis l'administration (E75).

Une source déclarée dans l'admin est un **sous-dossier direct** du dossier des sources
(``storage.sources_dir``, ``/mnt/sources`` dans le conteneur, monté une fois pour toutes en lecture
seule dans le compose). Elle est toujours **en lecture seule** (aucun dépôt git à prévoir) et prise
en compte **au prochain démarrage** : la liste lue au démarrage est celle des sources servies.

Stockage : clé ``admin_sources`` de la table ``settings`` (liste de dictionnaires).
Les sources de ``config.toml`` (``[[sources]]``) gardent la priorité : un nom déjà pris est refusé.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from kura.config import _SOURCE_NAME, Settings, SourceConfig
from kura.db import Database
from kura.paths import PRIMARY_SOURCE

KEY = "admin_sources"
DESCRIPTION_MAX = 200
log = logging.getLogger("kura.sources")


class SourceError(ValueError):
    pass


def candidates(root: Path) -> list[str]:
    """Sous-dossiers directs, visibles (pas de nom en « . »), du dossier des sources."""
    try:
        return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


class SourceStore:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.root = Path(settings.storage.sources_dir)

    def list(self) -> list[dict[str, Any]]:
        raw = self.db.get_setting(KEY, [])
        return [dict(x) for x in raw] if isinstance(raw, list) else []

    def configs(self) -> list[SourceConfig]:
        """Sources de l'admin à servir au démarrage : valides, dossier présent, nom libre."""
        taken = {s.name for s in self.settings.sources} | {PRIMARY_SOURCE}
        out: list[SourceConfig] = []
        for s in self.list():
            try:
                cfg = SourceConfig(
                    name=s["name"],
                    path=self.root / s["folder"],
                    description=s.get("description", ""),
                    default_sensitivity=s.get("default_category") or None,
                )
            except (KeyError, ValueError) as e:
                log.warning("admin_source_invalid", extra={"source": str(s.get("name")), "reason": str(e)[:200]})
                continue
            if cfg.name in taken or not cfg.path.is_dir():
                log.warning("admin_source_skipped", extra={"source": cfg.name, "path": str(cfg.path)})
                continue
            taken.add(cfg.name)
            out.append(cfg)
        return out

    def free_folders(self) -> list[str]:
        """Sous-dossiers du dossier des sources pas encore déclarés comme source."""
        used = {s["folder"] for s in self.list()}
        return [f for f in candidates(self.root) if f not in used]

    def validate_new(
        self, *, name: str, folder: str, description: str, default_category: str, categories: frozenset[str]
    ) -> dict[str, Any]:
        """Contrôle une nouvelle source (SourceError sinon) et renvoie l'entrée à enregistrer."""
        name, folder, description = name.strip(), folder.strip(), description.strip()
        default_category = default_category.strip().lower()
        if not re.match(_SOURCE_NAME, name):
            raise SourceError(
                "nom de source : 2 à 32 caractères, minuscules, chiffres, - et _ (commence par une lettre)"
            )
        used = {PRIMARY_SOURCE} | {s.name for s in self.settings.sources} | {s["name"] for s in self.list()}
        if name in used:
            raise SourceError(f"le nom « {name} » est déjà pris")
        if folder not in candidates(self.root):
            raise SourceError(f"dossier inconnu dans {self.root} : {folder}")
        if folder not in self.free_folders():
            raise SourceError(f"le dossier « {folder} » est déjà une source")
        if len(description) > DESCRIPTION_MAX:
            raise SourceError(f"description : {DESCRIPTION_MAX} caractères au plus")
        if default_category and default_category not in {c.lower() for c in categories}:
            raise SourceError(f"catégorie inconnue : {default_category}")
        return {"name": name, "folder": folder, "description": description, "default_category": default_category}

    def add(self, entry: dict[str, Any]) -> None:
        self.db.set_setting(KEY, [*self.list(), entry])

    def remove(self, name: str) -> bool:
        rest = [s for s in self.list() if s["name"] != name]
        if len(rest) == len(self.list()):
            return False
        self.db.set_setting(KEY, rest)
        return True
