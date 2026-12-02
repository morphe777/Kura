"""Logs applicatifs : JSON, sans jeton, mot de passe ni contenu de note."""

from __future__ import annotations

import io
import json
import logging

import pytest

from kura.logs import JsonFormatter, RedactingFilter, redact_text, setup_logging
from tests.conftest import make_settings
from tests.helpers import call, make_token, mcp_client, rpc, running_app


@pytest.fixture
def captured():
    buf = io.StringIO()
    setup_logging("DEBUG", stream=buf)
    yield buf
    setup_logging("INFO")


def test_redact_text_patterns():
    tok = "kura_" + "A" * 43
    s = redact_text(f"GET /mcp?access_token={tok}&x=1 Authorization: Bearer {tok} cookie kura_session=abcdef")
    assert tok not in s and "abcdef" not in s
    assert "Bearer [REDACTED]" in s


def test_filter_redacts_args_and_extras(captured):
    tok = "kura_" + "B" * 43
    log = logging.getLogger("kura.test")
    log.info("token %s", tok, extra={"password": "hunter2hunter2", "content": "texte de note", "path": "a.md"})
    log.info("plain", extra={"nested": {"token": tok, "ok": 1}})
    try:
        raise ValueError(f"boom {tok}")
    except ValueError:
        log.exception("failure")
    out = captured.getvalue()
    assert tok not in out and "hunter2hunter2" not in out and "texte de note" not in out
    lines = [json.loads(line) for line in out.splitlines()]
    assert lines[0]["path"] == "a.md" and lines[0]["password"] == "[REDACTED]"
    assert lines[2]["exc_type"] == "ValueError"


def test_formatter_is_json():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "msg %s", ("a",), None)
    RedactingFilter().filter(rec)
    d = json.loads(JsonFormatter().format(rec))
    assert d["msg"] == "msg a" and d["level"] == "info"


async def test_no_secret_or_content_in_logs_during_session(env, captured):
    async with running_app(make_settings(env)) as app:
        _, tok = make_token(app, sensitivities=["technical", "health"], can_write=True)
        async with mcp_client(app, tok) as c:
            await call(c, "read_note", path=env.files["health"])
            await call(c, "search_notes", query="zorglubine")
            err, d = await call(c, "read_note", path=env.files["genki"])
            await call(
                c,
                "edit_note",
                path=env.files["genki"],
                old_text="kumquat",
                new_text="pamplemousse",
                expected_etag=d["etag"],
            )
            await call(c, "read_note", path=12)
        await rpc(app, None, "tools/list", query=f"?token={tok}")
        await rpc(app, tok[:-1] + "x", "tools/list")
        logging.getLogger("uvicorn.access").info('127.0.0.1 - "POST /mcp?access_token=%s HTTP/1.1" 400', tok)
    out = captured.getvalue()
    assert out
    assert tok not in out and tok[5:] not in out
    for content in ("zorglubine", "kumquat", "pamplemousse", "Préambule", "élevé"):
        assert content not in out
    for line in out.splitlines():
        json.loads(line)
