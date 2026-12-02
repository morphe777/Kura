"""Étape 1 : config, base + migrations, /healthz, TLS."""

import socket
import sqlite3
import ssl
import threading
import time

import httpx
import pytest
import uvicorn

from kura.app import create_app
from kura.config import BUILTIN_EXCLUDES, load_settings
from kura.db import Database, latest_version
from kura.tlsutil import cert_info, harden_server_context, write_self_signed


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


def test_healthz_over_tls(tmp_path, monkeypatch):
    monkeypatch.setenv("KURA_CONFIG", str(tmp_path / "absent.toml"))
    cert, key = write_self_signed(tmp_path / "tls", ["localhost", "127.0.0.1"])
    assert cert_info(cert)["expired"] is False
    s = load_settings(storage={"data_dir": tmp_path / "data", "backup_dir": tmp_path / "b"})
    port = _free_port()
    config = uvicorn.Config(
        create_app(s),
        host="127.0.0.1",
        port=port,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        log_config=None,
        lifespan="on",
    )
    config.load()
    harden_server_context(config.ssl)
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        r = httpx.get(
            f"https://127.0.0.1:{port}/healthz", verify=ssl.create_default_context(cafile=str(cert))
        )
        assert r.status_code == 200 and r.json() == {"status": "ok"}
        # TLS < 1.2 refusé
        ctx = ssl.create_default_context(cafile=str(cert))
        ctx.maximum_version = ssl.TLSVersion.TLSv1_1
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        with pytest.raises((ssl.SSLError, OSError)):
            with socket.create_connection(("127.0.0.1", port)) as sock:
                with ctx.wrap_socket(sock, server_hostname="127.0.0.1"):
                    pass
    finally:
        server.should_exit = True
        t.join(timeout=10)
