# syncfleet-tui HOWTO & Workflows

Practical recipes for operating a multi-machine Syncthing fleet with `syncfleet-tui`.
For initial installation see [INSTALL.md](../INSTALL.md); for OS/firewall/Tailscale setup see [SETUP.md](SETUP.md).

---

## 1. Adopting an Existing Syncthing Fleet into `syncfleet-tui`

Already running Syncthing across several machines? `syncfleet-tui` is a stateless REST API controller over your existing nodes — **adding them to `fleet.toml` does not move files, rewrite `config.xml`, or trigger re-hashing**.

1. **Install `syncfleet-tui`** on your management host (`./scripts/install.sh`).
2. **Check GUI/API prerequisites on existing Linux nodes**:
   - **API key & Device ID**:
     - Syncthing v2.x stores `config.xml` at `~/.local/state/syncthing/config.xml`.
     - Syncthing v1.x stored it at `~/.config/syncthing/config.xml` (`api_key_file` works with either path; upgrading to Syncthing v2 is recommended so all nodes share the SQLite backend).
     - Grab each host's API key (`grep -oP '(?<=<apikey>)[^<]+' ~/.local/state/syncthing/config.xml`) and Device ID (`syncthing cli show system | jq -r .myID`).
   - **Tailscale Serve / reverse-proxy `Host` check**: If you expose Syncthing over `tailscale serve` or a reverse proxy, run this once on each node so REST calls don't hit HTTP `403 Host check error`:
     ```bash
     syncthing cli config gui insecure-skip-host-check set true
     ```
3. **Populate `~/.config/syncfleet-tui/fleet.toml`** (`chmod 600`):
   - Add a `[[nodes]]` block for each existing Linux/desktop node (`url`, `api_key` / `api_key_env` / `api_key_file`, `default_path`, and `heavy_path` if heavy folders live on a secondary disk).
   - Mark your always-on full-copy servers with `archival = true`.
   - Add existing phones/tablets either with `auto_accept_from = "<hub-name>"` + `device_id` (no remote REST API needed) or with their own `url` + `api_key`.
4. **Verify read-only first**:
   ```bash
   syncfleet-tui --once
   ```
   Confirm every existing Folder ID, label, mode (`[RW]`, `[SO]`, `[RO]`), and device appears accurately.
5. **Reconcile existing drift (`f`)**:
   - Hand-maintained Syncthing meshes frequently have one-sided shares (`ASYM!`, where node A shares a folder with node B without B accepting it) or folders missing from a backup hub.
   - Launch `syncfleet-tui`, inspect any `ASYM!` or archival-gap warnings, and press `f` -> `a` to stage and apply clean fixes.
6. **Hardening & optional cleanup**:
   - **Legacy monolithic `default` (`~/Sync`) folder**: Syncthing does **not** support nesting a granular folder (`~/Sync/Notes`) inside a parent folder that is already tracked (`~/Sync`). Either keep the legacy folder as-is, or migrate datasets out into a clean new parent root (or retire the monolithic folder first) before splitting into per-dataset Folder IDs.
   - **Staggered versioning on pre-existing archival folders**: `syncfleet-tui` enables staggered versioning automatically for *new* folders created on archival nodes; for *pre-existing* folders on archival hubs, enable **Staggered File Versioning** in Syncthing's folder settings (GUI or `syncthing cli`).
   - **Lock down exposed LAN Web GUIs**: If older nodes listen on `0.0.0.0:8384`, you can switch them to `127.0.0.1:8384` + `tailscale serve --bg --https=8384 http://127.0.0.1:8384` (see [SETUP.md](SETUP.md) Section 3) without interrupting or re-syncing any folder data.

---

## 2. Migrating from a Monolithic Cloud Drive (Dropbox / Nextcloud)

Instead of syncing one giant `~/Sync` folder with fragile `.stignore` lists, give each top-level dataset its own **Syncthing Folder ID** under `~/Sync/<Dataset>`:

1. **Preview first** with `--dry-run`:
   ```bash
   syncfleet-tui add notes --label Notes --nodes workstation,laptop --seed-from ~/Dropbox/Notes --dry-run
   ```
2. **Seed and register**:
   ```bash
   syncfleet-tui add notes --label Notes --nodes workstation,laptop --seed-from ~/Dropbox/Notes
   ```
   This `rsync`s `~/Dropbox/Notes/` into your local `Sync/Notes/` directory, registers folder `notes` across all `archival = true` hubs (with 1-year staggered versioning) plus `workstation` and `laptop`, and pairs any un-paired devices.
3. **Large datasets (`--heavy`)**:
   ```bash
   syncfleet-tui add calibre --label Calibre --heavy --nodes workstation --seed-from ~/Dropbox/Calibre
   ```
   Nodes with `heavy_path` set in `fleet.toml` (e.g. `/srv/Sync`) place the folder at `/srv/Sync/Calibre`; nodes without `heavy_path` use `default_path` (`~/Sync/Calibre`).

---

