# API REST de Kura (0.6)

Pour les processus externes qui ne parlent pas MCP. **Mêmes outils, mêmes droits, même audit** que `/mcp` :
chaque outil est défini une seule fois (`src/kura/api.py`) et servi deux fois (E55).

## Accès

- Port des **agents** (8443, derrière le reverse proxy : `https://kura-mcp.example.lan`). Absent du port admin.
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
curl -s -H "Authorization: Bearer $TOKEN" https://kura-mcp.example.lan/api/v1/tools

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "pare-feu", "limit": 5}' https://kura-mcp.example.lan/api/v1/tools/search_notes

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "Idée", "content": "…", "folder": "1. Projects/Genki"}' \
  https://kura-mcp.example.lan/api/v1/tools/create_note
```

## Outils (0.6)

Proposés selon les droits du jeton (rôles, E61). Arguments exacts : `GET /api/v1/tools`. Ce que chaque outil
fait et ne fait pas : `get_coherence_rules` et `docs/COHERENCE.md`.

| Groupe | Outils |
|---|---|
| Toujours | `whoami`, `get_guide`, `get_coherence_rules`, `list_categories`, `list_folders` |
| Lecture | `search_notes`, `list_notes`, `read_note`, `list_changes`, `backlinks`, `broken_links`, `flag_conflict` |
| Écriture (corps) | `edit_note`, `replace_section`, `append_to_note` |
| Métadonnées (front matter hors `kura_*`) | `update_frontmatter` (toute clé libre, ex. `due`, `priority`) |
| Création | `create_note` (`folder` : dossier choisi avec `list_folders` ; la catégorie est **héritée** du dossier ; `frontmatter` : clés libres en plus) |
| Déplacement | `move_note` (même source ; renommer = déplacer) |
| Suppression | `delete_note` (corbeille `.trash/` de la source) |
| Classement (classifier, jeton dédié) | `list_notes_index`, `set_classification`, `set_folder_category` |

Front matter (E62, E70) :
- Toute clé `kura_*` appartient à Kura : `kura_id`, `kura_category`, `kura_agent_edit`, `kura_last_editor`,
  `kura_author` (`ai` = créée par un agent ; absente = créée par un humain), et le classement
  (`kura_category`, `kura_confidence`, `kura_class_source` = `classifier` | `human`, `kura_classified_at`).
- Kura écrit `created`, `updated` (`JJ-MM-AAAA HH:mm`) et `kura_last_editor` à chaque écriture d'un agent ;
  jamais lors d'un classement. Les champs protégés (`kura_*`, `created`, `updated`, anciennes clés, champs en
  plus de l'administration) sont refusés.
- `read_note` renvoie `category` (catégorie qui fait foi) et le front matter **sans** les clés `kura_*`.

Classifier (E70) :
- `list_notes_index(cursor?, limit?)` : par note `path`, `hash`, `category`, `class_source`, `author`, `mtime`,
  `replaced_by`, `to_classify` (sans catégorie, hors catalogue ou catégorie remplacée).
- `hash` = SHA-256 du front matter **sans** les clés `kura_*` (normalisé) et du corps : poser le classement ne
  le change pas ; toute autre modification le change.
- `set_classification(path, category, confidence, source, expected_hash)` : écrit seulement les quatre clés
  du classement. Refus : `conflict` (hash différent), `invalid_argument` (catégorie inconnue ou remplacée,
  confiance hors 0..1, source inconnue), `forbidden` (classement `human` existant et `source = classifier`).

---

# API de l'administration (0.8, E77)

Utilisée par le front d'administration (`web/`) ; **pas** pour les agents (un jeton `Bearer` y est refusé).
Description complète en **OpenAPI 3** : `GET /admin/api/v1/openapi.json` (session requise).

## Accès

- Port **admin** (8444), préfixe **`/admin/api/v1`**. Absente du port des agents.
- Session par cookie `kura_session` (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/admin`), ouverte par
  `POST /auth/login` (+ `POST /auth/totp` si le TOTP est actif).
- **Écritures** (`POST`, `PUT`, `PATCH`, `DELETE`) : `Content-Type: application/json` obligatoire (sinon 415) et
  en-tête **`X-CSRF-Token`** = `csrf` de la session (`GET /auth/session`) ; pour `POST /auth/login`, le
  `login_csrf` de `GET /auth/session` (lié au cookie `kura_login_nonce`). Une `Origin` présente doit être autorisée.
- Mêmes gardes que l'interface : `Host` (421), `Authorization` (403), CIDR admin si les contrôles IP sont
  appliqués (403), verrouillage progressif (429), audit de chaque action.

Erreurs : `{"code": "<CODE>", "message": "…", "details": …?}`, par ex. `VALIDATION_ERROR` (400),
`UNAUTHENTICATED` (401), `CSRF_REJECTED` (403), `NOT_FOUND` (404), `JSON_REQUIRED` (415), `LOCKED` (429).

## Routes

| Domaine | Routes |
|---|---|
| Session | `GET /auth/session`, `POST /auth/login`, `POST /auth/totp`, `POST /auth/logout` |
| Référentiel | `GET /meta` (version, commit, fuseau, textes d'aide, libellés), `GET /status` (pied de page : version, commit, état du scan de l'index, E78), `GET /openapi.json` |
| Tableau de bord | `GET /dashboard?p=24h\|7d`, `POST /alerts/{id}/ack` |
| Catégories | `GET /categories`, `POST /categories`, `PUT /categories/{name}`, `DELETE /categories/{name}` |
| Rôles | `GET /roles`, `POST /roles`, `PUT /roles/{id}`, `DELETE /roles/{id}` |
| Jetons | `GET /tokens`, `GET /tokens/form`, `POST /tokens` (secret renvoyé **une seule fois**), `GET\|PUT /tokens/{id}`, `POST /tokens/{id}/{suspend\|reactivate\|revoke\|rotate}`, `DELETE /tokens/{id}` (révoqué seulement), `GET /tokens/{id}/preview` |
| Audit | `GET /audit`, `GET /audit/export.csv`, `GET /audit/{id}`, `GET /commits/{sha}?path=` |
| Vault | `GET /unclassified`, `GET /conflicts?status=`, `PATCH /conflicts/{id}`, `GET /folders`, `PUT /folders` |
| Réglages | `GET\|PUT /settings` (tout ou rien), `PUT /settings/telegram`, `POST /settings/telegram/{test\|report\|forget}`, `DELETE /settings/sources/{name}` |
| Compte | `GET /account`, `POST /account/password`, `POST /account/totp/{start\|confirm\|disable}`, `DELETE /account/sessions/{id}` |

```sh
# Exemple (navigateur ou client avec jar de cookies) : état de la session
curl -k -c jar -b jar https://kura.example.lan/admin/api/v1/auth/session
```
