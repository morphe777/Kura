"""E78 : pied de page de l'admin (version, commit, état du scan de l'index) et fréquence du scan réglable."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from kura import __version__
from kura.admin import core as admin_core
from kura.scheduler import Scheduler, rescan_interval
from kura.util import iso, utcnow
from tests.conftest import make_settings
from tests.helpers import running_app
from tests.test_admin_api import logged_in, settings_body


async def test_e78_status_ok_with_notes_and_interval(env):
    async with running_app(make_settings(env)) as app:
        a = await logged_in(app)
        # la vault de test contient un fichier iCloud non téléchargé : non indexé, donc ✗
        stats = app.state.services.indexer.last_stats
        assert stats.placeholders == ["2. Perso/.Placeholder.md.icloud"]
        assert (await a.get("/status")).json()["index"] | {"last_scan": None} == {
            "state": "ko", "notes": 39, "last_scan": None, "interval_s": 60, "missing": 1, "late": False,
        }  # fmt: skip
        stats.placeholders = []
        d = (await a.get("/status")).json()
        assert d["version"] == __version__ and "commit" in d
        ix = d["index"]
        assert ix["state"] == "ok" and ix["late"] is False and ix["missing"] == 0
        assert ix["notes"] == app.state.services.indexer.counts()["notes"] > 0
        assert ix["interval_s"] == 60 and ix["last_scan"]
        # même version et même commit que /meta : sinon le front propose de recharger
        m = (await a.get("/meta")).json()
        assert (m["version"], m["commit"]) == (d["version"], d["commit"])
        await a.aclose()


async def test_e78_status_ko_when_files_missing_or_scan_late(env):
    async with running_app(make_settings(env)) as app:
        ix = app.state.services.indexer
        a = await logged_in(app)
        ix.last_stats.errors = 2
        ix.last_stats.placeholders = ["a.md"]
        d = (await a.get("/status")).json()["index"]
        assert d["state"] == "ko" and d["missing"] == 3 and d["late"] is False
        ix.last_stats.errors, ix.last_stats.placeholders = 0, []
        ix.last_scan = iso(utcnow() - dt.timedelta(seconds=3 * 60 + 31))
        d = (await a.get("/status")).json()["index"]
        assert d["state"] == "ko" and d["late"] is True and d["missing"] == 0
        ix.last_scan = iso(utcnow() - dt.timedelta(seconds=3 * 60 + 29))
        assert (await a.get("/status")).json()["index"]["state"] == "ok"
        await a.aclose()


async def test_e78_status_pending_before_first_scan(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        svc.indexer.last_scan, svc.indexer.last_stats = None, None
        assert (await a.get("/status")).json()["index"]["state"] == "pending"
        svc.started_at -= 3 * 60 + 31  # démarré depuis longtemps sans aucun scan : en retard
        assert (await a.get("/status")).json()["index"]["state"] == "ko"
        await a.aclose()


async def test_e78_rescan_seconds_editable_and_bounded(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        a = await logged_in(app)
        s = (await a.get("/settings")).json()
        assert s["rescan_seconds"] == 60 and s["rescan_watch"] is False and s["rescan_bounds"] == [5, 3600]
        body = settings_body(admin_allowed_cidrs=[], agent_allowed_cidrs=[])
        assert (await a.put("/settings", body | {"rescan_seconds": "120"})).status_code == 200
        assert svc.runtime.rescan_seconds() == 120
        assert (await a.get("/status")).json()["index"]["interval_s"] == 120
        for bad in ("4", "3601", "0", "abc"):
            r = await a.put("/settings", body | {"rescan_seconds": bad})
            assert r.status_code == 400 and r.json()["code"] == "SETTINGS_INVALID", bad
        assert svc.runtime.rescan_seconds() == 120
        # champ absent : valeur actuelle conservée
        assert (await a.put("/settings", body)).status_code == 200
        assert svc.runtime.rescan_seconds() == 120
        await a.aclose()


def test_e78_rescan_interval_watch_and_config_default(env):
    s = make_settings(env)

    class Rt:
        def rescan_seconds(self) -> int:
            return 42

    assert rescan_interval(s, Rt()) == 42.0  # type: ignore[arg-type]
    w = s.model_copy(deep=True)
    w.vault.watch = True
    assert rescan_interval(w, Rt()) == 600.0  # type: ignore[arg-type]


async def test_e78_live_interval_applies_without_waiting(env):
    """Un intervalle raccourci dans l'admin s'applique sans attendre la fin de l'attente en cours."""
    runs: list[float] = []
    interval = [1000.0]
    sch = Scheduler.__new__(Scheduler)
    task = asyncio.create_task(sch._loop("rescan", lambda: interval[0], lambda: runs.append(1), live=True))
    await asyncio.sleep(0.2)
    interval[0] = 1.0
    for _ in range(40):
        if runs:
            break
        await asyncio.sleep(0.1)
    task.cancel()
    assert runs, "le scan n'a pas tourné après le raccourcissement de l'intervalle"


@pytest.mark.parametrize(
    ("content", "expected"),
    [('{"commit": "3f2a9c1"}', "3f2a9c1"), ('{"commit": ""}', None), ("pas du json", None), (None, None)],
)
def test_e78_build_commit_from_build_json(tmp_path, monkeypatch, content, expected):
    (tmp_path / "web").mkdir()
    if content is not None:
        (tmp_path / "web" / "build.json").write_text(content, encoding="utf-8")
    monkeypatch.setattr(admin_core.resources, "files", lambda _pkg: tmp_path)
    assert admin_core.build_commit() == expected
