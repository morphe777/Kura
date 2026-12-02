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
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)
