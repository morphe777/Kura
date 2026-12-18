# Changelog

Format [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions [SemVer](https://semver.org/).

## [0.16.0] - 2026-12-18

### Added
- Admin dashboard redesign: six tiles (requests, writes and data with an hourly or daily sparkline, active tokens,
  failures split into refusals / quotas / errors, p50 and p95 latency on a ruler), an activity chart drawn at its real
  width with a hover tooltip, avatars and failure rate per caller, note titles with their folder, and a status badge
  on the Index, Git and Server cards.
- Alerts show an icon and their subject; read-watch alerts link to the audit, `git_revert` alerts to the commit diff.
  **Acknowledge all** (with confirmation) writes one audit line per alert (`POST /admin/api/v1/alerts/ack-all`).
- Header: links grouped with separators, a red count on *Unclassified* and *Conflicts* when there are any
  (`/status` returns `nav`). On iPad the navigation wraps on its own line.

### Changed
- Whole admin: Geist and Geist Mono fonts (bundled, no external request) and new colour tokens, light and dark.

## [0.15.0] - 2026-12-18

### Changed
- Admin sign-in, two-step verification: the code is sent as soon as 6 digits are typed or pasted, without clicking
  *Validate*. A code pasted as `123-456` or `123 456` (as some password managers show it) is accepted.

## [0.14.0] - 2026-12-18

### Added
- **`git_revert` alert** (admin, and Telegram when enabled): when a change made outside Kura removes lines that the
  last agent commit wrote into a note, the human commit is still made but an alert names the note, the token and the
  commit. Front matter and blank lines are ignored. Checked by the hourly sweep and before Kura dates a note edited
  outside it.

### Fixed
- Notes could be tracked twice by git, once per Unicode form of their name (NFC and NFD): on the Mac disk both names
  open the same file. The sweep now drops any index entry whose name exists on disk only under the other form, which
  also cleans duplicates already in the repository at the next sweep.

## [0.13.0] - 2026-12-18

### Added
- *Settings › Read watch*: alert (admin and Telegram) when a token reads more than N different notes in 24 hours or
  in 7 days, or reads in more than N folders or N categories in one hour. Checked every 10 minutes from the audit;
  never suspends; the classifier token is left out. All thresholds are 0 (off) by default.
- **`list_projects`** takes `archives` (default `false`): archived projects are left out unless asked. Each project
  says whether it is `archived`.

### Changed
- `edit_note(content=…)` (whole body) is refused unless the token read the whole note in its current version, or
  created it. A token that read only one section can no longer overwrite the rest.

## [0.12.0] - 2026-12-18

### Added
- *Automatic front matter* (Settings switch) now keeps the dates of notes edited outside Kura, so an Obsidian plugin
  is no longer needed: `created` is added when missing, and `updated` is set when missing or when the note changed
  outside Kura (body or free keys; `kura_*` keys and dates do not count). The date is the file's modification time.
  The version written outside Kura is committed first (`auto: changements humains`), then the dates. The templates
  folder is left alone.

### Changed
- **`list_changes`** also lists notes whose content changed outside Kura, even when `updated` was not updated.
  A classification alone is not a change.

## [0.11.0] - 2026-12-17

### Added
- *Categories*: **Never shown to AI** checkbox. Such a category does not exist for any token, whatever its roles (the
  classifier included): not its name, not its notes, not the folders that carry it (with everything inside them).
  It has no row in the role rights, and no category can be *replaced by* it.
- *Folders*: folders can be folded and unfolded (all folded at first; the state is kept in the browser), with *Unfold
  all* and *Fold all*. A *Remove missing folders* button clears the category of folders deleted from the disk: they
  leave the list once saved.

### Changed
- `create_note` no longer writes an empty `projects` list.

### Fixed
- A timing test that failed now and then.

## [0.10.1] - 2026-12-16

### Fixed
- *Folders*: the *Save* bar now stays visible at the bottom of the screen, says when changes are not saved, and leaving
  the page with unsaved changes asks for confirmation. Only the changed folders are sent.

## [0.10.0] - 2026-12-15

### Added
- *Administration › Settings › Vault*: vault name in Obsidian, agents' guide, projects folder and templates folder.
  Applied without a restart; `config.toml` only gives the starting values.

### Changed
- **No more list of domains in Kura**: agents take the exact name from Memento. `create_project` reuses the domain's
  folder even if case or accents differ, or creates it and says so (`domain_created`). The `domain` field of a note is
  free. `projects.domains` in `config.toml` is ignored and can be removed.

## [0.9.1] - 2026-12-15

### Changed
- *What's new*: easier to read. The five latest versions at once, the date next to the version, a narrower window,
  and the Geist font (SIL Open Font License, bundled: no network call).

### Fixed
- *What's new*: code inside bold text showed its backquotes.

## [0.9.0] - 2026-12-15

### Added
- **Two searches**: `search_notes` covers active notes only and returns `archived_matches`; the new `search_archives`
  covers archives only. Archive folders are set in *Administration › Settings › Vault* (default `4. Archives/**`).
- **`rename_note`** and **`rename_folder`**: rename in place, update `title`, and rewrite the links of the notes the
  token may write, in a single commit. Both appear in `list_changes`.
- **`create_project`** and **`get_template`**: a project folder and its three notes, built from your templates.
- **`list_projects`** (by Area, by status) and a **`frontmatter` filter** on `search_notes` and `list_notes`.
- **`edit_note(content=…)`** replaces the whole body; the front matter is kept.
- **`git_status`**: pending commits and their last error.
- **`obsidian_uri`** in `read_note`, `create_note`, `rename_note` and `create_project` (set `vault.obsidian_name`).
- Settings `vault.guide_path`, `vault.obsidian_name`, `vault.archive_dirs` and the `[projects]` section.

### Changed
- **Classifying a note no longer causes conflicts**: body writes only check the body, `update_frontmatter` only checks
  the front matter, and the keys written by Kura never count. Moving or deleting still checks both.
- `set_classification` writes nothing when the category and the source are already the requested ones.
- The agents' guide is read from `9. System/_Agents.md` first, then `_Agents.md` at the root; the error gives the path.
- Note types: `note`, `decision`, `procedure`, `journal`, `project`, `index`, `spec`, `agent`. `diagram` can no longer
  be created; existing notes are still read and searched.
- `domain` values come from `projects.domains`, the same list as `create_project`.

### Fixed
- Failed git commits are retried every 5 minutes instead of every hour, and logged with their error.
- A failed commit of a deletion or a move was dropped on retry and later attributed to a human; it is now replayed.
- A lock file left by a killed `git` process blocked every later commit; it is removed once stale.
- `backlinks` and `broken_links` now see links in the front matter, links with an alias inside a table, and links to
  notes whose name looks like a file extension (`Project 2.0`).

## [0.8.2] - 2026-12-13

### Added
- MIT license (`LICENSE`), declared in the package and in the image labels (`org.opencontainers.image.licenses`, `org.opencontainers.image.source`).

### Changed
- Public docs (README, CHANGELOG, install guide, T-FS guide, API) are now in English.
- Default and example addresses now use documentation ranges and names: `public_hostnames` defaults to
  `["kura.lan", "198.51.100.8"]`, `agent_allowed_cidrs` / `admin_allowed_cidrs` to `["198.51.100.0/24"]`,
  examples use `*.example.test`. Set your own values in `config.toml` before enforcing IP controls.

## [0.8.1] - 2026-12-13

### Added
- **Admin footer**: version, build commit and index scan state
  (✓ or ✗, number of notes, time of the last scan, interval). A ✗ links to the dashboard.
- **What's new**: clicking the version opens the CHANGELOG for that version, then the full history.
- **"Reload the page" pill** when a new version is deployed while the tab is open.
- **Index scan interval** editable in *Administration › Settings › Vault* (5 to 3600 s), applied
  without a restart.

### Changed
- Before login, the footer only shows "Kura" (no version, no commit).

### Fixed
- *Administration*: on the *Account* tab, *Settings* also stayed selected.

## [0.8.0] - 2026-12-12

### Changed
- **Admin rewritten as a separate front**: a React application (`web/` folder) that only talks to a
  **JSON API** `/admin/api/v1`, described in OpenAPI (`/admin/api/v1/openapi.json`). Same look, same pages,
  same actions, same refusals. Same image, same ports, same stack: nothing to change in the deployment.
- Admin security unchanged (sessions, TOTP, lockout, IP controls, audit, CSP `script-src 'self'`);
  writes now also require JSON and the `X-CSRF-Token` header.
- Dependencies `jinja2` and `python-multipart` removed. The image builds in two stages (front with Node, then
  Python); the final image does not contain Node.

### Added
- Regression test of the **MCP contract** (tools, fields, responses, rights per role): the classifier and other
  agents see exactly the same thing as in 0.7.
- Playwright e2e flows for the admin (`make e2e`).

### Fixed
- Token form: the expiry was prefilled in UTC; it now shows in local time.

## [0.7.0] - 2026-12-12

### Added
- **Add a source from the admin**: *Administration › Settings › Sources › Add a source*. A subfolder of the parent folder mounted on `/mnt/sources`, a name, a default category. Read only; served after a container restart; removal with confirmation.
- **IP controls enforceable from the admin**: *Enforce IP controls* checkbox, *Trusted proxies* list (the client IP is then read from `X-Forwarded-For`), display of the IP used for the current connection. A setting that would lock you out of the admin is refused. Fallback: `kura admin network-off`.
- Compose: **`KURA_SOURCES_DIR`** variable (parent folder of the sources, mounted read only on `/mnt/sources`).

### Changed
- **Administration page redesigned**: *Settings* and *Account* tabs. Settings = a single form with a table of contents, **one Save button** pinned to the bottom of the screen, reminder of unsaved changes, all-or-nothing save (Telegram included). Account = password, TOTP, sessions.
- The "i" help bubbles no longer take TAB focus.

### Fixed
- T-FS script: refusing a folder with more than 50 notes could fail intermittently (exit code 141, `find | head` with `pipefail`).

## [0.6.3] - 2026-12-12

### Added
- **Standard roles** created on upgrade: **Classifier** (the only role of the classifier token), **Lecteur** (reader), **Rédacteur** (writer), **Rangement** (organizer), on level 1 and 2 categories. Editable and deletable; an existing role with the same name is left untouched.
- **Delete a revoked token**: *Delete* button in *Tokens*, with confirmation. The audit keeps its history and name; the name becomes free again.

### Changed
- Help bubbles for roles and tokens: Metadata right (`M`) and standard roles mentioned.
- Administration: the "note(s) to complete" counter moves under the "Automatic front matter" checkbox.
- Tree: the "Folders without a category" card has the same header as its neighbour; indicator values stay aligned when a label wraps onto two lines.
- Audit: "Rows per page" selector centred; detail of an event without `request_id`: a plain dash.
- `deploy/README.md`: `/` → `/admin/` redirect in the reverse proxy (NPM).

### Fixed
- An unknown address under `/admin/` showed `{"detail":"Not Found"}`: it now shows the interface's error page (after login).

## [0.6.2] - 2026-12-12

### Changed
- **One-command T-FS test**: `bash <(docker run --rm --entrypoint cat morphe777/kura:0.6.2 /app/tfs.sh)` in the Terminal of the Docker host. The script creates the iCloud test folder, starts the test container itself, asks for a single edit in Obsidian, prints OK / failure and cleans up. No more Portainer stack, variables or vault copy; no `git` needed on the Mac.
- The T-FS script is shipped in the image (`/app/tfs.sh`).

### Removed
- Test stack `kura-tfs` (`tests/tfs/compose.yaml`) and script `tfs-host.sh` (merged into `tfs.sh`, `--host-only` option).
- Rescan timing in the T-FS: production logs the duration of every scan.

## [0.6.1] - 2026-12-05

### Fixed
- `list_notes_index` returned `hash: null` for notes indexed before 0.6 and unchanged since: the incremental scan did not reread them, and the index columns read from the front matter (category, id) kept the old keys. The scan now rereads every note without a fingerprint; migration 0006: full reread at startup.

## [0.6.0] - 2026-12-05

Local classifier and `kura_*` front matter.

### Added
- **Classifier tools**: `list_notes_index` (all notes, paginated: fingerprint, category, classification source, author, date, `to_classify`, `replaced_by`) and `set_classification` (category, confidence, source `classifier` or `human`, expected fingerprint check).
- **Content fingerprint** per note: SHA-256 of the front matter without the `kura_*` keys and of the body, stored in the index. Setting the classification does not change it.
- **"Metadata" right** in roles: change the front matter (except `kura_*`), separate from "Write" (note body).
- **Free front matter**: an agent can set any key (e.g. `due`, `priority`) through `update_frontmatter` or `create_note(frontmatter=…)`, except protected keys.
- **Automatic front matter** (Administration, off by default): `kura_id` set on notes written in Obsidian, legacy keys moved to `kura_*`, counter of notes to complete.
- `kura_author: ai` on notes created by an agent.

### Changed
- Keys managed by Kura under the `kura_` prefix: `kura_id`, `kura_category` (replaces `sensitivity`), `kura_agent_edit`, `kura_last_editor` (replaces `updated_by`). Every `kura_*` key is refused to agents. `created` / `updated` unchanged.
- `read_note`: front matter without the `kura_*` keys, `category` field (the authoritative category). The classifier also gets `hash` and a `kura` block.
- Tool outputs: `sensitivity` becomes `category`; in `list_changes`, `updated_by` becomes `last_editor`. `create_note` no longer has a `sensitivity` argument.
- **Classification** capability: read access to every category and to "Unclassified", no other right (dedicated role and token). `set_category` is replaced by `set_classification`, which writes neither `updated` nor `kura_last_editor`.
- Replaced category: the new category is authoritative for rights.
- A note without front matter is unclassified (visible only to the "Unclassified" role) instead of invisible; the first write creates its front matter.
- Categories: description up to 10,000 characters (500 before), multiline field, two-line preview in the list.

### Migration
- 0005: `meta` right in roles (given wherever `write` was), classifier columns in the index, full reindex.
- Notes that only have `sensitivity:` stay unclassified until automatic front matter picks them up (to turn on after the T-FS).

## [0.5.1] - 2026-12-04

### Changed
- Interface reviewed on every page (iPad 820 / 1180 px and desktop): explanation texts moved into the "i" bubbles (page and section titles), forms wider than tall, aligned fields.
- Dialogs: wider, × close button, close by clicking outside.
- Administration: Vault | Guardian then Network | Quotas side by side, password on one line, "not enforced" CIDR status as a tag.
- Tokens: rare actions (Suspend, Rotate, Revoke) in a "⋯" menu, expiry under "Last used".
- Preview: tiles and path test on one line, "Category" column with labels, Filter / Clear filters like the audit.
- Tree: category labels, inconsistency cards side by side. Audit: short commit (7 characters), type not repeated in the detail.
- Dashboard: tile subtitles no longer truncated, six tiles in 3 × 2 on tablets.

## [0.5.0] - 2026-12-04

### Added
- **Roles**: rights per category (Read, Write, Create, Move, Delete), "Unclassified" row, Tree and Classification capabilities; a token carries several roles (union). Roles screen.
- **Front matter guardian**: `id`, `sensitivity`, `agent_edit`, `created`, `updated`, `updated_by` and configurable fields can never be changed by an agent.
- Tools `set_category` and `set_folder_category`, reserved for the classifier (Classification capability).
- Tools `move_note` and `delete_note` (`.trash/` folder); subfolder creation (Tree capability, never at the first level).
- Tool `list_changes(hours)`: notes and folders created, changed, moved, deleted.
- Tools `backlinks` and `broken_links`.
- Tool `get_coherence_rules`, `guidance` field in responses, generated `docs/COHERENCE.md` (`make docs`).
- Categories: editable label, technical name suggested from the label; table screen with an edit dialog.

### Changed
- `create_note`: the note inherits its folder's category (otherwise unclassified); an agent no longer chooses the category.
- `created` / `updated` written as `DD-MM-YYYY HH:mm`, local time.
- Category names compared case-insensitively; initial categories renamed in Title-Case, notes unchanged.
- Tokens: 0.4 categories and rights are converted into a "Jeton <name>" role (migration 0004).
- `whoami` returns roles, rights per category and capabilities; `list_categories` the token's rights.

## [0.4.0] - 2026-12-03

### Added
- **REST API** `/api/v1/tools` (agent port): same tools, rights and audit as MCP, which calls it (`API.md`).
- **Category catalogue** owned by Kura: Categories screen (create, describe, visual level, "replaced by", delete if unused); `list_categories` tool.
- **Tree**: inherited folder category, `list_folders` tool, inconsistency report.
- `create_note(folder=…)`: the agent creates in the folder of its choice, within its rights.
- **Agent inbox**: counter and alert above a configurable threshold.
- **Telegram** (off by default): alerts and weekly anomaly report.
- "i" help bubbles on every setting.
- Audit: `mcp` / `api` channel.

### Changed
- The category list is no longer hard-coded (migration 0003; initial content unchanged).
- Menu on its own line below 1000 px.

## [0.3.1] - 2026-12-02
### Changed
- Admin on iPad: harmonised fields, more horizontal forms, audit rows per page.

## [0.3.0] - 2026-12-02
### Added
- Additional sources, admin redesign, light/dark theme, dashboard, time zone.
