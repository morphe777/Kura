# Kura REST API (0.6)

For external processes that do not speak MCP. **Same tools, same rights, same audit** as `/mcp`:
each tool is defined once (`src/kura/api.py`) and served twice.

## Access

- **Agent** port (8443, behind the reverse proxy: `https://kura-mcp.example.test`). Not on the admin port.
- `Authorization: Bearer kura_…`: a token created in the admin (never in the URL: refused with `token_in_query`).
- Same checks as `/mcp`: `Host`, `Origin`, CIDR (if `trust_source_ip`), rate, quotas, circuit breaker.

## Routes

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/api/v1/tools` | Tools allowed for this token, with the **JSON schema** of their arguments (source of truth for the docs) |
| `POST` | `/api/v1/tools/<tool>` | Calls the tool; JSON body = arguments (object, unknown keys refused) |

Response: the tool result (JSON, identical to the text returned over MCP), header `X-Request-Id`.

Errors: body `{"error": "<code>", "message": "…", "retry_after": n?}` and HTTP status:

| Code | HTTP |
|---|---|
| `invalid_argument`, `invalid_path` | 400 |
| `unauthorized` | 401 (+ `WWW-Authenticate: Bearer`) |
| `forbidden`, `suspended` | 403 |
| `not_found` (including "invisible to this token") | 404 |
| `conflict` (stale etag) | 409 |
| `rate_limited` | 429 (+ `Retry-After`) |
| `internal` | 500 |

## Examples

```sh
TOKEN=kura_xxx   # token from the admin, keep it out of your shell history
curl -s -H "Authorization: Bearer $TOKEN" https://kura-mcp.example.test/api/v1/tools

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "firewall", "limit": 5}' https://kura-mcp.example.test/api/v1/tools/search_notes

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "Idea", "content": "…", "folder": "1. Projects/Genki"}' \
  https://kura-mcp.example.test/api/v1/tools/create_note
```

## Tools (0.6)

Offered according to the token's rights (roles). Exact arguments: `GET /api/v1/tools`. What each tool does
and does not do: the `get_coherence_rules` tool.

| Group | Tools |
|---|---|
| Always | `whoami`, `get_guide`, `get_coherence_rules`, `list_categories`, `list_folders` |
| Read | `search_notes`, `list_notes`, `read_note`, `list_changes`, `backlinks`, `broken_links`, `flag_conflict`, `search_archives`, `get_template`, `list_projects`, `git_status` |
| Write (body) | `edit_note`, `replace_section`, `append_to_note` |
| Metadata (front matter except `kura_*`) | `update_frontmatter` (any free key, e.g. `due`, `priority`) |
| Create | `create_note` (`folder`: chosen with `list_folders`; the category is **inherited** from the folder; `frontmatter`: extra free keys) |
| Projects (create + read + tree capability) | `create_project` |
| Move | `move_note` (same source), `rename_note` (also needs metadata), `rename_folder` (also needs the tree capability) |
| Delete | `delete_note` (the source's `.trash/` folder) |
| Classification (classifier, dedicated token) | `list_notes_index`, `set_classification`, `set_folder_category` |

Searching:
- `search_notes`: active notes only (archives excluded). `archived_matches` = archived notes that also match.
- `search_archives`: archives only, same arguments. Archive folders: `vault.archive_dirs` or the admin settings.
- `list_projects`: archived projects are left out unless `archives=true`; each project carries `archived`.
- Both, and `list_notes`, take `frontmatter: {key: value}` (exact value, or contained in a list; every key must match).
  Example: find a project folder with `list_notes(recursive=true, frontmatter={"memento_id": "42"})`.

Etag (`expected_etag`): opaque, 64 characters. `edit_note`, `replace_section` and `append_to_note` conflict only if the
body changed since the read; `update_frontmatter` only if the front matter changed; `move_note` and `delete_note` in both
cases. The keys written by Kura (`kura_*`, `created`, `updated`) never count.

Whole body (`edit_note(content=…)`): only for a token that read the whole note (`read_note` without `section`) in its
current body version, or created it. Its own later writes keep that knowledge; a write by anyone else drops it.
After a restart, read the note again.

Renaming: links are rewritten only in notes the token may write. `links_to_repair` lists the visible notes left as is.

Front matter:
- Every `kura_*` key belongs to Kura: `kura_id`, `kura_category`, `kura_agent_edit`, `kura_last_editor`,
  `kura_author` (`ai` = created by an agent; absent = created by a human), and the classification
  (`kura_category`, `kura_confidence`, `kura_class_source` = `classifier` | `human`, `kura_classified_at`).
- Kura writes `created`, `updated` (`DD-MM-YYYY HH:mm`) and `kura_last_editor` on every agent write;
  never on a classification. Protected fields (`kura_*`, `created`, `updated`, legacy keys, extra fields set
  in the admin) are refused.
- `read_note` returns `category` (the authoritative category) and the front matter **without** the `kura_*` keys.
- A note created without `projects` has no `projects` key (0.11).

Categories never shown to AI (0.11): a category marked *never shown to AI* in the admin does not exist for any
token, whatever its roles (the classifier included). Its name is missing from `list_categories`, `whoami` and every
answer; its notes and every folder that carries it (with all its content) answer `not_found` like a missing path;
naming it in `set_classification` or `set_folder_category` gives the same error as an unknown category; a link to one
of its notes counts as broken in `broken_links`.

Classifier:
- `list_notes_index(cursor?, limit?)`: per note `path`, `hash`, `category`, `class_source`, `author`, `mtime`,
  `replaced_by`, `to_classify` (no category, not in the catalogue, or replaced category).
- `hash` = SHA-256 of the front matter **without** the `kura_*` keys (normalised) and of the body: setting the
  classification does not change it; any other change does.
- `set_classification(path, category, confidence, source, expected_hash)`: writes only the four classification
  keys. Refused: `conflict` (different hash), `invalid_argument` (unknown or replaced category, confidence
  outside 0..1, unknown source), `forbidden` (existing `human` classification and `source = classifier`).

---

# Admin API (0.8)

Used by the admin front (`web/`); **not** for agents (a `Bearer` token is refused there).
Full description in **OpenAPI 3**: `GET /admin/api/v1/openapi.json` (session required).

## Access

- **Admin** port (8444), prefix **`/admin/api/v1`**. Not on the agent port.
- Cookie session `kura_session` (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/admin`), opened by
  `POST /auth/login` (+ `POST /auth/totp` when TOTP is on).
