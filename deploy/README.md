# Installing Kura on a Mac (Docker Desktop + Portainer)

The steps are in order; **step 4 (T-FS) is blocking**.

Files in this folder:

| File | Purpose |
|---|---|
| `Dockerfile` | `kura` image (python:3.12-slim pinned by digest, uid 10001, git + tini + ca-certificates) |
| `build-and-push.sh` | arm64 build and push to Docker Hub (`morphe777/kura`), from a tagged commit |
| `compose.yaml` | Portainer stack `kura` (container `kura-mcp`, image `morphe777/kura`) |
| `stack.env.example` | Stack variables: **paths**, never secrets |
| `config.example.toml` | `config.toml` template (mounted read only on `/config`) |
| `pf.kura.conf.example` | Example `pf` rules |
| `native/` | Native launchd fallback (only if the T-FS fails everywhere) |

## 1. Prerequisites on the Mac

1. Docker Desktop: turn on "Start Docker Desktop when you sign in". In *Settings → Resources → File sharing*, keep only the folders you need: the vault, the git-dir (`~/.kb-history.git`), `~/kura`.
2. Choose the restart mode. Recommended: **FileVault on** with manual login, plus a UPS. In every case:
   ```sh
   sudo pmset -a autorestart 1
   sudo pmset -a sleep 0
   ```
3. Create the folders, outside iCloud:
   ```sh
   mkdir -p ~/kura/config ~/kura/backups && chmod 700 ~/kura ~/kura/backups && chmod 755 ~/kura/config
   ```

## 2. Ports, TLS and reverse proxy

Kura opens **two separate doors**, both over HTTPS:

