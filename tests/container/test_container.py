"""Tests « Conteneur » (docs/specs/07) : image réelle, options de sécurité du compose, fixtures uniquement.

Lancés par ``make test-container`` (construit l'image ``kura:dev``). Ignorés si Docker est absent
ou si ``KURA_TEST_IMAGE`` n'est pas défini.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pyrage
import pytest

from kura.tlsutil import cert_info
from tests.vaultgen import build_vault, init_git

pytestmark = pytest.mark.container
IMAGE = os.environ.get("KURA_TEST_IMAGE", "")
REPO = Path(__file__).resolve().parents[2]
HOST = "kura.test:8443"
ADMIN_HOST = "kura.test:8444"
PASSWORD = "mot de passe de test conteneur"

if not IMAGE or shutil.which("docker") is None:
    pytest.skip("KURA_TEST_IMAGE non défini ou docker absent", allow_module_level=True)


def docker(*args: str, check: bool = True, input_text: str | None = None, timeout: int = 120):
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check, input=input_text, timeout=timeout
    )


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def open_up(p: Path) -> None:
    """Linux : l'uid 10001 du conteneur doit pouvoir écrire dans les fixtures (cf. risque R5 sur Mac)."""
    for root, dirs, files in os.walk(p):
        os.chmod(root, 0o777)
        for f in files:
            fp = os.path.join(root, f)
            if not os.path.islink(fp):
                os.chmod(fp, 0o666)


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    root = tmp_path_factory.mktemp("ctr")
    vault, git_dir, cfg, backups, selftest = (root / n for n in ("vault", "history.git", "config", "backups", "st"))
    files = build_vault(vault, root / "outside")
    init_git(git_dir, vault)
    cfg.mkdir(parents=True)  # pas de tls/ : certificat auto-signé généré par Kura dans /data/tls
    ident = pyrage.x25519.Identity.generate()
    (root / "age.txt").write_text(str(ident) + "\n")
    (cfg / "config.toml").write_text(f"""
[vault]
rescan_seconds = 5
[git]
sweep_minutes = 1
[server]
public_hostnames = ["kura.test", "127.0.0.1"]
trust_source_ip = false
# TEST-NET : n'inclut PAS l'adresse vue par le conteneur ; ignoré puisque trust_source_ip = false
agent_allowed_cidrs = ["192.0.2.0/24"]
admin_allowed_cidrs = ["192.0.2.0/24"]
[backup]
age_recipients = ["{ident.to_public()}"]
""")
    backups.mkdir()
    selftest.mkdir()
    for p in (vault, git_dir, backups, selftest):
        open_up(p)
    port, admin_port = free_port(), free_port()
    name = f"kura-test-{uuid.uuid4().hex[:8]}"
    docker(
        "run",
        "-d",
        "--name",
        name,
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--memory",
        "512m",
        "--cpus",
        "1.0",
        "-p",
        f"127.0.0.1:{port}:8443",
        "-p",
        f"127.0.0.1:{admin_port}:8444",
        "--mount",
        f"type=bind,source={vault},target=/vault",
        "--mount",
        f"type=bind,source={git_dir},target=/git",
        "--mount",
        f"type=bind,source={cfg},target=/config,readonly",
        "--mount",
        f"type=bind,source={backups},target=/backups",
        "--mount",
        f"type=bind,source={selftest},target=/selftest",
        "--mount",
        f"type=volume,source={name}-data,target=/data",
        IMAGE,
    )
    probe = httpx.Client(base_url=f"https://127.0.0.1:{port}", verify=False, headers={"Host": HOST}, timeout=10)  # noqa: S501 - attente du démarrage seulement
    client = admin = None
    try:
        # KURA_TEST_STARTUP_S : délai de démarrage (image arm64 émulée par qemu : ~90 s au lieu de ~2 s)
        for _ in range(int(float(os.environ.get("KURA_TEST_STARTUP_S", "30")) * 5)):
            try:
                if probe.get("/healthz").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail(docker("logs", name, check=False).stdout + docker("logs", name, check=False).stderr)
        probe.close()
        # le certificat auto-signé généré par Kura sert de CA de test : vérification TLS complète ensuite
        ca = root / "kura-ca.pem"
        ca.write_text(docker("exec", name, "cat", "/data/tls/server.pem").stdout)
        ctx = ssl.create_default_context(cafile=str(ca))
        client = httpx.Client(base_url=f"https://127.0.0.1:{port}", verify=ctx, headers={"Host": HOST}, timeout=10)
        admin = httpx.Client(
            base_url=f"https://127.0.0.1:{admin_port}", verify=ctx, headers={"Host": ADMIN_HOST}, timeout=10
        )
        yield {
            "name": name,
            "client": client,
            "admin": admin,
            "ca": ca,
            "root": root,
            "files": files,
            "vault": vault,
            "git": git_dir,
            "backups": backups,
            "identity": root / "age.txt",
            "port": port,
            "admin_port": admin_port,
            "selftest": selftest,
            "cfg": cfg,
        }
    finally:
        for h in (probe, client, admin):
            if h is not None:
                h.close()
        docker("rm", "-f", name, check=False)
        docker("volume", "rm", "-f", f"{name}-data", check=False)
        # rend à l'utilisateur hôte les fichiers créés par l'uid 10001 (nettoyage du dossier temporaire)
        docker(
            "run",
            "--rm",
            "--user",
            "0",
            "--mount",
            f"type=bind,source={root},target=/x",
            "--entrypoint",
            "chown",
            IMAGE,
            "-R",
            f"{os.getuid()}:{os.getgid()}",
            "/x",
            check=False,
        )


