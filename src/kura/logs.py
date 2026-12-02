"""Logs applicatifs JSON sur stderr, avec redaction.

Règle (docs/specs/02) : aucun jeton, mot de passe ni contenu de note dans les logs.
- Les jetons ``kura_…``, les en-têtes ``Bearer …`` et les valeurs de paramètres de query string
  sensibles sont masqués dans le message ET dans les champs structurés.
- Les champs ``extra`` dont le nom évoque un secret ou du contenu sont remplacés par ``[REDACTED]``.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any

TOKEN_RE = re.compile(r"kura_[A-Za-z0-9_\-]{8,}")
BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s\"',;]+")
QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:access_token|token|api_key|apikey|key|auth|authorization|password|bearer)=)[^&\s\"']*"
)
COOKIE_RE = re.compile(r"(?i)(kura_session=)[^;\s\"']+")
SENSITIVE_KEYS = re.compile(
    r"(?i)(password|passwd|secret|token(?!_id|_name|_prefix)|authorization|cookie|content|old_text|"
    r"new_text|body|snippet|text|totp|csrf|evidence|description)"
)
REDACTED = "[REDACTED]"

# color_message : doublon ANSI ajouté par uvicorn, sans intérêt en JSON.
_STD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "color_message"}


def redact_text(s: str) -> str:
    s = TOKEN_RE.sub("kura_" + REDACTED, s)
    s = BEARER_RE.sub("Bearer " + REDACTED, s)
    s = QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, s)
    s = COOKIE_RE.sub(lambda m: m.group(1) + REDACTED, s)
    return s


def redact_value(key: str, value: Any) -> Any:
    if SENSITIVE_KEYS.search(key):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(key, v) for v in value]
    return value


class RedactingFilter(logging.Filter):
    """Masque les secrets dans le message formaté, les arguments et les champs extra."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = redact_text(msg)
        record.args = None
        for k, v in list(record.__dict__.items()):
            if k in _STD_ATTRS:
                continue
            record.__dict__[k] = redact_value(k, v)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
        }
        for k, v in record.__dict__.items():
            if k not in _STD_ATTRS and not k.startswith("_"):
                out[k] = redact_value(k, v)
        if record.exc_info:
            # Le type et la pile, jamais le texte brut de l'exception (il peut contenir du contenu).
            etype = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            out["exc_type"] = etype
            out["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(out, ensure_ascii=False, default=str)


_configured = False


def setup_logging(level: str = "INFO", stream: Any = None) -> None:
    """Configure la racine + les loggers uvicorn/mcp pour sortir en JSON redigé."""
    global _configured
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_kura", False):
            root.removeHandler(h)
    handler._kura = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "mcp", "httpx", "httpx2"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    # Les logs DEBUG du SDK MCP contiennent les messages JSON-RPC complets (donc du contenu de
    # note) : jamais en dessous d'INFO, quel que soit le niveau global.
    logging.getLogger("mcp").setLevel(
        max(logging.INFO, logging.getLevelName(level) if isinstance(level, str) else level)
    )
    logging.getLogger("httpx").setLevel("WARNING")
    logging.getLogger("httpx2").setLevel("WARNING")
    _configured = True
