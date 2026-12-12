"""Étape 7 : sauvegarde / restauration, kura check, CLI de secours, selftest fs (docs/specs/05, 06, 07)."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pyrage
import pytest

from kura import cli
from kura.auth import hash_token
from kura.backup import BackupError, prune, run_backup, run_restore, scheduled_backup
from kura.check import FAIL, OK, run_checks
from kura.config import load_settings
from kura.selftest import SelftestError, run_selftest
from kura.services import build_services
from kura.tlsutil import write_self_signed
from kura.tokens import TokenSpec

REPO = Path(__file__).resolve().parents[1]
HOST_SCRIPT = REPO / "tests" / "tfs" / "tfs.sh"


def write_config(env, monkeypatch, *, recipients=(), extra: str = "") -> Path:
    cdir = env.root / "config"
    (cdir / "tls").mkdir(parents=True, exist_ok=True)
    write_self_signed(cdir / "tls", ["kura.test", "127.0.0.1"], days=90)
    for f in (cdir / "tls").iterdir():
        f.chmod(0o600)
    rc = ", ".join(f'"{r}"' for r in recipients)
    text = f"""
[vault]
path = "{env.vault}"
[git]
git_dir = "{env.git_dir}"
[server]
public_hostnames = ["kura.test", "127.0.0.1"]
tls_cert = "{cdir / "tls" / "server.pem"}"
tls_key = "{cdir / "tls" / "server-key.pem"}"
[storage]
data_dir = "{env.data}"
backup_dir = "{env.backups}"
[backup]
age_recipients = [{rc}]
{extra}
"""
    (cdir / "config.toml").write_text(text)
    (cdir / "config.toml").chmod(0o600)
    monkeypatch.setenv("KURA_CONFIG", str(cdir / "config.toml"))
    return cdir


@pytest.fixture
def identity(tmp_path):
    ident = pyrage.x25519.Identity.generate()
    f = tmp_path / "age-identity.txt"
    f.write_text(f"# clé de test\n{ident}\n")
    f.chmod(0o600)
    return f, str(ident.to_public())


def test_dev_cert_file_names(tmp_path):
    cert, key = write_self_signed(tmp_path, ["a.test"], days=1)
    assert cert.name == "server.pem" and key.name == "server-key.pem"


# -- sauvegarde ------------------------------------------------------------------------
def test_backup_refused_without_recipient(env, monkeypatch):
    write_config(env, monkeypatch)
    svc = build_services(load_settings())
    with pytest.raises(BackupError):
        run_backup(svc)
    scheduled_backup(svc)
    assert svc.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='backup_failure'") == 1
    assert not any(env.backups.glob("20*"))
    assert cli.main(["backup"]) == 1


def test_backup_unencrypted_only_if_explicit(env, monkeypatch):
    write_config(env, monkeypatch, extra="allow_unencrypted = true")
    svc = build_services(load_settings())
    res = run_backup(svc)
    assert not res.encrypted and "kura.db" in res.files


def test_backup_restore_roundtrip(env, monkeypatch, identity, tmp_path):
    ident_file, recipient = identity
    cdir = write_config(env, monkeypatch, recipients=[recipient])
    svc = build_services(load_settings())
    tid, plain = svc.tokens.create(
        TokenSpec(
            name="ava@claude",
            agent="ava",
            roles=[svc.roles.create("Lecteur test", "", set(), {("technical", "read")})],
        )
    )
    svc.git.sweep()
    commits = subprocess.run(
        ["git", f"--git-dir={env.git_dir}", "rev-list", "--all", "--count"], capture_output=True, text=True, check=True
    ).stdout.strip()
    # vieilles sauvegardes → purgées (14 jours)
    for d in ("2000-01-01", "2000-01-02"):
        (env.backups / d).mkdir(parents=True)
    (env.backups / "pas-une-date").mkdir()
    assert cli.main(["backup"]) == 0
    day = env.backups / dt.date.today().isoformat()
    names = sorted(p.name for p in day.iterdir())
    assert names == ["config.tar.age", "git.bundle.age", "kura.db.age", "manifest.json"]
    assert not (env.backups / "2000-01-01").exists() and (env.backups / "pas-une-date").exists()
    assert not [p for p in env.backups.iterdir() if p.name.startswith(".kura-backup-")]
    for p in day.iterdir():
        raw = p.read_bytes()
        assert b"SQLite format" not in raw and b"PRIVATE KEY" not in raw and hash_token(plain).encode() not in raw
        if p.suffix == ".age":
            assert raw.startswith(b"age-encryption.org/v1")
        assert oct(p.stat().st_mode & 0o777) == "0o600"
    manifest = json.loads((day / "manifest.json").read_text())
    assert manifest["encrypted"] is True and set(manifest["files"]) == set(names) - {"manifest.json"}

    # restauration
    target = tmp_path / "restored"
    with pytest.raises(BackupError):
        run_restore(day, target, None)  # identité requise
    wrong = tmp_path / "wrong.txt"
    wrong.write_text(str(pyrage.x25519.Identity.generate()) + "\n")
    with pytest.raises(pyrage.DecryptError):
        run_restore(day, tmp_path / "r-wrong", wrong)
    (tmp_path / "nonvide").mkdir()
    (tmp_path / "nonvide" / "x").write_text("x")
    with pytest.raises(BackupError):
        run_restore(day, tmp_path / "nonvide", ident_file)
    assert cli.main(["restore", str(day), str(target), "--identity", str(ident_file)]) == 0
    assert sorted(p.name for p in target.iterdir()) == ["config", "data", "git"]
    # historique git complet
    got = subprocess.run(
        ["git", f"--git-dir={target / 'git'}", "rev-list", "--all", "--count"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert got == commits
    assert (target / "config" / "config.toml").read_text() == (cdir / "config.toml").read_text()
    # base restaurée : jetons valides, kura check OK avec les chemins restaurés
    restored = load_settings(
        storage={"data_dir": target / "data", "backup_dir": tmp_path / "b2"}, git={"git_dir": target / "git"}
    )
    (tmp_path / "b2").mkdir()
    rsvc = build_services(restored)
    row = rsvc.tokens.by_hash(hash_token(plain))
    assert row is not None and row["id"] == tid and row["status"] == "active"
    findings = run_checks(restored)
    assert not [f for f in findings if f.level == FAIL], [f.line() for f in findings]
    # falsification détectée
    tampered = tmp_path / "tampered"
    shutil.copytree(day, tampered)
    with (tampered / "kura.db.age").open("ab") as f:
        f.write(b"x")
    with pytest.raises(BackupError):
        run_restore(tampered, tmp_path / "r3", ident_file)


def test_prune_keeps_recent(tmp_path):
    for d in ("2026-11-17", "2026-11-18", "2026-12-01"):
        (tmp_path / d).mkdir()
    assert prune(tmp_path, 14, dt.date(2026, 12, 2)) == ["2026-11-17", "2026-11-18"]
    assert (tmp_path / "2026-12-01").exists()


# -- kura check --------------------------------------------------------------------------
def test_check_ok_and_failures(env, monkeypatch, identity, capsys):
    _, recipient = identity
    cdir = write_config(env, monkeypatch, recipients=[recipient])
    build_services(load_settings())
    assert cli.main(["admin", "reset-totp"]) == 0
    assert cli.main(["check"]) == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    assert "trust_source_ip=false" in out and "aucun mot de passe" in out
    # cert manquant → échec
    (cdir / "tls" / "server.pem").unlink()
    assert cli.main(["check"]) == 1
    findings = run_checks(load_settings())
    assert any(f.level == FAIL and f.name == "tls" for f in findings)


def test_check_detects_bad_modes_and_missing_vault(env, monkeypatch, identity):
    _, recipient = identity
    cdir = write_config(env, monkeypatch, recipients=[recipient])
    svc = build_services(load_settings())
    from kura.admin.security import load_or_create_key

    key = load_or_create_key(env.data / "session.key")
    assert key and oct((env.data / "session.key").stat().st_mode & 0o777) == "0o600"
    (env.data / "session.key").chmod(0o644)
    (cdir / "tls" / "server-key.pem").chmod(0o644)
    findings = run_checks(svc.settings)
    assert any(f.level == FAIL and f.name == "session.key" for f in findings)
    assert any(f.name == "tls" and "lisible par d'autres" in f.detail for f in findings)
    bad = load_settings(vault={"path": env.root / "absent"}, storage={"data_dir": env.data})
    assert any(f.level == FAIL and f.name == "vault" for f in run_checks(bad))
    assert any(f.level == OK for f in findings)


# -- CLI de secours ------------------------------------------------------------------------
def test_cli_tokens_and_index(env, monkeypatch, capsys):
    write_config(env, monkeypatch, extra="allow_unencrypted = true")
    svc = build_services(load_settings())
    tid, _ = svc.tokens.create(
        TokenSpec(
            name="ava@claude",
            agent="ava",
            roles=[svc.roles.create("Lecteur test", "", set(), {("technical", "read")})],
        )
    )
    assert cli.main(["token", "list"]) == 0
    assert "ava@claude" in capsys.readouterr().out
    assert cli.main(["token", "suspend", "ava@claude"]) == 0
    assert svc.tokens.get(tid)["status"] == "suspended"
    assert cli.main(["token", "suspend", "ava@claude"]) == 1
    assert cli.main(["token", "reactivate", "ava@claude"]) == 0
    assert cli.main(["token", "revoke", "ava@claude"]) == 0
    assert cli.main(["token", "reactivate", "ava@claude"]) == 1
    assert svc.tokens.get(tid)["status"] == "revoked"
    assert cli.main(["token", "revoke", "inconnu"]) == 1
    actions = {r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log WHERE ip='cli'")}
    assert {"token_suspend", "token_reactivate", "token_revoke"} <= actions
    assert cli.main(["index", "rebuild"]) == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM notes") > 30


def test_serve_refuses_when_provided_cert_missing(env, monkeypatch):
    """Certificat FOURNI mais absent : refus (pas de repli silencieux sur l'auto-signé)."""
    cdir = write_config(env, monkeypatch)
    (cdir / "tls" / "server-key.pem").unlink()
    assert cli.main(["serve"]) == 2
    assert not (env.data / "tls").exists()


def _port() -> int:
    import socket

    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


@pytest.mark.slow
def test_serve_process_auto_tls_two_ports_sigterm(env, monkeypatch, tmp_path):
    """Vrai processus `kura serve`, sans certificat fourni : auto-signé généré, deux portes, SIGTERM propre."""
    import signal
    import ssl
    import sys
    import time

    import httpx

    mcp_p, adm_p = _port(), _port()
    cfg = tmp_path / "auto.toml"
    cfg.write_text(f"""
[vault]
path = "{env.vault}"
[git]
git_dir = "{env.git_dir}"
[server]
host = "127.0.0.1"
port = {mcp_p}
admin_port = {adm_p}
public_hostnames = ["127.0.0.1"]
[storage]
data_dir = "{env.data}"
backup_dir = "{env.backups}"
""")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from kura.cli import main; sys.exit(main(['serve']))"],
        env={**os.environ, "KURA_CONFIG": str(cfg)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        cert = env.data / "tls" / "server.pem"
        ok = False
        for _ in range(300):
            if cert.exists():
                try:
                    ctx = ssl.create_default_context(cafile=str(cert))
                    ok = all(
                        httpx.get(f"https://127.0.0.1:{p}/healthz", verify=ctx).status_code == 200
                        for p in (adm_p, mcp_p)
                    )
                    if ok:
                        break
                except (httpx.HTTPError, ssl.SSLError):
                    pass
            time.sleep(0.1)
        assert ok, proc.stderr.read1().decode() if proc.poll() is not None else "pas démarré"
        ctx = ssl.create_default_context(cafile=str(cert))
        assert httpx.get(f"https://127.0.0.1:{mcp_p}/admin/login", verify=ctx).status_code == 404
        assert httpx.get(f"https://127.0.0.1:{adm_p}/admin/login", verify=ctx).status_code == 200
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# -- selftest fs --------------------------------------------------------------------------
def test_selftest_refuses_without_marker(tmp_path, env):
    with pytest.raises(SelftestError):
        run_selftest(tmp_path)
    assert cli.main(["selftest", "fs", "--dir", str(env.vault)]) == 2
    assert not (env.vault / "kura-selftest").exists()


def test_host_script_refuses_real_vault(tmp_path):
    for i in range(60):
        (tmp_path / f"n{i}.md").write_text("x")
    r = subprocess.run(
        ["bash", str(HOST_SCRIPT), "--host-only", str(tmp_path)], capture_output=True, text=True, timeout=30
    )
    assert r.returncode == 2 and "REFUS" in r.stderr
    assert not (tmp_path / "kura-selftest").exists()


@pytest.mark.slow
def test_selftest_with_host_script(tmp_path, env):
    if shutil.which("perl") is None:
        pytest.skip("perl requis par le script hôte")
    test_dir = tmp_path / "icloud-test"
    test_dir.mkdir()
    git_dir = tmp_path / "test-history.git"
    host = subprocess.Popen(
        [
            "bash",
            str(HOST_SCRIPT),
            "--host-only",
            str(test_dir),
            "--git-dir",
            str(git_dir),
            "--auto",
            "--rounds",
            "5",
            "--timeout",
            "30",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    marker = test_dir / "kura-selftest" / ".marker"
    for _ in range(200):
        if marker.exists() and git_dir.exists() and (git_dir / "config").exists():
            break
        threading.Event().wait(0.05)
    lines: list[str] = []
    rep = run_selftest(test_dir, rounds=5, host_timeout=30, git_dir=git_dir, rescan_copy=env.vault, say=lines.append)
    out, _ = host.communicate(timeout=30)
    assert not rep.failed, rep.text() + "\n" + out
    assert host.returncode == 0, out
    levels = {step: lv for lv, step, _ in rep.lines}
    assert levels == {
        "1-modif-en-place": "OK",
        "2-edition-obsidian": "OK",
        "3-ecriture-atomique": "OK",
        "4-git": "OK",
        "5-rescan": "OK",
    }
    assert "Rééditée par l hôte" in (test_dir / "kura-selftest" / "from-container.md").read_text()


def test_selftest_refuses_real_git_repo(tmp_path, env):
    base = tmp_path / "t" / "kura-selftest"
    base.mkdir(parents=True)
    (base / ".marker").touch()
    (base / "note.md").write_text("x")
    from kura.selftest import _git_commit

    (base / "f.md").write_text("y")
    with pytest.raises(SelftestError):
        _git_commit(env.git_dir, tmp_path / "t", base / "f.md")


def test_python_module_entrypoint():
    r = subprocess.run(
        [sys.executable, "-m", "kura", "--version"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
    )
    assert r.returncode == 0 and "kura" in r.stdout


@pytest.mark.slow
def test_selftest_waits_for_host_script_and_ignores_stale_session(tmp_path):
    test_dir = tmp_path / "icloud-test"
    base = test_dir / "kura-selftest"
    (base / "ctl").mkdir(parents=True)
    # session précédente terminée : marqueur + done → ne doit PAS démarrer dessus
    (base / ".marker").touch()
    (base / "ctl" / "done").write_text("OK")
    with pytest.raises(SelftestError):
        run_selftest(test_dir, rounds=2, host_timeout=10, wait=0.5, say=lambda _: None)
    result: dict = {}

    def container_side():
        result["rep"] = run_selftest(test_dir, rounds=3, host_timeout=30, wait=30, say=lambda _: None)

    t = threading.Thread(target=container_side)
    t.start()  # le conteneur démarre AVANT le script hôte (cas de la stack Portainer)
    threading.Event().wait(1.0)
    host = subprocess.run(
        ["bash", str(HOST_SCRIPT), "--host-only", str(test_dir), "--auto", "--rounds", "3", "--timeout", "30"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    t.join(60)
    assert host.returncode == 0, host.stdout + host.stderr
    rep = result["rep"]
    assert not rep.failed, rep.text()