def exec_(stack, *args: str, input_text: str | None = None, check: bool = True):
    flags = ["-i"] if input_text is not None else []
    return docker("exec", *flags, stack["name"], *args, input_text=input_text, check=check, timeout=300)


def test_runtime_hardening(stack):
    assert exec_(stack, "id", "-u").stdout.strip() == "10001"
    r = exec_(stack, "sh", "-c", "touch /usr/x 2>&1; echo rc=$?", check=False)
    assert "rc=1" in r.stdout or "Read-only" in r.stdout
    for tool in ("curl", "wget", "ssh", "gcc"):
        assert exec_(stack, "sh", "-c", f"command -v {tool} || echo absent").stdout.strip() == "absent"
    assert exec_(stack, "git", "config", "--system", "--get", "safe.directory").stdout.strip() == "*"
    insp = json.loads(docker("inspect", stack["name"]).stdout)[0]
    assert insp["HostConfig"]["ReadonlyRootfs"] is True and insp["HostConfig"]["CapDrop"] == ["ALL"]
    assert insp["Config"]["User"] == "10001:10001"
    assert insp["Config"]["Entrypoint"] == ["tini", "--"]
    # aucun secret dans l'environnement du conteneur
    env = "\n".join(insp["Config"]["Env"])
    assert "PASSWORD" not in env.upper() and "kura_" not in env and "AGE-SECRET" not in env


def test_tls_and_transport(stack):
    c = stack["client"]
    r = c.get("/healthz")
    assert r.json() == {"status": "ok"} and r.headers["strict-transport-security"]
    assert c.post("/mcp", json={}).status_code == 401
    assert c.post("/mcp", json={}, headers={"Host": "evil.example"}).status_code == 421
    assert c.get("/mcp?token=kura_x").status_code == 400
    # portes séparées : /admin absent du port MCP, /mcp absent du port admin
    a = stack["admin"]
    assert c.get("/admin/login").status_code == 404
    assert a.get("/admin/login").status_code == 200
    assert a.post("/mcp", json={}).status_code == 404
    assert a.get("/admin/login", headers={"Host": HOST}).status_code == 421  # Host du port MCP refusé
    # certificat auto-signé généré dans le volume interne, clé privée 0600, valable ~1 an
    info = cert_info(stack["ca"])
    assert {"kura.test", "127.0.0.1"} <= set(info["san"])
    mode = exec_(stack, "stat", "-c", "%a %u", "/data/tls/server-key.pem").stdout.split()
    assert mode == ["600", "10001"]
    # TLS < 1.2 refusé
    old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    old.check_hostname, old.verify_mode = False, ssl.CERT_NONE
    old.maximum_version = ssl.TLSVersion.TLSv1_1
    with pytest.raises((ssl.SSLError, httpx.ConnectError, OSError)):
        with httpx.Client(verify=old) as h:
            h.get(f"https://127.0.0.1:{stack['port']}/healthz")