- **Writes** (`POST`, `PUT`, `PATCH`, `DELETE`): `Content-Type: application/json` required (otherwise 415) and
  header **`X-CSRF-Token`** = the session's `csrf` (`GET /auth/session`); for `POST /auth/login`, the
  `login_csrf` from `GET /auth/session` (bound to the `kura_login_nonce` cookie). An `Origin` header, if present, must be allowed.
- Same guards as the interface: `Host` (421), `Authorization` (403), admin CIDR when IP controls are
  enforced (403), progressive lockout (429), every action audited.

Errors: `{"code": "<CODE>", "message": "…", "details": …?}`, e.g. `VALIDATION_ERROR` (400),
`UNAUTHENTICATED` (401), `CSRF_REJECTED` (403), `NOT_FOUND` (404), `JSON_REQUIRED` (415), `LOCKED` (429).

## Routes

| Area | Routes |
|---|---|
| Session | `GET /auth/session`, `POST /auth/login`, `POST /auth/totp`, `POST /auth/logout` |
| Reference | `GET /meta` (version, commit, time zone, help texts, labels), `GET /status` (footer: version, commit, index scan state; navigation badges: unclassified notes, open conflicts), `GET /openapi.json` |
| Dashboard | `GET /dashboard?p=24h\|7d`, `POST /alerts/{id}/ack`, `POST /alerts/ack-all` (one audit line per alert) |
| Categories | `GET /categories`, `POST /categories`, `PUT /categories/{name}` (`ai_hidden`: never shown to AI; absent = unchanged), `DELETE /categories/{name}` |
| Roles | `GET /roles`, `POST /roles`, `PUT /roles/{id}`, `DELETE /roles/{id}` |
| Tokens | `GET /tokens`, `GET /tokens/form`, `POST /tokens` (secret returned **once**), `GET\|PUT /tokens/{id}`, `POST /tokens/{id}/{suspend\|reactivate\|revoke\|rotate}`, `DELETE /tokens/{id}` (revoked only), `GET /tokens/{id}/preview` |
| Audit | `GET /audit`, `GET /audit/export.csv`, `GET /audit/{id}`, `GET /commits/{sha}?path=` |
| Vault | `GET /unclassified`, `GET /conflicts?status=`, `PATCH /conflicts/{id}`, `GET /folders`, `PUT /folders` |
| Settings | `GET\|PUT /settings` (all or nothing), `PUT /settings/telegram`, `POST /settings/telegram/{test\|report\|forget}`, `DELETE /settings/sources/{name}` |
| Account | `GET /account`, `POST /account/password`, `POST /account/totp/{start\|confirm\|disable}`, `DELETE /account/sessions/{id}` |

```sh
# Example (browser, or a client with a cookie jar): session state
curl -k -c jar -b jar https://kura.example.test/admin/api/v1/auth/session
```
