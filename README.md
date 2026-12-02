# Kura (蔵)

Passerelle MCP sécurisée, et **seul** accès des agents IA au vault Obsidian « Perso ». Elle a aussi une interface d'administration web.
Objectif n°1 : empêcher un agent de siphonner les données (deny by default, quotas, coupe-circuit, audit).

- Spécifications : `docs/specs/` (elles font foi).
- Installation (Docker Desktop + Portainer, test T-FS bloquant) : `deploy/README.md`.
- Conformité aux specs : `docs/CONFORMITE.md` ; écarts et choix : `docs/ECARTS.md`.

## Développement

```sh
uv sync                 # Python 3.12, dépendances figées par uv.lock
make test               # ruff + mypy --strict (policy, paths, auth) + pytest + seuils de couverture
make test-container     # construit l'image kura:dev et lance les tests « Conteneur »
uv run kura dev-cert --out /tmp/kura-tls --host localhost   # certificat AUTO-SIGNÉ (dev uniquement)
```

Les tests n'utilisent que des fixtures générées (`tests/vaultgen.py`), jamais un vrai vault.
Le code ne fait aucun appel réseau sortant et n'a aucune télémétrie.
