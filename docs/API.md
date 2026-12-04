# API REST de Kura (0.5)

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
  -d '{"title": "Idée", "content": "…", "folder": "1. Projects/Genki"}' \
  https://kura-mcp.example.test/api/v1/tools/create_note
```

## Outils (0.5)

Proposés selon les droits du jeton (rôles, E61). Arguments exacts : `GET /api/v1/tools`. Ce que chaque outil
fait et ne fait pas : `get_coherence_rules` et `docs/COHERENCE.md`.

| Groupe | Outils |
|---|---|
| Toujours | `whoami`, `get_guide`, `get_coherence_rules`, `list_categories`, `list_folders` |
| Lecture | `search_notes`, `list_notes`, `read_note`, `list_changes`, `backlinks`, `broken_links`, `flag_conflict` |
| Écriture | `edit_note`, `replace_section`, `append_to_note`, `update_frontmatter` |
| Création | `create_note` (`folder` : dossier choisi avec `list_folders` ; la catégorie est **héritée** du dossier) |
| Déplacement | `move_note` (même source ; renommer = déplacer) |
| Suppression | `delete_note` (corbeille `.trash/` de la source) |
| Classement (classifier) | `set_category`, `set_folder_category` |

Kura écrit `created`, `updated` (`JJ-MM-AAAA HH:mm`) et `updated_by` ; les champs protégés sont refusés (E62).
