"""CLI ``kura`` (secours local, cf. docs/specs/05)."""

from __future__ import annotations

import argparse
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


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from kura.app import create_app
    from kura.tlsutil import harden_server_context

    settings = load_settings()
    setup_logging()
    cert, key = settings.server.tls_cert, settings.server.tls_key
    if not (Path(cert).is_file() and Path(key).is_file()):
        print(f"TLS obligatoire : certificat ou clé introuvable ({cert}, {key})", file=sys.stderr)
        return 2
    config = uvicorn.Config(
        create_app(settings),
        host=settings.server.host,
        port=settings.server.port,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        workers=1,
        proxy_headers=False,
        server_header=False,
        date_header=True,
        log_config=None,
        access_log=True,
        timeout_graceful_shutdown=10,
    )
    config.load()
    assert config.ssl is not None
    harden_server_context(config.ssl)
    server = uvicorn.Server(config)
    server.run()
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
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)