| Port | Serves | Default publication (compose) |
|---|---|---|
| **8443** | `/mcp` (agents) and `/healthz` | `KURA_BIND_IP` (required, e.g. the Mac's LAN IP) |
| **8444** | `/admin` and `/healthz` | `KURA_ADMIN_BIND_IP` (required: `127.0.0.1` = this Mac only, LAN IP behind a reverse proxy) |

`/admin` does not exist on 8443 and `/mcp` does not exist on 8444 (404). Filtering is therefore done **by port** (Docker, `pf`, reverse proxy), not by path.

**Certificate: nothing to do.** Without `tls_cert`/`tls_key` in the config, Kura generates a **self-signed** certificate in the `kura-data` volume (`/data/tls`):
- valid for 1 year;
- checked daily, regenerated automatically 30 days before expiry, or when `public_hostnames` changes;
- reloaded **without a restart**.

Tokens and notes never travel in clear text on the LAN.

**Behind a reverse proxy (e.g. Nginx Proxy Manager)**

```
agents ──HTTPS (proxy cert)──▶ proxy ──HTTPS (self-signed)──▶ 198.51.100.8:8443  (MCP)
admin  ──HTTPS (proxy cert)──▶ proxy ──HTTPS (self-signed)──▶ 198.51.100.8:8444  (admin, + proxy access list)
```

1. `config.toml`, `[server]` section:
   - `public_hostnames = ["kura.example.test", "198.51.100.8"]` and `public_port = 443`;
   - `admin_hostnames = ["kura-admin.example.test", "198.51.100.8", "127.0.0.1", "localhost"]` and `admin_public_port = 443`.
2. Stack variables: `KURA_ADMIN_BIND_IP=198.51.100.8`, so that the proxy reaches 8444.
3. Two *proxy hosts* in the proxy, each with scheme **`https`**, the proxy's certificate, *Force SSL*, no cache, no websockets:
   - `kura.example.test` → `198.51.100.8:8443`;
   - `kura-admin.example.test` → `198.51.100.8:8444`, with an **access list** (admin IPs and/or proxy authentication);
   - on the admin proxy host only, *Advanced* tab › *Custom Nginx Configuration*, so that the address without `/admin/` leads to the interface (Kura answers 404 on `/`):
     ```nginx
     location = / {
         return 302 /admin/;
     }
     ```
     Never on the MCP proxy host: agents call `/mcp`. Check: `curl -skI https://kura-admin.example.test/ | grep -i '^location'` → `location: /admin/`.
4. The proxy does not verify Kura's certificate: that is NPM's default, and it is required with a self-signed certificate.
5. `pf`: 8443 and 8444 allowed **only from the proxy's IP** (see §7).
6. Agent URL: `https://kura.example.test/mcp`. Admin: `https://kura-admin.example.test/admin/`.

**Without a reverse proxy**: agents on `https://198.51.100.8:8443/mcp`, admin on `https://127.0.0.1:8444/admin/` from the Mac itself. Every client must then trust Kura's self-signed certificate (`docker exec kura-mcp cat /data/tls/server.pem`). Not recommended: it changes on every renewal.

**Certificate from your own PKI (optional)**: put it in `~/kura/config/tls/` (`server.pem` = certificate + chain; `server-key.pem` = key without passphrase), then uncomment `tls_cert`/`tls_key`. A certificate replaced on disk is reloaded automatically within 24 h.

## 3. Configuration

```sh
cp deploy/config.example.toml ~/kura/config/config.toml && chmod 600 ~/kura/config/config.toml
```

Edit at least:
- `public_hostnames` (and `admin_hostnames`/`*_public_port` behind a proxy, see §2), and your VLAN CIDRs;
- `[backup] age_recipients`: **public** key `age1…`. Generate the pair **off this Mac** with `age-keygen -o kura-backup.key` and keep the private key in your password manager. Without a recipient, no backup is written and a `backup_failure` alert is raised (unless `allow_unencrypted = true`).

The config holds **no secret**. The admin password, the TOTP and the tokens live in the database (`kura-data` volume).

### Additional sources (optional)

Besides the vault, Kura can serve other folders of the Mac ("sources").

**From the admin (read only, the simplest).** The stack mounts a parent folder (`KURA_SOURCES_DIR`) once and for all, read only, on `/mnt/sources`. To add a source:

1. put (or create) the folder to serve **inside** `KURA_SOURCES_DIR`; Docker Desktop must share that folder (*Settings → Resources → File sharing*);
2. admin › Administration › Settings › Sources › *Add a source*: choose the subfolder, a name, a default category, then **Save**;
3. restart the container (Portainer › *Restart*); the source becomes "served";
4. tick the source in the relevant tokens (admin › Tokens): **an unticked source is invisible**.

**From `config.toml` (required for a writable source).** For each one:

1. declare a `[[sources]]` block in `config.toml` (commented template at the end of `config.example.toml`);
2. add the mount to the stack (commented block in `compose.yaml`): `target: /sources/<name>`, with `read_only: true` for a read-only source;
3. for a **writable** source: create its own git repository (same procedure as `KURA_GIT_DIR`, §1) and mount it on the declared `git_dir` (e.g. `/git-sources/lab`);
4. restart the stack, run `docker exec -it kura-mcp kura check` (line `source <name>`), then tick the source in the relevant tokens (admin › Tokens): **an unticked source is invisible**.

Agents address it as `name:path` (e.g. `docs:guides/install.md`); `whoami` lists their sources. A note without a category stays unclassified, except with `default_sensitivity` on a read-only source.

## 4. T-FS test — BLOCKING

To do **before any write token**, on the **Mac**, in the **Terminal** app, in one command:

```sh
bash <(docker run --rm --entrypoint cat morphe777/kura:0.10.0 /app/tfs.sh)
```

A single manual action (type a line in Obsidian), OK / failure result in ~3 minutes. Details: **`tests/tfs/README.md`**.

**Failure at steps 1 or 2 → do not go live**: try OrbStack, then the native fallback (`deploy/native/`).

## 5. Image (Docker Hub)

The arm64 image is published on Docker Hub, in the public repository **`morphe777/kura`**, by `deploy/build-and-push.sh`. The script runs on the development machine, from a clean commit tagged `vX.Y.Z`. The Mac builds nothing: Portainer pulls the image.

## 6. Portainer stack

1. *Stacks → Add stack*, name `kura`. Source: the Git repository holding `compose.yaml` (or the *Web editor*). The image is pinned there: `morphe777/kura:X.Y.Z`.
2. *Environment variables*: copy `deploy/stack.env.example`.
   - They are paths, not secrets.
   - `KURA_VAULT_PATH` contains spaces: enter the value as is, without quotes.
   - Every variable must be set.
3. *Deploy the stack*.
4. Admin password (≥ 14 characters), from the Mac's Terminal:
   ```sh
   docker exec -it kura-mcp kura admin set-password
   docker exec -it kura-mcp kura check
   ```
   `kura check` must end with `OK`.
5. Open the admin, **port 8444**: `https://kura-admin.example.test/admin/` behind the proxy, or `https://127.0.0.1:8444/admin/` from the Mac. Log in, then **turn on TOTP** (*Account*).
6. **Upgrade**: change the image version in `compose.yaml` (Git repository), then *Pull and redeploy*.

Do **not** set up an auto-commit job on the host: Kura is the only git writer and makes the hourly commit itself.

## 7. `pf` firewall

Adapt `deploy/pf.kura.conf.example`: 8443 (MCP) and 8444 (admin) from the reverse proxy's IP only (or 8443 from your LAN subnets without a proxy), 9001 (Portainer agent) from the Portainer server only.

Keep `trust_source_ip = false` unless the proxy is declared as trusted: with Docker Desktop, the IP seen by the container is not reliable. The IP barrier is `pf`, and the admin shows this mode.

## 8. Tokens and clients

0. *Roles → New role*: tick the rights per category (Read, Write body, Metadata of the front matter, Create, Move, Delete) and the capabilities. Standard roles are created on install (Classifier, Lecteur, Rédacteur, Rangement). **Classifier** role: **only** the Classification capability, no right; it grants read access to every category and to "Unclassified", and the classifier token carries only this role.
1. *Tokens → New token*: one agent + LLM pair per token, with minimal roles and folders. The token is shown **only once**, with the `claude mcp add` and `.mcp.json` snippets.
2. Check each token's **visibility preview**.
3. Test from each agent with the `whoami` tool, then `search_notes`.
4. External processes (without MCP): same token on the **REST API** `https://kura.example.test/api/v1/tools` (see `docs/API.md`).
5. *Categories*: the category list (`kura_category` in notes) is managed in the admin; the description (10,000 characters) is the definition read by the classifier. *Tree*: give a category to first-level folders so that agents know where to write (`list_folders`).

### Telegram notifications (optional)

Kura's only outbound call, off by default. The container must reach `api.telegram.org:443`.

1. In Telegram, message **@BotFather** → `/newbot` → note the bot token (`123456789:ABC…`).
2. Send a message to your bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser: note `chat.id`.
3. Admin → *Administration* → *Telegram notifications*: token, chat_id, tick **Enable**, choose the report day and time → *Save* → *Send a test*.

The bot token stays in the database (included in backups) and is never shown again; *Forget the token* erases it.

## 9. Close the old access paths

Remove every other access the agents had to the vault (network shares, mounts on agent hosts). Otherwise Kura can be bypassed.

## Operations

| Need | Command |
|---|---|
| Revoke a token without the UI | `docker exec kura-mcp kura token revoke <name>` (also `list`, `suspend`, `reactivate`) |
| Reset TOTP | `docker exec -it kura-mcp kura admin reset-totp` |
| Clear an admin login lockout | `docker exec kura-mcp kura admin unlock` |
| Rebuild the index | `docker exec kura-mcp kura index rebuild` |
| Check the install | `docker exec kura-mcp kura check` |
| Immediate backup | `docker exec kura-mcp kura backup` (scheduled daily at `[backup] time`) |
| Restore | On a machine holding the age private key: `kura restore ~/kura/backups/YYYY-MM-DD /empty/folder --identity kura-backup.key`. This creates `data/`, `git/` (clone of the bundle) and `config/`. Then recreate the `kura-data` volume from `data/kura.db` and run `kura check`. |
| Logs | `docker logs kura-mcp` (JSON, no note content, no token). The audit is in the database, visible in the *Audit* screen. |

**Upgrade:**
1. Change the image version in the stack, then *Update the stack*.
2. SQLite migrations run at startup, with an automatic database backup right before.
3. Rollback: previous image, plus database restore if a migration ran.

**Upgrading to 0.6 (`kura_*` front matter):**
1. After the upgrade, notes that only have the old `sensitivity:` are **unclassified** (invisible to agents, except the classifier): nothing leaks, but nothing is readable before they are picked up.
2. *Administration → Front matter guardian*: the "note(s) to complete" counter says how many notes Kura will pick up.
3. **After the T-FS**, tick "Automatic front matter": every minute, 50 notes unchanged for 5 min get `kura_id` and their legacy keys move to `kura_*` (`sensitivity` → `kura_category`…), one git commit per pass. The counter drops to 0 within minutes.
4. Leave the switch on: new notes written in Obsidian are completed the same way.

**Off-machine copy:** it is **pulled** by another machine on your network (rsync/SSH, or Time Machine to a NAS). Nothing goes to the internet. iCloud is not a backup.
