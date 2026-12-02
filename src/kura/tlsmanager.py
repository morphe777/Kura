"""Certificat TLS du serveur : fourni (PKI) ou AUTO-SIGNÉ géré par Kura, renouvelé sans intervention.

- ``tls_cert``/``tls_key`` absents de la config → certificat auto-signé dans ``<data_dir>/tls``
  (volume interne, jamais dans /config), valable ``SELF_SIGNED_DAYS`` jours, régénéré dès qu'il
  expire dans moins de ``RENEW_BEFORE_DAYS`` jours ou que la liste des noms change.
- Certificat fourni → utilisé tel quel ; s'il est remplacé sur disque (renouvellement PKI), il est
  rechargé automatiquement.
- Rechargement à chaud : ``SSLContext.load_cert_chain`` sur les contextes en service ; les nouvelles
  connexions utilisent le nouveau certificat, sans redémarrage.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import shutil
import ssl
import tempfile
from pathlib import Path

from cryptography import x509

from kura.config import Settings
from kura.tlsutil import cert_info, harden_server_context, write_self_signed

log = logging.getLogger("kura.tls")
SELF_SIGNED_DAYS = 365
RENEW_BEFORE_DAYS = 30


class TlsError(Exception):
    pass


class TlsManager:
    def __init__(self, settings: Settings) -> None:
        self.server = settings.server
        self.auto = settings.server.tls_cert is None
        if self.auto:
            d = Path(settings.storage.data_dir) / "tls"
            self.cert, self.key = d / "server.pem", d / "server-key.pem"
        else:
            assert settings.server.tls_cert is not None and settings.server.tls_key is not None
            self.cert, self.key = Path(settings.server.tls_cert), Path(settings.server.tls_key)
        self._contexts: list[ssl.SSLContext] = []
        self._loaded_stamp: tuple[float, float] | None = None

    # -- état -----------------------------------------------------------------------------
    def _stamp(self) -> tuple[float, float]:
        return (self.cert.stat().st_mtime, self.key.stat().st_mtime)

    def needs_renewal(self, now: dt.datetime | None = None) -> str | None:
        """Raison de régénérer le certificat auto-signé, ou None."""
        if not self.auto:
            return None
        if not (self.cert.is_file() and self.key.is_file()):
            return "absent"
        try:
            cert = x509.load_pem_x509_certificate(self.cert.read_bytes())
        except ValueError:
            return "illisible"
        now = now or dt.datetime.now(dt.UTC)
        if cert.not_valid_after_utc - now < dt.timedelta(days=RENEW_BEFORE_DAYS):
            return "expiration proche"
        san = {s.lower() for s in cert_info(self.cert)["san"]}  # type: ignore[union-attr]
        if any(h.lower() not in san for h in self.server.self_signed_names()):
            return "noms modifiés"
        return None

    def _generate(self) -> None:
        self.cert.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.cert.parent, 0o700)
        tmp = Path(tempfile.mkdtemp(prefix=".tls-", dir=self.cert.parent))
        try:
            c, k = write_self_signed(tmp, self.server.self_signed_names(), days=SELF_SIGNED_DAYS)
            os.replace(k, self.key)
            os.replace(c, self.cert)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def ensure(self) -> tuple[Path, Path]:
        """Garantit un certificat utilisable (génère l'auto-signé si besoin). Lève TlsError sinon."""
        reason = self.needs_renewal()
        if reason:
            self._generate()
            log.info("tls_self_signed_generated", extra={"reason": reason, "days": SELF_SIGNED_DAYS})
        if not (self.cert.is_file() and self.key.is_file()):
            raise TlsError(f"certificat ou clé introuvable ou illisible ({self.cert}, {self.key})")
        return self.cert, self.key

    # -- contextes ------------------------------------------------------------------------
    def context(self) -> ssl.SSLContext:
        ctx = harden_server_context(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER))
        try:
            ctx.load_cert_chain(str(self.cert), str(self.key))
        except (OSError, ssl.SSLError) as e:
            raise TlsError(f"certificat ou clé inutilisables ({type(e).__name__}) : {self.cert}") from e
        self._contexts.append(ctx)
        self._loaded_stamp = self._stamp()
        return ctx

    def maybe_renew(self) -> bool:
        """Tâche quotidienne : régénère l'auto-signé ou recharge un certificat fourni remplacé."""
        changed = False
        reason = self.needs_renewal()
        if reason:
            self._generate()
            log.info("tls_self_signed_renewed", extra={"reason": reason})
            changed = True
        elif self.cert.is_file() and self.key.is_file() and self._stamp() != self._loaded_stamp:
            changed = True
        if changed:
            for ctx in self._contexts:
                ctx.load_cert_chain(str(self.cert), str(self.key))
            self._loaded_stamp = self._stamp()
            log.info("tls_reloaded", extra={"auto": self.auto})
        return changed

    def describe(self) -> dict[str, object]:
        info: dict[str, object] = {"auto": self.auto, "cert": str(self.cert)}
        if self.cert.is_file():
            info |= cert_info(self.cert)
        return info
