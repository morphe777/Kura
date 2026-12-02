from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.vaultgen import build_vault, init_git


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    """Aucun test ne lit une vraie config : KURA_CONFIG pointe vers un fichier absent."""
    for k in list(os.environ):
        if k.startswith("KURA_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KURA_CONFIG", str(tmp_path / "no-config.toml"))


@dataclass
class Env:
    root: Path
    vault: Path
    git_dir: Path
    data: Path
    backups: Path
    files: dict[str, str]


@pytest.fixture
def env(tmp_path) -> Env:
    vault = tmp_path / "vault"
    files = build_vault(vault, tmp_path / "outside")
    git_dir = tmp_path / "history.git"
    init_git(git_dir, vault)
    return Env(tmp_path, vault, git_dir, tmp_path / "data", tmp_path / "backups", files)


def make_settings(env: Env, **over):
    from kura.config import load_settings

    base = {
        "vault": {"path": env.vault},
        "git": {"git_dir": env.git_dir},
        "storage": {"data_dir": env.data, "backup_dir": env.backups},
        "server": {
            "public_hostnames": ["kura.test", "127.0.0.1"],
            "port": 8443,
            "agent_allowed_cidrs": ["127.0.0.0/8"],
            "admin_allowed_cidrs": ["127.0.0.0/8"],
        },
    }
    for k, v in over.items():
        if isinstance(v, list):  # ex. sources = [{...}, ...]
            base[k] = v
        else:
            base.setdefault(k, {}).update(v)
    return load_settings(**base)
