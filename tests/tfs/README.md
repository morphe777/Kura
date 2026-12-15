# One-command T-FS test (Docker host, ~3 minutes)

**Why.** Check that Kura, inside Docker, sees a note changed on the Mac (Obsidian, iCloud) **immediately**, and the other way round. Otherwise an agent could rewrite a note from a stale version. Until this test is **OK**: read-only tokens only.

**Where.** On the **Mac that runs Docker and holds the vault**, in the **Terminal** app. Not in the Portainer console.

## Run

```sh
bash <(docker run --rm --entrypoint cat morphe777/kura:0.10.0 /app/tfs.sh)
```

The script:
1. creates the test folder **`Kura-TFS`** in iCloud, next to the vault (never inside it);
2. starts a test Kura container itself (same image as `kura-mcp`);
3. asks for **one action**, at step 2: in Obsidian, open the `Kura-TFS` vault, open the note `kura-selftest › obsidian`, type a line, wait 2 seconds. The first time, open `Kura-TFS` through the vault picker › open folder as vault › iCloud Drive › Obsidian › Kura-TFS;
4. prints **`T-FS : OK`** or **`T-FS : ÉCHEC`** (failure), then removes the container and the test git repository.

## Result

- **OK** → next step: turn on automatic front matter (`deploy/README.md`, "Upgrading to 0.6"), then write tokens. The `Kura-TFS` vault can be deleted.
- **Failure** → no write token. Keep the full Terminal output. Failure at steps 1 or 2: try OrbStack, then the native fallback (`deploy/native/`).
- Run again: same command.

## What the test checks

| Step | Check |
|---|---|
| 1 | 20 changes made on the Mac, each visible **immediately** in the container |
| 2 | your Obsidian edit visible in the container in under 2 s |
| 3 | a file written by the container reads back identical and can be changed by the Mac |
| 4 | a git commit made by the container is visible on the Mac |

Full reindex time is no longer tested here: production logs it on every scan (`duration_s`).

## For development

`tests/tfs/tfs.sh --host-only <folder> …` only runs the Mac side (the container is started separately with `kura selftest fs`): used by `tests/test_ops.py`. The full flow is tested by `tests/container/test_container.py::test_selftest_fs_one_command_from_image`.
