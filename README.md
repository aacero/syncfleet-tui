<div align="center">
  <a href="https://aacero.github.io/blog/">
    <img src="docs/media/la-owl.png" alt="The Lapsed Academic's Workbench" width="200">
  </a>

  <h1>syncfleet-tui</h1>

  <p>Folder &times; Machine matrix TUI and CLI manager for n-way Syncthing fleets over the REST API.</p>

  <p>
    <a href="https://github.com/aacero/syncfleet-tui/actions/workflows/ci.yml"><img src="https://github.com/aacero/syncfleet-tui/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3fb950" alt="License: MIT"></a>
    <a href="https://aacero.github.io/blog/"><img src="https://img.shields.io/badge/Blog-The%20Lapsed%20Academic's%20Workbench-58a6ff" alt="Blog"></a>
  </p>
</div>

> **WARNING — USE AT YOUR OWN RISK**
>
> `syncfleet-tui` and the helper scripts in `scripts/` directly mutate live Syncthing configurations over the REST API across multiple machines, edit `.stignore` files, create/remove symlinks, and run `rsync` when seeding folders. Bugs, misconfiguration, or careless use (especially with `--unlock-archival`, `--apply`, or `rsync` paths) can result in **data loss, file overwrites, broken symlinks, or unintended bulk transfers across metered links**.
>
> **Syncthing is synchronization, not backup.** This software is provided **"AS IS" without warranty of any kind** (see [LICENSE](LICENSE)). Always keep independent backups, preview changes with `--dry-run`, and review every staged diff carefully before applying.

Instead of managing one monolithic `~/Sync` tree with fragile `.stignore` exclusions, `syncfleet-tui` treats each logical dataset (`notes`, `work`, `photos`, `books`, `music`) as an independent **Syncthing Folder ID** across your servers, desktops, laptops, and Android devices:

![syncfleet-tui Folder x Machine Matrix](docs/images/matrix.png)

## Screenshots

| Create Folder (`n`) | Pending Offers (`p`) | Device ID & QR (`i`) |
| :---: | :---: | :---: |
| ![Create New Synced Folder](docs/images/new-folder-modal.png) | ![Pending Offers](docs/images/pending-offers.png) | ![Device ID and QR Code](docs/images/qr-modal.png) |

## Features

- **Folder x Machine interactive matrix** (`[RW]`, `[SO]`, `[RO]`, `[  ]`) with frozen Folder column and frozen 2-line device headers (`*` archival, `~` auto-accept mobile)
- **Live per-cell sync status** (`ok`, `sync %`, `paus`, `ASYM!`, `offln`, `hub`) and per-folder global size
- **Total Used summary row** showing live disk usage per device and projected totals (`*`) when staging edits
- **Archival node protection**: nodes marked `archival = true` keep a copy of every folder with 1-year staggered versioning, cannot be unchecked without `--unlock-archival` + typed `DELETE`, and are checked automatically for missing coverage
- **Direct REST API + Mobile Auto-Accept**: supports Linux/macOS/Windows REST API nodes alongside hub-scoped `auto_accept_from` Android devices (`ignorePerms = true` enforced automatically on Android)
- **Onboarding & live folder ops in the TUI**:
  - `n`: Create a new synced folder across selected nodes (light or `--heavy` tier)
  - `p`: Pending device & folder offers modal (accept straight into `fleet.toml`, share, dismiss, or ignore)
  - `i`: Show Device ID + Unicode terminal QR code + clipboard copy
  - `s` / `o`: Rescan, Pause/Resume folder, and edit `.stignore` remotely
  - `e`: Edit column `display_name` in `fleet.toml`
  - `f`: Stage automatic fixes for asymmetric shares and missing archival coverage
- **Safety & edge-case validator** before applying mutations: zero-copy `DELETE` block, single-copy warning, all-`RO` / isolated-`SO` deadlock detection, and unsynced `needBytes` check
- **CLI snapshot & migration commands**: `--once` matrix output and `syncfleet-tui add --seed-from ...` with `rsync` pre-seeding

## Documentation & Scripts

- **[INSTALL.md](INSTALL.md)** — Installing `syncfleet-tui`, bootstrapping Linux Syncthing v2 + Tailscale Serve nodes, and configuring `fleet.toml`
- **[docs/HOWTO.md](docs/HOWTO.md)** — Day-to-day workflows: adopting an existing Syncthing fleet, migrating off Dropbox/cloud drives, `heavy_path` symlinks, onboarding mobile devices, retiring folders safely
- **[docs/SETUP.md](docs/SETUP.md)** — Detailed architecture, Debian/Ubuntu ESM pin `1001`, Arch Linux, UFW rules, and Android `Syncthing-Fork` setup
- **Glue scripts (`scripts/`)**:
  - `scripts/install.sh` — Install `syncfleet-tui` (`uv` / `pip`), link `~/.local/bin/syncfleet-tui`, initialize `fleet.toml` (`chmod 600`)
  - `scripts/bootstrap-linux-node.sh` — Set up Syncthing v2 + `127.0.0.1:8384` + `tailscale serve` + optional UFW on Debian/Ubuntu/Arch and print a `[[nodes]]` snippet
  - `scripts/link-heavy-folders.sh` — Create uniform `~/Sync/<Folder>` symlinks pointing to `heavy_path` folders
  - `scripts/rewrite-migrated-symlinks.py` — Rewrite legacy absolute cloud-drive symlinks inside `~/Sync/` to portable relative / `~/Sync/` paths (`--dry-run` by default)

## Quick Start

```bash
git clone https://github.com/aacero/syncfleet-tui.git ~/src/syncfleet-tui
cd ~/src/syncfleet-tui
./scripts/install.sh
# Edit ~/.config/syncfleet-tui/fleet.toml (keep mode 600)
syncfleet-tui --once
syncfleet-tui
```

API keys in `fleet.toml` can be supplied inline (`api_key`), via environment variable (`api_key_env`), or parsed directly from a local Syncthing `config.xml` (`api_key_file`). See [fleet.example.toml](fleet.example.toml).

## Usage & Keybindings

```bash
syncfleet-tui                   # Launch interactive TUI
syncfleet-tui --once            # Print matrix snapshot to stdout and exit
syncfleet-tui --unlock-archival # Allow removing folders from archival nodes
syncfleet-tui add notes --label Notes --nodes workstation --seed-from ~/Dropbox/Notes
```

- `Arrow keys` / `h j k l`: Move cursor in matrix
- `Space` / `Enter`: Toggle staged sync (`OFF` <-> `RW`)
- `m` / `M`: Cycle folder mode forward / backward (`OFF` <-> `RW` <-> `SO` <-> `RO`)
- `a`: Review diff, edge-case warnings, and apply changes
- `f`: Stage fixes for asymmetric sharing and archival coverage gaps
- `n`: Create a new synced folder across selected nodes (light or heavy tier)
- `e`: Edit the selected column's display name (`display_name` in `fleet.toml`)
- `p`: Review pending device & folder offers across the fleet
- `i`: Show Device ID + terminal QR code (with clipboard copy) for the selected column
- `s`: Rescan selected folder cell (or all online nodes when cursor is in the Folder column)
- `o`: Open Folder Operations modal (Rescan, Pause/Resume folder, Edit `.stignore`)
- `r`: Refresh live state from all fleet nodes
- `u`: Discard all staged edits
- `q`: Quit

## License

MIT — see [LICENSE](LICENSE).
