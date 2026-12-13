# Kura (蔵)

Secure MCP gateway, and the **only** way AI agents reach a personal Obsidian vault. It also has a web admin interface.
Goal #1: stop an agent from exfiltrating data (deny by default, quotas, circuit breaker, audit).

- Install (Docker Desktop + Portainer, blocking T-FS test): `deploy/README.md`.
- REST API and admin API: `docs/API.md`.
- Release history: `CHANGELOG.md`.

## Development

```sh
uv sync                 # Python 3.12, dependencies locked by uv.lock
make test               # ruff + mypy --strict (policy, paths, auth) + pytest + coverage thresholds
make test-container     # builds the kura:dev image and runs the container tests
make web                # builds the admin front (web/) into src/kura/admin/web/
uv run kura dev-cert --out /tmp/kura-tls --host localhost   # SELF-SIGNED certificate (dev only)
```

Tests only use generated fixtures (`tests/vaultgen.py`), never a real vault.
The code makes no outbound network call and has no telemetry (the only exception is the optional Telegram notifier, off by default).

## License

MIT, see `LICENSE`.
