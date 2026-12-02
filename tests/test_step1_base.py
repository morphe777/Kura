"""Étape 1 : config, base + migrations, /healthz, TLS."""

import socket
import sqlite3
import ssl
import threading
import time

import httpx
import pytest

from kura.app import create_app
from kura.config import BUILTIN_EXCLUDES, load_settings
from kura.db import Database, latest_version
from kura.tlsutil import cert_info


def test_env_overrides_toml(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[vault]\npath = "/from/toml"\nrescan_seconds = 30\n[limits]\nrate_per_min = 10\n')
    monkeypatch.setenv("KURA_CONFIG", str(cfg))
    monkeypatch.setenv("KURA_VAULT__PATH", str(tmp_path / "v"))
    s = load_settings()
    assert str(s.vault.path) == str(tmp_path / "v")
    assert s.vault.rescan_seconds == 30
    assert s.limits.rate_per_min == 10
    assert s.config_file == cfg


def test_builtin_excludes_always_present(monkeypatch, tmp_path):
    monkeypatch.setenv("KURA_CONFIG", str(tmp_path / "absent.toml"))
    s = load_settings(vault={"exclude": ["Archive/**"]})
    ex = s.effective_excludes()
    for b in BUILTIN_EXCLUDES:
        assert b in ex
    assert "Archive/**" in ex


def test_migrations_idempotent_and_backup(tmp_path):
    db = Database(tmp_path / "kura.db")
    assert db.migrate() == list(range(1, latest_version() + 1))
    assert db.migrate() == []
    assert db.schema_version() == latest_version()
    # mode du fichier : lisible par le seul propriétaire
    assert (tmp_path / "kura.db").stat().st_mode & 0o077 == 0


def test_audit_log_append_only(tmp_path):
    db = Database(tmp_path / "kura.db")
    db.migrate()
    db.execute(
        "INSERT INTO audit_log (ts, kind, tool_or_action, status) VALUES (strftime('%Y-%m-%dT%H:%M:%fZ','now'),'mcp','x','ok')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE audit_log SET status='ko'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM audit_log")
    # une ligne plus ancienne que 30 jours peut être purgée
    db.execute(
        "INSERT INTO audit_log (ts, kind, tool_or_action, status) VALUES ('2000-01-01T00:00:00.000Z','mcp','old','ok')"
    )
    db.execute("DELETE FROM audit_log WHERE ts < '2001-01-01'")
    assert db.scalar("SELECT COUNT(*) FROM audit_log") == 1


def test_revocation_is_final(tmp_path):
    db = Database(tmp_path / "kura.db")
    db.migrate()
    db.execute(
        "INSERT INTO tokens (id,name,agent,token_hash,token_prefix,created_at,status) VALUES ('t','n','a','h','p','x','revoked')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE tokens SET status='active' WHERE id='t'")


def test_fts5_available(tmp_path):
    db = Database(tmp_path / "kura.db")
    db.migrate()
    row = db.fetchone("SELECT sql FROM sqlite_master WHERE name='chunks_fts'")
    assert "remove_diacritics 2" in row[0]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(port: int, path: str, cafile) -> httpx.Response:
    return httpx.get(f"https://127.0.0.1:{port}{path}", verify=ssl.create_default_context(cafile=str(cafile)))


def test_serve_two_ports_auto_tls_and_hot_reload(tmp_path, monkeypatch):
    """Chemin réel de `kura serve` : certificat auto-signé généré dans data/tls, deux portes séparées,
    TLS >= 1.2, rechargement à chaud du certificat renouvelé sans redémarrage."""
    import asyncio
    import datetime as dt

    from kura.cli import build_servers
    from kura.tlsmanager import TlsManager

    monkeypatch.setenv("KURA_CONFIG", str(tmp_path / "absent.toml"))
    mcp_port, admin_port = _free_port(), _free_port()
    s = load_settings(
        storage={"data_dir": tmp_path / "data", "backup_dir": tmp_path / "b"},
        server={"host": "127.0.0.1", "port": mcp_port, "admin_port": admin_port, "public_hostnames": ["127.0.0.1"]},
    )
    tls = TlsManager(s)
    cert, key = tls.ensure()
    assert cert == tmp_path / "data" / "tls" / "server.pem" and (key.stat().st_mode & 0o077) == 0
    assert tls.needs_renewal() is None
    first_serial = cert_info(cert)["serial"]
    servers = build_servers(s, create_app(s, tls=tls, background=False), tls.context(), cert, key)
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_until_complete, args=(run_servers_no_signals(servers),), daemon=True)
    t.start()
    try:
        for _ in range(200):
            if all(x.started for x in servers):
                break
            time.sleep(0.05)
        assert _get(mcp_port, "/healthz", cert).json() == {"status": "ok"}
        assert _get(admin_port, "/healthz", cert).status_code == 200
        assert _get(mcp_port, "/admin/login", cert).status_code == 404
        assert _get(admin_port, "/admin/login", cert).status_code == 200
        assert _get(admin_port, "/mcp", cert).status_code == 404
        # TLS < 1.2 refusé
        ctx = ssl.create_default_context(cafile=str(cert))
        ctx.maximum_version = ssl.TLSVersion.TLSv1_1
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        with pytest.raises((ssl.SSLError, OSError)):
            with socket.create_connection(("127.0.0.1", mcp_port)) as sock:
                with ctx.wrap_socket(sock, server_hostname="127.0.0.1"):
                    pass
        # renouvellement : expiration proche simulée → nouveau certificat servi sans redémarrage
        soon = dt.datetime.now(dt.UTC) + dt.timedelta(days=400)
        assert tls.needs_renewal(now=soon) == "expiration proche"
        tls._generate()
        assert tls.maybe_renew() is True and cert_info(cert)["serial"] != first_serial
        assert _get(admin_port, "/healthz", cert).status_code == 200  # nouvelle CA = nouveau cert
        assert tls.maybe_renew() is False  # rien à faire
    finally:
        for x in servers:
            x.should_exit = True
        t.join(timeout=15)


async def run_servers_no_signals(servers) -> None:
    import asyncio

    await asyncio.gather(*(x.serve() for x in servers))
