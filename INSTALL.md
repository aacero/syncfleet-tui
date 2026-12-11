# Installation Guide

This guide covers installing `syncfleet-tui` on your management workstation(s) and bootstrapping the Syncthing nodes in your fleet.

---

## Requirements

- **Management workstation:** Python 3.11+ (`uv` recommended, or `pip`)
- **Linux sync nodes:** Syncthing v2.x (`2.0+`), `systemd` user services (`loginctl enable-linger`), and optionally [Tailscale](https://tailscale.com/) for zero-LAN-exposure HTTPS REST API access (`tailscale serve`)
- **Android devices (optional):** [Syncthing-Fork](https://github.com/researchxxl/syncthing-android) (`com.github.catfriend1.syncthingfork`)

---

## 1. Install `syncfleet-tui`

Clone the repository and run the installer script:

```bash
git clone https://github.com/aacero/syncfleet-tui.git ~/src/syncfleet-tui
cd ~/src/syncfleet-tui
./scripts/install.sh
```

What `scripts/install.sh` does:
1. Installs Python dependencies into `.venv` using `uv sync` (falling back to `python3 -m venv` + `pip install -e .` if `uv` is absent).
2. Symlinks `.venv/bin/syncfleet-tui` into `~/.local/bin/syncfleet-tui`.
3. Copies `fleet.example.toml` to `~/.config/syncfleet-tui/fleet.toml` with `chmod 600` (without overwriting an existing `fleet.toml`).

Ensure `~/.local/bin` is on your `PATH`, then check `--help`:

```bash
syncfleet-tui --help
```

### Manual / Editable Dev Install

```bash
cd ~/src/syncfleet-tui
uv sync --extra dev
uv run pytest -v
```

---

## 2. Bootstrap Your Linux Syncthing Nodes

On each Linux machine in your fleet, you need Syncthing v2 running as a persistent user service with its Web GUI bound to `127.0.0.1:8384` and exposed over Tailscale HTTPS (`https://<host>.<tailnet>.ts.net:8384`).

You can either follow [docs/SETUP.md](docs/SETUP.md) manually or run the included helper script on each Linux node:

```bash
# Preview commands first
./scripts/bootstrap-linux-node.sh --dry-run

# Archival hub with a secondary bulk drive
./scripts/bootstrap-linux-node.sh --archival --heavy-path /srv/Sync

# Standard workstation or laptop (override --lan-cidr if your LAN is not 192.168.1.0/24)
./scripts/bootstrap-linux-node.sh --role workstation --lan-cidr 192.168.1.0/24
```

At the end of its run, `bootstrap-linux-node.sh` prints a ready-to-paste `[[nodes]]` TOML snippet containing that node's `url`, `api_key`, `device_id`, `role`, `default_path`, and optional `archival` / `heavy_path` settings.

---

## 3. Configure `fleet.toml`

Paste each node's `[[nodes]]` block into `~/.config/syncfleet-tui/fleet.toml` (keep permissions `600`!).

```toml
[[nodes]]
name = "hub"
display_name = "hub"
url = "https://hub.tailnet.ts.net:8384"
api_key_file = "~/.local/state/syncthing/config.xml"  # when running on the local host
device_id = "XXXXXXX-..."
platform = "linux"
role = "hub"
archival = true
default_path = "/home/user/Sync"
heavy_path = "/srv/Sync"
```

See [fleet.example.toml](fleet.example.toml) for all options (`api_key`, `api_key_env`, `api_key_file`, `auto_accept_from`, `verify_tls`, `display_name`).

Verify fleet connectivity with a one-shot snapshot:

```bash
syncfleet-tui --once
```

---

## 4. Connect Mobile Devices (Optional)

For Android phones and tablets:
1. Install **Syncthing-Fork** from GitHub releases (via Komi Store / Obtainium) or F-Droid.
2. Delete the default `Sync` folder in Syncthing-Fork and configure **Folder Defaults** (`Ignore Permissions` ON, path `/storage/emulated/0/Sync` or `/storage/emulated/<user-id>/Sync` for secondary Android/Fire OS profiles).
3. Launch `syncfleet-tui`, select an archival hub column, press `i` to display the hub's QR code, and scan it in Syncthing-Fork (enable **Auto Accept**).
4. Press `r` then `p` in `syncfleet-tui` to accept the phone's pending device offer directly into `fleet.toml`.

See [docs/SETUP.md](docs/SETUP.md) Section 6 and [docs/HOWTO.md](docs/HOWTO.md) for detailed walkthroughs.

---

## 5. Upgrading

```bash
cd ~/src/syncfleet-tui
git pull --rebase
uv sync
```
