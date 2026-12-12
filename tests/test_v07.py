"""0.7 : page Administration refondue (E74), sources ajoutées depuis l'admin (E75), contrôles IP (E76)."""

from __future__ import annotations

from tests.conftest import make_settings
from tests.helpers import running_app


def test_e76_forwarded_ip_rules():
    from kura.auth import forwarded_ip

    trusted = ["192.168.65.1"]
    # connexion directe (pas un proxy de confiance) : l'en-tête est ignoré
    assert forwarded_ip("198.51.100.50", "10.0.0.1", trusted) == "198.51.100.50"
    # via le proxy : dernière adresse hors proxys ; une valeur écrite par le client (à gauche) est ignorée
    assert forwarded_ip("192.168.65.1", "1.2.3.4, 198.51.100.20", trusted) == "198.51.100.20"
    assert forwarded_ip("192.168.65.1", "198.51.100.20, 192.168.65.1", trusted) == "198.51.100.20"
    # aucun proxy déclaré, en-tête absent, ou entrée illisible : IP de la connexion
    assert forwarded_ip("192.168.65.1", "198.51.100.20", []) == "192.168.65.1"
    assert forwarded_ip("192.168.65.1", None, trusted) == "192.168.65.1"
    assert forwarded_ip("192.168.65.1", "pas-une-ip", trusted) == "192.168.65.1"
    assert forwarded_ip("192.168.65.1", "192.168.65.1", trusted) == "192.168.65.1"
    assert forwarded_ip(None, "1.2.3.4", trusted) is None
    # CIDR accepté pour les proxys, IPv6 lue
    assert forwarded_ip("10.0.0.7", "fd00::5", ["10.0.0.0/24"]) == "fd00::5"


GW = "10.9.9.1"  # passerelle Docker vue par le conteneur (inventée)


async def test_e76_cli_network_off_acts_without_restart(env, monkeypatch, capsys):
    from kura import cli

    settings = make_settings(env)
    async with running_app(settings) as app:
        svc = app.state.services
        svc.runtime.validate_and_save({"ip_controls": True})
        assert svc.runtime.trust_source_ip is True
        monkeypatch.setenv("KURA_STORAGE__DATA_DIR", str(settings.storage.data_dir))
        assert cli.main(["admin", "network-off"]) == 0
        assert svc.runtime.trust_source_ip is False  # lu en base : effet immédiat
        assert "désactivés" in capsys.readouterr().out
        actions = {r[0] for r in svc.db.fetchall("SELECT tool_or_action FROM audit_log")}
        assert "ip_controls_off_cli" in actions
