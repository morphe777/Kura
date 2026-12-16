"""CLI ``kura`` (secours local, cf. spec 05)."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from kura import __version__
from kura.config import load_settings
from kura.db import Database
from kura.logs import setup_logging


def _db(settings) -> Database:  # type: ignore[no-untyped-def]
    db = Database(settings.storage.db_path)
    db.migrate()
    return db


def build_servers(settings, app, ctx, cert, key):  # type: ignore[no-untyped-def]
    """Deux serveurs uvicorn dans le même processus : MCP (avec le lifespan) et admin (sans)."""
    import contextlib

    import uvicorn

    class _Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[no-untyped-def,override]
            yield  # signaux gérés une seule fois pour les deux serveurs (voir run_servers)

    servers = []
    for port, lifespan in ((settings.server.port, "on"), (settings.server.admin_port, "off")):
        config = uvicorn.Config(
            app,
            host=settings.server.host,
            port=port,
            ssl_certfile=str(cert),
            ssl_keyfile=str(key),
            workers=1,
            lifespan=lifespan,
            proxy_headers=False,
            server_header=False,
            date_header=True,
            log_config=None,
            access_log=True,
            timeout_graceful_shutdown=10,
        )
        config.load()
        config.ssl = ctx  # contexte partagé, durci et rechargeable à chaud (TlsManager)
        servers.append(_Server(config))
    return servers


async def run_servers(servers) -> None:  # type: ignore[no-untyped-def]
    import asyncio
    import signal

    loop = asyncio.get_running_loop()

    def stop() -> None:
        for s in servers:
            if s.should_exit:
                s.force_exit = True
            s.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    await asyncio.gather(*(s.serve() for s in servers))


def cmd_serve(args: argparse.Namespace) -> int:
    import asyncio

    from kura.app import create_app
    from kura.tlsmanager import TlsError, TlsManager

    settings = load_settings()
    setup_logging()
    tls = TlsManager(settings)
    try:
        cert, key = tls.ensure()
        ctx = tls.context()
    except TlsError as e:
        print(f"TLS obligatoire : {e}", file=sys.stderr)
        return 2
    servers = build_servers(settings, create_app(settings, tls=tls), ctx, cert, key)
    asyncio.run(run_servers(servers))
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    settings = load_settings()
    db = Database(settings.storage.db_path)
    applied = db.migrate(backup_dir=settings.storage.data_dir)
    print(f"Schéma à jour (version {db.schema_version()}); migrations appliquées : {applied or 'aucune'}")
    return 0


def cmd_dev_cert(args: argparse.Namespace) -> int:
    from kura.tlsutil import write_self_signed

    cert, key = write_self_signed(Path(args.out), args.host or ["localhost", "127.0.0.1"], days=args.days)
    print(f"Certificat AUTO-SIGNÉ de développement : {cert} / {key} (ne pas utiliser en production)")
    return 0


def _admin_security(settings):  # type: ignore[no-untyped-def]
    from kura.admin.security import AdminSecurity, load_or_create_key

    return AdminSecurity(_db(settings), settings.admin, load_or_create_key(settings.storage.data_dir / "session.key"))


def _audit_cli(settings, action: str, **args: object) -> None:  # type: ignore[no-untyped-def]
    from kura.audit import Audit

    Audit(_db(settings)).admin(action, "ok", ip="cli", **args)


def cmd_admin_set_password(args: argparse.Namespace) -> int:
    import getpass

    from kura.admin.security import PasswordPolicyError

    settings = load_settings()
    sec = _admin_security(settings)
    if not sys.stdin.isatty() and not args.stdin:
        print("Saisie masquée requise (terminal interactif : docker exec -it ...).", file=sys.stderr)
        return 2
    if args.stdin:
        pw1 = sys.stdin.readline().rstrip("\n")
        pw2 = pw1
    else:
        pw1 = getpass.getpass("Nouveau mot de passe admin : ")
        pw2 = getpass.getpass("Confirmation : ")
    if pw1 != pw2:
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1
    try:
        sec.set_password(pw1)
    except PasswordPolicyError as e:
        print(str(e), file=sys.stderr)
        return 1
    _audit_cli(settings, "password_set_cli")
    print("Mot de passe admin défini ; toutes les sessions ont été fermées.")
    return 0


def cmd_admin_reset_totp(args: argparse.Namespace) -> int:
    settings = load_settings()
    sec = _admin_security(settings)
    sec.disable_totp()
    sec.db.execute("DELETE FROM admin_sessions")
    _audit_cli(settings, "totp_reset_cli")
    print("TOTP désactivé ; sessions fermées. Le réactiver depuis Paramètres.")
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    from kura.tokens import TokenStore

    settings = load_settings()
    db = _db(settings)
    store = TokenStore(db)
    action = args.token_cmd
    if action == "list":
        rows = store.list()
        print(f"{'NOM':<28} {'STATUT':<10} {'PRÉFIXE':<10} {'RÔLES':<40} DERNIER USAGE")
        for t in rows:
            roles = ", ".join(
                r[0]
                for r in db.fetchall(
                    "SELECT r.name FROM token_roles tr JOIN roles r ON r.id = tr.role_id WHERE tr.token_id=? "
                    "ORDER BY r.name",
                    (t["id"],),
                )
            )
            print(
                f"{t['name']:<28} {t['status']:<10} {t['token_prefix']:<10} {roles or '(aucun)':<40} "
                f"{t['last_used_at'] or '—'}"
            )
        return 0
    row = store.by_name(args.name)
    if row is None:
        print(f"jeton inconnu : {args.name}", file=sys.stderr)
        return 1
    if action == "revoke":
        store.revoke(row["id"])
    elif action == "suspend" and not store.suspend(row["id"], "admin"):
        print(f"jeton non actif ({row['status']})", file=sys.stderr)
        return 1
    elif action == "reactivate" and not store.reactivate(row["id"]):
        print(f"jeton non suspendu ({row['status']})", file=sys.stderr)
        return 1
    _audit_cli(settings, f"token_{action}", token_id=row["id"], name=row["name"])
    print(f"{args.name} : {store.get(row['id'])['status']}")  # type: ignore[index]
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    from kura.services import build_services

    svc = build_services(load_settings())
    stats = svc.indexer.rebuild()
    print(f"Index reconstruit : {stats}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from kura.check import FAIL, run_checks

    findings = run_checks(load_settings())
    for f in findings:
        print(f.line())
    failed = any(f.level == FAIL for f in findings)
    print("ÉCHEC" if failed else "OK")
    return 1 if failed else 0


def cmd_backup(args: argparse.Namespace) -> int:
    from kura.backup import BackupError, run_backup
    from kura.services import build_services

    svc = build_services(load_settings())
    try:
        res = run_backup(svc)
    except BackupError as e:
        svc.alerts.raise_alert("backup_failure", f"sauvegarde en échec : {e}", dedupe=True)
        print(f"Sauvegarde refusée : {e}", file=sys.stderr)
        return 1
    svc.audit.admin("backup", "ok", ip="cli", files=sorted(res.files), encrypted=res.encrypted)
    print(f"Sauvegarde {'chiffrée' if res.encrypted else 'EN CLAIR'} : {res.path} ({', '.join(sorted(res.files))})")
    if res.pruned:
        print(f"Supprimées (rétention) : {', '.join(res.pruned)}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    from kura.backup import BackupError, run_restore

    try:
        out = run_restore(Path(args.source), Path(args.target), Path(args.identity) if args.identity else None)
    except (BackupError, OSError, subprocess.CalledProcessError) as e:
        print(f"Restauration impossible : {e}", file=sys.stderr)
        return 1
    for k, v in out.items():
        print(f"{k:<7} → {v}")
    print("Ensuite : pointer data_dir / git_dir / config vers ces dossiers, puis `kura check`.")
    return 0


def cmd_selftest_fs(args: argparse.Namespace) -> int:
    from kura.selftest import SelftestError, run_selftest

    try:
        rep = run_selftest(
            Path(args.dir),
            rounds=args.rounds,
            host_timeout=args.timeout,
            git_dir=Path(args.git_dir) if args.git_dir else None,
            rescan_copy=Path(args.rescan_copy) if args.rescan_copy else None,
            wait=args.wait,
        )
    except SelftestError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(rep.text())
    print("T-FS : ÉCHEC → pas de mise en service (cf. deploy/README.md §4)" if rep.failed else "T-FS : OK")
    return 1 if rep.failed else 0


def cmd_admin_unlock(args: argparse.Namespace) -> int:
    settings = load_settings()
    db = _db(settings)
    n = db.execute("DELETE FROM login_attempts").rowcount
    _audit_cli(settings, "login_unlock_cli", cleared=n)
    print(f"Verrouillages de connexion levés ({n} tentative(s) effacée(s)).")
    return 0


def cmd_admin_network_off(args: argparse.Namespace) -> int:
    """Secours (E76) : coupe les contrôles IP applicatifs réglés dans l'admin, sans redémarrage."""
    settings = load_settings()
    db = _db(settings)
    db.set_setting("ip_controls", False)
    _audit_cli(settings, "ip_controls_off_cli")
    print("Contrôles IP applicatifs désactivés (effet immédiat). Les réactiver : Administration › Réglages › Réseau.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kura", description="Kura — passerelle MCP du vault Perso")
    p.add_argument("--version", action="version", version=f"kura {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="Lance le serveur (TLS obligatoire)")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("migrate", help="Applique les migrations SQLite")
    sp.set_defaults(func=cmd_migrate)

    sp = sub.add_parser("dev-cert", help="Génère un certificat auto-signé (dev/tests uniquement)")
    sp.add_argument("--out", required=True)
    sp.add_argument("--host", action="append")
    sp.add_argument("--days", type=int, default=30)
    sp.set_defaults(func=cmd_dev_cert)

    adm = sub.add_parser("admin", help="Compte d'administration").add_subparsers(dest="admin_cmd", required=True)
    sp = adm.add_parser("set-password", help="Définit le mot de passe admin (saisie masquée)")
    sp.add_argument("--stdin", action="store_true", help="lire le mot de passe sur stdin (scripts de test)")
    sp.set_defaults(func=cmd_admin_set_password)
    sp = adm.add_parser("reset-totp", help="Désactive le TOTP (secours)")
    sp.set_defaults(func=cmd_admin_reset_totp)
    sp = adm.add_parser("unlock", help="Lève le verrouillage de la connexion admin (secours)")
    sp.set_defaults(func=cmd_admin_unlock)
    sp = adm.add_parser("network-off", help="Désactive les contrôles IP applicatifs (secours)")
    sp.set_defaults(func=cmd_admin_network_off)

    tok = sub.add_parser("token", help="Jetons (secours si l'UI est inaccessible)").add_subparsers(
        dest="token_cmd", required=True
    )
    tok.add_parser("list", help="Liste les jetons").set_defaults(func=cmd_token)
    for name, help_ in (("revoke", "Révoque définitivement"), ("suspend", "Suspend"), ("reactivate", "Réactive")):
        sp = tok.add_parser(name, help=help_)
        sp.add_argument("name")
        sp.set_defaults(func=cmd_token)

    idx = sub.add_parser("index", help="Index").add_subparsers(dest="index_cmd", required=True)
    idx.add_parser("rebuild", help="Reconstruit l'index complet").set_defaults(func=cmd_index)

    sub.add_parser("check", help="Vérifie config, droits, vault, git, base, TLS").set_defaults(func=cmd_check)
    sub.add_parser("backup", help="Sauvegarde chiffrée (age) vers backup_dir").set_defaults(func=cmd_backup)

    sp = sub.add_parser("restore", help="Restaure une sauvegarde dans un dossier vide")
    sp.add_argument("source", help="dossier de sauvegarde (…/YYYY-MM-DD)")
    sp.add_argument("target", help="dossier cible vide")
    sp.add_argument("--identity", help="fichier d'identité age (clé privée ; jamais en variable d'env)")
    sp.set_defaults(func=cmd_restore)

    st = sub.add_parser("selftest", help="Tests d'environnement").add_subparsers(dest="selftest_cmd", required=True)
    sp = st.add_parser("fs", help="Test T-FS côté conteneur (avec tests/tfs/tfs-host.sh côté hôte)")
    sp.add_argument("--dir", required=True, help="dossier de TEST monté (jamais le vrai vault)")
    sp.add_argument("--git-dir", help="dépôt git de test")
    sp.add_argument("--rescan-copy", help="copie du vault pour mesurer le rescan complet")
    sp.add_argument("--rounds", type=int, default=20)
    sp.add_argument("--timeout", type=float, default=300.0)
    sp.add_argument("--wait", type=float, default=0.0, help="attendre le script hôte jusqu'à N secondes")
    sp.set_defaults(func=cmd_selftest_fs)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)