## 3. Keeping `~/Sync/<Name>` Uniform on `heavy_path` Hosts

On archival hubs or desktops where heavy folders live on a secondary disk (`/srv/Sync` or `/data/Sync`), symlink them back into `~/Sync/` so scripts and apps see identical paths across every host:

```bash
./scripts/link-heavy-folders.sh /srv/Sync ~/Sync
```

Pass `--prune` to also clean up broken symlinks in `~/Sync` if a heavy folder is later removed:

```bash
./scripts/link-heavy-folders.sh /srv/Sync ~/Sync --prune
```

---

## 4. Rewriting Legacy Cloud-Drive Symlinks After Migration

If your old Dropbox/Nextcloud tree contained deduplication symlinks pointing to absolute paths like `/home/alice/Dropbox/Books/...`, they will break once you stop syncing the old cloud folder.

Preview what would be rewritten:

```bash
./scripts/rewrite-migrated-symlinks.py \
  --old-root ~/Dropbox \
  --sync-root ~/Sync \
  --folders Books Calibre Apps Notes
```

- **Same-folder links** are converted to portable relative symlinks.
- **Cross-folder links** are rewritten to `~/Sync/<TargetFolder>/...` (which resolves uniformly if you run `link-heavy-folders.sh` on `heavy_path` hosts).

Once the dry-run output looks right, apply the changes:

```bash
./scripts/rewrite-migrated-symlinks.py \
  --old-root ~/Dropbox \
  --sync-root ~/Sync \
  --folders Books Calibre Apps Notes \
  --apply
```

---

## 5. Onboarding New Devices Using the TUI (`i` and `p`)

You don't have to copy-paste 63-character Device IDs by hand:

1. **Show a hub's QR code (`i`)**: Move the cursor onto a hub column and press `i` to display its Device ID and a Unicode QR code in the terminal (plus a one-click clipboard copy button). Scan it on your phone in Syncthing-Fork.
2. **Accept pending offers (`p`)**: When the remote device connects, press `r` to refresh, then `p` to open **Pending Offers**.
   - Accepting a **Device Offer** configures the peer in Syncthing and optionally appends a new `[[nodes]]` entry straight into `~/.config/syncfleet-tui/fleet.toml` (preserving `0600` permissions).
   - Accepting a **Folder Offer** either shares an existing folder or opens the **New Folder** modal pre-filled with the remote folder's ID and label.

---

## 6. Day-to-Day Matrix Operations

- **Toggle a folder on/off (`Space` / `Enter`)**: Stages `[  ]` <-> `[RW]`.
- **Change sync direction (`m` / `M`)**: Cycles `[  ]` -> `[RW]` (Send & Receive) -> `[SO]` (Send Only) -> `[RO]` (Receive Only).
  - Tip: use `[SO]` on mobile photo/scan inboxes (`Camera Uploads`, `Scoresheets`) so cleaning up files on your desktop never deletes originals off your phone.
- **Pause, resume, rescan, or edit `.stignore` (`s` / `o`)**:
  - `s` triggers an immediate rescan on the selected cell (or across all online nodes when the cursor is in the `Folder` column).
  - `o` opens **Folder Operations** to rescan, pause/resume (`[RW] paus`), or inspect/edit that node's `.stignore` patterns directly over the REST API.
- **Shorten wide column headers (`e`)**: Press `e` on any column to set a friendly `display_name` (e.g. `workstation-main` -> `ws`) saved cleanly back to `fleet.toml`.
- **Auto-repair drift (`f`)**: Stages fixes for asymmetric shares (`ASYM!`, where device A shares with B but B hasn't accepted A) and folders missing from an archival node.
- **Review & apply (`a`)**: Always shows a clear diff plus safety checks (last-copy `DELETE` gate, single-copy warning, all-`RO` / isolated-`SO` deadlock warning, unsynced `needBytes` check) before touching Syncthing configs.

---

## 7. Retiring or Removing a Folder Safely

Unchecking a folder in `syncfleet-tui` stops Syncthing from syncing it on that machine **without deleting files on disk**.

- To remove a folder from a regular workstation: move to its cell, toggle to `[  ]`, and press `a`.
- To remove a folder from an `archival = true` hub (or from every machine): launch `syncfleet-tui --unlock-archival`, uncheck the cells, press `a`, and type `DELETE` at the confirmation prompt. Once verified, you can manually archive or delete the underlying directory on disk.

---

## 8. Security & Reliability Checklist

- Keep `~/.config/syncfleet-tui/fleet.toml` at mode `600` (`chmod 600 ~/.config/syncfleet-tui/fleet.toml`), or use `api_key_env` / `api_key_file` so raw keys never sit in `fleet.toml`.
- Keep Syncthing's Web GUI bound to `127.0.0.1:8384` behind `tailscale serve --bg --https=8384 http://127.0.0.1:8384` so port `8384` is never reachable from public or untrusted Wi-Fi networks.
- Keep at least two `archival = true` nodes with staggered versioning enabled so accidental edits or deletions remain recoverable for up to a year.
