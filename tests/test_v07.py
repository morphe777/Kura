"""0.7 : page Administration refondue (E74), sources ajoutées depuis l'admin (E75), contrôles IP (E76)."""

from __future__ import annotations

from tests.conftest import make_settings
from tests.helpers import running_app
from tests.test_admin import logged_in, page_csrf

BOT = "123456789:" + "A" * 35


def settings_form(csrf: str, **over: str) -> dict[str, str]:
    form = {
        "csrf_token": csrf,
        "inbox_dir": "0. Inbox-Agents",
        "inbox_alert_threshold": "20",
        "extra_excludes": "",
        "agent_allowed_cidrs": "198.51.100.0/24",
        "admin_allowed_cidrs": "198.51.100.0/24",
        "auto_frontmatter_shown": "1",
        "protected_fields": "",
        **{k: "100" for k in ("rate_per_min", "rate_per_day", "bytes_per_hour", "breaker_notes")},
        "breaker_window_min": "10",
        "audit_retention_days": "365",
        "telegram_shown": "1",
        "report_weekday": "0",
        "report_hour": "9",
    }
    return form | over


async def test_e74_settings_page_one_form_one_save_button(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        r = await c.get("/admin/settings")
        assert r.status_code == 200
        html = r.text
        # un seul formulaire de réglages, un seul bouton Enregistrer, collé en bas (savebar)
        assert html.count("<form") == 2  # réglages + déconnexion
        assert html.count(">Enregistrer</button>") == 1 and 'class="savebar"' in html
        for section in ("vault", "front-matter", "notifications", "sources", "reseau", "quotas"):
            assert f'id="{section}"' in html and f'href="#{section}"' in html
        # mot de passe, TOTP, sessions : page Compte
        assert "Sessions actives" not in html and 'href="/admin/settings/account"' in html
        r = await c.get("/admin/settings/account")
        assert r.status_code == 200
        assert "Sessions actives" in r.text and "Mot de passe" in r.text and "TOTP" in r.text
        assert 'aria-current="page">Compte' in r.text and 'aria-current="page">Administration' in r.text
        # la bulle « i » n'arrête pas la touche TAB (skill interface)
        assert 'class="info" tabindex="-1"' in html
        await c.aclose()


async def test_e74_single_save_also_saves_telegram(env):
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings")
        form = settings_form(csrf, rate_per_min="42", telegram_chat_id="42", telegram_bot_token=BOT,
                             telegram_enabled="on", report_hour="18")  # fmt: skip
        r = await c.post("/admin/settings", data=form)
        assert r.status_code == 303 and r.headers["location"] == "/admin/settings?ok=saved"
        cfg = app.state.notifier.config()
        assert svc.runtime.default_limits().rate_per_min == 42
        assert cfg.enabled and cfg.chat_id == "42" and cfg.hour == 18 and cfg.has_token
        # jeton laissé vide = inchangé ; Telegram décoché = désactivé
        form = settings_form(csrf, telegram_chat_id="42")
        assert (await c.post("/admin/settings", data=form)).status_code == 303
        cfg = app.state.notifier.config()
        assert not cfg.enabled and cfg.has_token
        await c.aclose()


async def test_e74_single_save_is_all_or_nothing(env):
    """Un réglage Telegram invalide annule aussi les autres réglages du même envoi."""
    async with running_app(make_settings(env)) as app:
        svc = app.state.services
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings")
        before = svc.runtime.default_limits().rate_per_min
        r = await c.post("/admin/settings", data=settings_form(csrf, rate_per_min="7", telegram_chat_id="pas valide"))
        assert r.status_code == 400 and "Telegram" in r.text
        assert svc.runtime.default_limits().rate_per_min == before
        assert svc.db.get_setting("rate_per_min") is None
        await c.aclose()


async def test_e74_account_actions_return_to_account_page(env):
    async with running_app(make_settings(env)) as app:
        c = await logged_in(app)
        csrf = await page_csrf(c, "/admin/settings/account")
        r = await c.post("/admin/settings/totp/start", data={"csrf_token": csrf})
        assert r.status_code == 200 and "activation en cours" in r.text and "Sessions actives" in r.text
        r = await c.post("/admin/settings/password", data={"csrf_token": csrf, "old": "faux", "new": "x" * 20,
                                                           "confirm": "x" * 20})  # fmt: skip
        assert r.status_code == 400 and "Sessions actives" in r.text
        await c.aclose()
