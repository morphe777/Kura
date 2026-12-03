# API REST de Kura (0.4)

Pour les processus externes qui ne parlent pas MCP. **Mêmes outils, mêmes droits, même audit** que `/mcp` :
chaque outil est défini une seule fois (`src/kura/api.py`) et servi deux fois (E55).

## Accès

- Port des **agents** (8443, derrière le reverse proxy : `https://kura-mcp.example.test`). Absent du port admin.
- `Authorization: Bearer kura_…` : un jeton créé dans l'admin (jamais dans l'URL : refus `token_in_query`).
- Mêmes contrôles que `/mcp` : `Host`, `Origin`, CIDR (si `trust_source_ip`), débit, quotas, coupe-circuit.

## Routes

| Méthode | Route | Rôle |
|---|---|---|
| `GET` | `/api/v1/tools` | Outils autorisés pour ce jeton, avec le **schéma JSON** de leurs arguments (source de vérité de la doc) |
| `POST` | `/api/v1/tools/<outil>` | Appelle l'outil ; corps JSON = arguments (objet, clés inconnues refusées) |

Réponse : le résultat de l'outil (JSON, identique au texte renvoyé par le MCP), en-tête `X-Request-Id`.

Erreurs : corps `{"error": "<code>", "message": "…", "retry_after": n?}` et statut HTTP :

| Code | HTTP |
|---|---|
| `invalid_argument`, `invalid_path` | 400 |
| `unauthorized` | 401 (+ `WWW-Authenticate: Bearer`) |
| `forbidden`, `suspended` | 403 |
| `not_found` (y compris « invisible pour ce jeton ») | 404 |
| `conflict` (etag périmé) | 409 |
| `rate_limited` | 429 (+ `Retry-After`) |
| `internal` | 500 |

## Exemples

```sh
TOKEN=kura_xxx   # jeton de l'admin, à garder hors de l'historique du shell
curl -s -H "Authorization: Bearer $TOKEN" https://kura-mcp.example.test/api/v1/tools

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "pare-feu", "limit": 5}' https://kura-mcp.example.test/api/v1/tools/search_notes

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "Idée", "content": "…", "sensitivity": "technical", "folder": "1. Projects/Genki"}' \
  https://kura-mcp.example.test/api/v1/tools/create_note
```

## Outils (0.4)

`whoami`, `get_guide`, `list_categories`, `list_folders`, `search_notes`, `list_notes`, `read_note`,
`edit_note`, `replace_section`, `append_to_note`, `update_frontmatter`, `create_note` (`folder` : dossier
choisi avec `list_folders`), `flag_conflict`. Arguments exacts : `GET /api/v1/tools`.
