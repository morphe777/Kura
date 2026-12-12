"""Serveur des tests e2e du front (web/e2e, Playwright) : vrai `kura serve` sur un vault de FIXTURE.

    uv run python -m tests.e2e_server <dossier-temporaire> <port-mcp> <port-admin>

Recrée le dossier à chaque lancement (jamais un vrai vault), pose le mot de passe admin par la CLI,
puis remplace le processus par `kura serve`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests.vaultgen import build_vault, init_git

PASSWORD = "e2e horse battery staple"


def main(argv: list[str]) -> None:
    root, mcp_port, admin_port = Path(argv[0]).resolve(), int(argv[1]), int(argv[2])
    if root.exists():
        shutil.rmtree(root)
    vault = root / "vault"
    build_vault(vault, root / "outside")
    init_git(root / "history.git", vault)
    (root / "sources" / "docs-tech").mkdir(parents=True)
    (root / "sources" / "docs-tech" / "lisez-moi.md").write_text("# Docs\n\nSource de test.\n", encoding="utf-8")
    cfg = root / "config.toml"
    cfg.write_text(
        f"""
[vault]
path = "{vault}"
[git]
git_dir = "{root / "history.git"}"
[server]
host = "127.0.0.1"
port = {mcp_port}
admin_port = {admin_port}
public_hostnames = ["127.0.0.1"]
[storage]
data_dir = "{root / "data"}"
backup_dir = "{root / "backups"}"
sources_dir = "{root / "sources"}"
""",
        encoding="utf-8",
    )
    env = {**os.environ, "KURA_CONFIG": str(cfg)}
    kura = [sys.executable, "-c", "import sys; from kura.cli import main; sys.exit(main(sys.argv[1:]))"]
    subprocess.run([*kura, "admin", "set-password", "--stdin"], input=PASSWORD + "\n", text=True, env=env, check=True)
    os.execve(sys.executable, [*kura, "serve"], env)


if __name__ == "__main__":
    main(sys.argv[1:])