def _login_and_token(stack, name: str = "ctr@test") -> str:
    c = stack["admin"]
    if not stack.get("logged_in"):
        exec_(stack, "kura", "admin", "set-password", "--stdin", input_text=PASSWORD + "\n")
        r = c.get("/admin/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
        r = c.post("/admin/login", data={"csrf_token": csrf, "password": PASSWORD})
        assert r.status_code == 303, r.text
        stack["logged_in"] = True
    r = c.get("/admin/tokens/new")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
    r = c.post(
        "/admin/tokens/new",
        data={
            "csrf_token": csrf,
            "name": name,
            "agent": "ctr",
            "sensitivities": ["technical"],
            "can_read": "on",
            "can_write": "on",
        },
    )
    assert r.status_code == 200, r.text[:500]
    return re.search(r'<pre id="tok" class="secret">(kura_[A-Za-z0-9_-]{43})</pre>', r.text).group(1)


def _call(stack, token: str, tool: str, **args):
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": args, "_meta": meta},
    }
    r = stack["client"].post(
        "/mcp",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": tool,
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    return res.get("isError", False), json.loads(res["content"][0]["text"])


def test_end_to_end_read_write_git_backup_check(stack):
    tok = _login_and_token(stack, name="e2e@test")
    err, me = _call(stack, tok, "whoami")
    assert not err and me["token"] == "e2e@test"
    err, hits = _call(stack, tok, "search_notes", query="zorglubine")
    assert hits["count"] == 0  # santé invisible
    path = stack["files"]["genki"]
    err, note = _call(stack, tok, "read_note", path=path)
    assert not err
    err, w = _call(
        stack, tok, "append_to_note", path=path, content="Ajout depuis le conteneur.", expected_etag=note["etag"]
    )
    assert not err and w["commit"], w
    # écriture visible côté hôte, commit lisible côté hôte (git-dir monté)
    assert "Ajout depuis le conteneur." in (stack["vault"] / path).read_text()
    log = subprocess.run(
        ["git", f"--git-dir={stack['git']}", "log", "-1", "--format=%an|%B"], capture_output=True, text=True, check=True
    ).stdout
    assert log.startswith("e2e@test|") and "KB-Tool: append_to_note" in log
    # aucun fichier temporaire laissé dans le vault
    assert not list(stack["vault"].rglob("*.kura.tmp"))
    # kura check, kura backup dans le conteneur
    r = exec_(stack, "kura", "check", check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    r = exec_(stack, "kura", "backup")
    listing = exec_(stack, "sh", "-c", "ls -ld /backups/20*; ls -l /backups/20*/").stdout
    assert "drwx------" in listing and "-rw-------" in listing and "-rw-r" not in listing
    # Linux : l'hôte ne peut pas lire les fichiers de l'uid 10001 (0600) ; sur Mac, Docker Desktop les
    # présente comme appartenant à l'utilisateur hôte (R5). On ouvre les droits pour la seule restauration.
    exec_(stack, "sh", "-c", "chmod -R a+rX /backups/20*")
    day = next(stack["backups"].glob("20*"))
    assert {p.name for p in day.iterdir()} >= {"kura.db.age", "git.bundle.age", "config.tar.age", "manifest.json"}
    # restauration côté hôte avec la clé privée (jamais dans le conteneur)
    from kura.backup import run_restore

    out = run_restore(day, stack["root"] / "restored", stack["identity"])
    assert (out["data"] / "kura.db").exists() and (out["git"] / "HEAD").exists()
    # CLI de secours dans le conteneur
    assert "e2e@test" in exec_(stack, "kura", "token", "list").stdout
    exec_(stack, "kura", "token", "suspend", "e2e@test")
    r = stack["client"].post("/mcp", json={}, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401
    # logs JSON sans jeton ni contenu
    logs = docker("logs", stack["name"]).stdout + docker("logs", stack["name"]).stderr
    assert tok not in logs and "Ajout depuis le conteneur" not in logs and "zorglubine" not in logs


def test_selftest_fs_in_container(stack):
    host = subprocess.Popen(
        [
            "bash",
            str(REPO / "tests" / "tfs" / "tfs-host.sh"),
            str(stack["selftest"]),
            "--auto",
            "--rounds",
            "5",
            "--timeout",
            "60",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    marker = stack["selftest"] / "kura-selftest" / ".marker"
    for _ in range(100):
        if marker.exists():
            break
        time.sleep(0.05)
    # Sur Mac, Docker Desktop présente les fichiers écrits par le conteneur comme appartenant à
    # l'utilisateur hôte (R5). Sous Linux on l'imite en lançant le conteneur avec l'uid hôte ;
    # avec l'uid 10001, l'étape 3 échoue à juste titre (fichier non modifiable par l'hôte).
    r = docker(
        "run",
        "--rm",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--mount",
        f"type=bind,source={stack['selftest']},target=/selftest",
        "--mount",
        f"type=bind,source={stack['vault']},target=/vault-copy,readonly",
        IMAGE,
        "kura",
        "selftest",
        "fs",
        "--dir",
        "/selftest",
        "--rounds",
        "5",
        "--timeout",
        "60",
        "--rescan-copy",
        "/vault-copy",
        check=False,
        timeout=300,
    )
    out, _ = host.communicate(timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr + out
    assert host.returncode == 0, out
    assert "[OK  ] 1-modif-en-place" in r.stdout and "[OK  ] 5-rescan" in r.stdout


def test_compose_file_is_valid(tmp_path):
    tool = ["docker", "compose"] if docker("compose", "version", check=False).returncode == 0 else ["docker-compose"]
    if shutil.which(tool[0]) is None:
        pytest.skip("docker compose absent")
    env = {
        **os.environ,
        "KURA_VAULT_PATH": "/tmp/v",
        "KURA_GIT_DIR": "/tmp/g",
        "KURA_CONFIG_DIR": "/tmp/c",
        "KURA_BACKUP_DIR": "/tmp/b",
        "KURA_BIND_IP": "198.51.100.8",
        "KURA_ADMIN_BIND_IP": "127.0.0.1",
        "KURA_VERSION": "dev",
    }
    compose = REPO / "deploy" / "compose.yaml"
    if tool == ["docker-compose"]:
        # compose v1 ne connaît pas la clé « name » (spec Compose v2, utilisée par Portainer/Docker Desktop).
        tmp = tmp_path / "compose.yaml"
        tmp.write_text("\n".join(x for x in compose.read_text().splitlines() if not x.startswith("name:")))
        compose = tmp
    r = subprocess.run([*tool, "-f", str(compose), "config"], capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0, r.stderr
    assert "198.51.100.8" in r.stdout and "read_only: true" in r.stdout and "no-new-privileges:true" in r.stdout
    import yaml

    svc = yaml.safe_load(r.stdout)["services"]["kura"]
    env_vars = svc.get("environment") or {}
    if isinstance(env_vars, list):
        env_vars = dict(x.split("=", 1) for x in env_vars)
    assert env_vars == {"KURA_CONFIG": "/config/config.toml"}  # aucun secret dans l'environnement
    # deux portes, publiées sur les IP fournies (obligatoires, jamais toutes les interfaces)
    pub = {}
    for p in svc["ports"]:
        if isinstance(p, str):  # compose v1 : "IP:HÔTE:CONTENEUR"
            ip, _, target = p.rsplit(":", 2)
            pub[int(target.split("/")[0])] = ip
        else:
            pub[int(p["target"])] = p.get("host_ip")
    assert pub == {8443: "198.51.100.8", 8444: "127.0.0.1"}
    assert svc["cap_drop"] == ["ALL"]
    assert svc["image"].startswith("morphe777/kura:") and not svc["image"].endswith(":latest")
    # stack de test T-FS
    tfs = REPO / "tests" / "tfs" / "compose.yaml"
    if tool == ["docker-compose"]:
        tmp2 = tmp_path / "tfs.yaml"
        tmp2.write_text("\n".join(x for x in tfs.read_text().splitlines() if not x.startswith("name:")))
        tfs = tmp2
    env2 = {**os.environ, "KURA_TFS_DIR": "/tmp/t", "KURA_TFS_GIT_DIR": "/tmp/g", "KURA_TFS_VAULT_COPY": "/tmp/c"}
    r = subprocess.run([*tool, "-f", str(tfs), "config"], capture_output=True, text=True, env=env2, check=False)
    assert r.returncode == 0, r.stderr
    t = yaml.safe_load(r.stdout)["services"]["kura-tfs"]
    assert "--wait" in t["command"] and t["read_only"] is True and "/vault" not in [v["target"] for v in t["volumes"]]
    # un chemin manquant fait échouer le déploiement
    for missing in ("KURA_BIND_IP", "KURA_ADMIN_BIND_IP"):
        envx = {k: v for k, v in env.items() if k != missing}
        r = subprocess.run([*tool, "-f", str(compose), "config"], capture_output=True, text=True, env=envx, check=False)
        assert r.returncode != 0 and missing in r.stderr
    env3 = {k: v for k, v in env.items() if k != "KURA_VAULT_PATH"}
    r = subprocess.run([*tool, "-f", str(compose), "config"], capture_output=True, text=True, env=env3, check=False)
    assert r.returncode != 0


def test_healthcheck_becomes_healthy(stack):
    status = ""
    for _ in range(90):
        status = docker("inspect", "--format", "{{.State.Health.Status}}", stack["name"]).stdout.strip()
        if status in ("healthy", "unhealthy"):
            break
        time.sleep(1)
    assert status == "healthy", docker("inspect", "--format", "{{json .State.Health}}", stack["name"]).stdout


def test_rescan_without_watcher_and_trust_source_ip_false(stack):
    c = stack["admin"]
    tok = stack.get("token") or _login_and_token_cached(stack)
    # trust_source_ip=false : les CIDR (192.0.2.0/24) ne sont pas appliqués, et l'admin l'affiche
    err, me = _call(stack, tok, "whoami")
    assert not err
    r = c.get("/admin/")
    assert r.status_code == 200 and "trust_source_ip = false" in r.text and "désactivés" in r.text
    # modification externe d'une note du vault monté → visible en recherche ≤ rescan_seconds + 5 s
    note = stack["vault"] / stack["files"]["n03"]  # note jamais écrite par le conteneur
    note.write_text(note.read_text() + "\nMot témoin : ornithorynque.\n")
    start = time.monotonic()
    found = False
    while time.monotonic() - start < 5 + 5:
        err, hits = _call(stack, tok, "search_notes", query="ornithorynque")
        if hits["count"] == 1:
            found = True
            break
        time.sleep(0.5)
    assert found, "modification non visible en ≤ rescan_seconds + 5 s"


def test_git_sweep_in_container(stack):
    tok = stack.get("token") or _login_and_token_cached(stack)
    # écriture d'agent (commitée immédiatement) puis changement « humain » sur une autre note
    path = stack["files"]["n01"]
    err, note = _call(stack, tok, "read_note", path=path)
    err, w = _call(
        stack, tok, "append_to_note", path=path, content="Ajout agent avant balayage.", expected_etag=note["etag"]
    )
    assert not err and w["commit"]
    human = stack["vault"] / stack["files"]["n02"]
    human.write_text(human.read_text() + "\nÉdition humaine.\n")

    def log():
        return subprocess.run(
            ["git", f"--git-dir={stack['git']}", "log", "--format=%H|%an", f"{w['commit']}..HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()

    deadline = time.monotonic() + 90
    sweep = None
    while time.monotonic() < deadline:
        for line in log():
            sha, author = line.split("|", 1)
            if author == "mehdi":
                sweep = sha
                break
        if sweep:
            break
        time.sleep(2)
    assert sweep, log()
    files = subprocess.run(
        ["git", f"--git-dir={stack['git']}", "show", "--name-only", "--format=", sweep],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    assert stack["files"]["n02"] in files
    assert path not in files  # le changement d'agent déjà commité n'est pas recommité


def _login_and_token_cached(stack) -> str:
    if "token" not in stack:
        stack["token"] = _login_and_token(stack)
    return stack["token"]
