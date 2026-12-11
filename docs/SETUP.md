# Fleet Setup & Device Onboarding Guide

This guide walks through building and operating a granular, n-way Syncthing deployment managed with `syncfleet-tui` over a Tailscale mesh (or any private VPN/LAN).

---

## 1. Architecture Overview

Instead of syncing one monolithic `~/Sync` folder with brittle `.stignore` rules, `syncfleet-tui` treats each logical dataset (`docs`, `notes`, `photos`, `calibre`, `music`) as an independent **Syncthing Folder ID** inside a common parent directory (`~/Sync/<Folder>`):

- **Archival Hubs** (`archival = true`): Always-on hosts with large storage (e.g., `/srv/Sync` on a secondary drive) that keep a copy of every folder, enable staggered file versioning, and cannot be unchecked in the TUI without `--unlock-archival` + typed `DELETE`.
- **Workstations & Laptops**: Subscribe only to the folders they need. Multi-disk machines can map `heavy_path` to a secondary volume and symlink heavy subfolders into `~/Sync/`.
- **Mobile Devices (Android)**: Subscribe only to lightweight folders (notes, inboxes, camera uploads, reading shelves), either via **Auto-Accept from a hub** (`auto_accept_from`) or direct REST API access.

### Security Model (Localhost + Tailscale Serve)

Syncthing's Web GUI grants full filesystem read/write control for the user running it. The recommended pattern separates **sync transport** from **control-plane access**:

- **Sync traffic (`22000/tcp+udp`, `21027/udp`)**: Runs directly over LAN and Tailscale using Syncthing's mutual-TLS device certificates.
- **Admin GUI/API (`8384`)**: Bound strictly to `127.0.0.1:8384` with user/password authentication, then proxied over your tailnet with `tailscale serve` for valid Let's Encrypt HTTPS (`https://<host>.<tailnet>.ts.net:8384/`) and zero LAN/Wi-Fi exposure.

---

## 2. Installing Syncthing v2 on Linux Nodes

Run Syncthing v2.x across all nodes so every host shares the SQLite database backend and clean `config.xml` behavior.

### Debian / Ubuntu

Install from the official `apt.syncthing.net` (`stable-v2`) repository and pin it above distro/ESM mirrors:

```bash
sudo mkdir -p /etc/apt/keyrings
sudo curl -fsSL -o /etc/apt/keyrings/syncthing-archive-keyring.gpg https://syncthing.net/release-key.gpg
echo "deb [signed-by=/etc/apt/keyrings/syncthing-archive-keyring.gpg] https://apt.syncthing.net/ syncthing stable-v2" \
  | sudo tee /etc/apt/sources.list.d/syncthing.list >/dev/null

# Pin apt.syncthing.net above Ubuntu Pro ESM (ESM assigns 510 to legacy 1.x packages)
sudo tee /etc/apt/preferences.d/90-syncthing.pref >/dev/null <<'EOF'
Package: syncthing*
Pin: origin "apt.syncthing.net"
Pin-Priority: 1001
EOF

sudo apt-get update && sudo apt-get install -y syncthing
```

Raise the `inotify` watch limit so large trees don't exhaust kernel watches:

```bash
echo "fs.inotify.max_user_watches=524288" | sudo tee /etc/sysctl.d/90-syncthing.conf >/dev/null
sudo sysctl -p /etc/sysctl.d/90-syncthing.conf
```

### Arch Linux

```bash
sudo pacman -S --needed syncthing
```

Arch defaults `fs.inotify.max_user_watches` to `524288` on modern kernels (verify with `sysctl fs.inotify.max_user_watches`).

### Firewall (UFW)

If UFW is active on a host, allow sync traffic on Tailscale + trusted LAN, and restrict port `8384` to `tailscale0` only:

```bash
sudo ufw allow in on tailscale0 to any port 22000 proto tcp comment 'syncthing-tailscale'
sudo ufw allow in on tailscale0 to any port 22000 proto udp comment 'syncthing-tailscale'
sudo ufw allow from 192.168.1.0/24 to any port 22000 proto tcp comment 'syncthing-lan'
sudo ufw allow from 192.168.1.0/24 to any port 22000 proto udp comment 'syncthing-lan'
sudo ufw allow from 192.168.1.0/24 to any port 21027 proto udp comment 'syncthing-discovery-lan'
sudo ufw allow in on tailscale0 to any port 8384 proto tcp comment 'syncthing-gui-tailscale'
```

---

## 3. Enabling the Headless Service & Tailscale Serve

On every Linux node:

```bash
# Allow user services to run when logged out
sudo loginctl enable-linger "$USER"

# Create sync root (plus heavy storage root if applicable)
mkdir -p ~/Sync
# Optional for multi-disk hosts: mkdir -p /srv/Sync

# Generate config and enable systemd user unit
syncthing generate
systemctl --user enable --now syncthing.service
```

Configure the GUI and Tailscale Serve proxy:

```bash
# Bind GUI to localhost only, require auth, allow tailnet Host header through proxy
syncthing cli config gui raw-address set 127.0.0.1:8384
syncthing cli config gui user set "$USER"
syncthing cli config gui password set "<STRONG_UNIQUE_PASSWORD>"
syncthing cli config gui raw-use-tls set false
syncthing cli config gui insecure-skip-host-check set true
syncthing cli config options start-browser set false

# Remove any auto-created monolithic default folder if present
syncthing cli config folders default delete 2>/dev/null || true

# Expose HTTPS over Tailscale only
tailscale serve --bg --https=8384 http://127.0.0.1:8384
```

Grab the node's **Device ID** and **API Key** for `fleet.toml`:

```bash
syncthing cli show system | python3 -c 'import sys,json; print(json.load(sys.stdin)["myID"])'
grep -oP '(?<=<apikey>)[^<]+' ~/.local/state/syncthing/config.xml
```

*(Note: Syncthing v1.x stored `config.xml` under `~/.config/syncthing/config.xml`; Syncthing v2.x uses `~/.local/state/syncthing/config.xml`.)*

---

## 4. Installing & Configuring `syncfleet-tui`

Install `syncfleet-tui` on whichever workstation(s) you manage the fleet from:

```bash
git clone <your-repo-url> ~/src/syncfleet-tui
cd ~/src/syncfleet-tui
uv sync
mkdir -p ~/.local/bin ~/.config/syncfleet-tui
ln -sfn ~/src/syncfleet-tui/.venv/bin/syncfleet-tui ~/.local/bin/syncfleet-tui
cp fleet.example.toml ~/.config/syncfleet-tui/fleet.toml
chmod 600 ~/.config/syncfleet-tui/fleet.toml
```

Edit `~/.config/syncfleet-tui/fleet.toml`:
- Set `archival = true` on your always-on full-archive hubs.
- Set `heavy_path` on machines with secondary bulk drives (e.g., `/srv/Sync` or `/data/Sync`).
- Supply each node's `api_key` (or `api_key_env` / `api_key_file`).

Verify connectivity across the fleet:

```bash
syncfleet-tui --once
```

---

## 5. Onboarding a New Desktop or Laptop

1. Follow Sections 2 and 3 on the new machine (install Syncthing v2, enable linger + `syncthing.service`, bind `127.0.0.1:8384`, enable `tailscale serve --bg --https=8384 http://127.0.0.1:8384`).
2. Add a `[[nodes]]` entry for the machine in `~/.config/syncfleet-tui/fleet.toml`.
3. *(Optional)* Pre-pair the new machine with your archival hub(s) so it shows up in Remote Devices immediately (otherwise `syncfleet-tui` pairs it automatically on first folder apply):
   ```bash
   # On the archival hub:
   syncthing cli config devices add --device-id "<NEW_NODE_DID>" --name "<new-node>" --addresses dynamic
   # On the new node:
   syncthing cli config devices add --device-id "<HUB_DID>" --name "<hub>" --addresses dynamic
   ```
4. Launch `syncfleet-tui`, toggle the desired folders onto the new machine, and press `a` to apply.
5. **Symlink convenience for `heavy_path` hosts**: If a folder was created under `heavy_path` (e.g. `/srv/Sync/Media`), add a local symlink `ln -sfn /srv/Sync/Media ~/Sync/Media` so `~/Sync/` stays uniform across every host.

---

## 6. Onboarding Android Phones & Tablets

### Step 1: Install Syncthing-Fork

Use **Syncthing-Fork** (`researchxxl/syncthing-android`, package ID `com.github.catfriend1.syncthingfork`), which bundles the current Syncthing v2 core and handles Android background execution, Doze mode, and scoped storage properly:

- **Recommended**: GitHub releases (`researchxxl/syncthing-android`) via **Komi Store** or **Obtainium**.
- **Fallback**: **F-Droid** (`com.github.catfriend1.syncthingfork`).
- Avoid mixing sources (signing keys differ) and avoid discontinued Google Play builds.

Grant **All Files Access** and set battery optimization to **Unrestricted** so background sync works reliably.

### Step 2: Clean Up the Default Folder & Set Folder Defaults

First launch on Android creates a default `Sync` folder (`/storage/emulated/0/Sync`). Remove it before pairing so your phone does not try to turn the entire `Sync` root into a monolithic share:

1. In Syncthing-Fork -> **Folders** tab, tap the default `Sync` folder and **Delete** it (this removes only the Syncthing config entry).
2. Open the left drawer -> **Web GUI**.
3. Tap **Actions** (top right) -> **Settings** -> **General** -> **Edit Folder Defaults**:
   - Set **Folder Path** to `/storage/emulated/0/Sync` (or `/storage/emulated/<user-id>/Sync`, e.g. `/storage/emulated/10/Sync`, if running inside a secondary Android/Fire OS user profile or work profile — using `/storage/emulated/0` from a secondary user causes `permission denied` / read-only fallback).
   - Switch to the **Advanced** tab inside Edit Folder Defaults and check **Ignore Permissions**.
   - Tap **Save**.

*(If a hub already prompted to add `"Sync"` from the phone, click **Ignore** on the hub.)*

### Step 3: Choose Integration Mode

#### Mode A: Auto-Accept Hub (Recommended — Zero Remote Port Exposure)

1. On the Android device -> **Devices** -> `+` -> add your primary archival hub's Device ID, and toggle **Auto Accept** ON.
2. On the hub, accept the pending device prompt (or run `syncthing cli config devices add --device-id "<MOBILE_DID>" --name "<device-name>" --addresses dynamic`).
3. Add the device to `~/.config/syncfleet-tui/fleet.toml`:
   ```toml
   [[nodes]]
   name = "phone"
   device_id = "XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX-XXXXXXX"
   platform = "android"
   role = "mobile"
   auto_accept_from = "hub"
   default_path = "/storage/emulated/0/Sync"
   ```
4. In `syncfleet-tui`, checking a folder onto `phone` shares it from the hub; the phone automatically accepts it into `/storage/emulated/0/Sync/<Folder>`.

#### Mode B: Direct REST API Control

If you want `syncfleet-tui` to query live progress and remove folders directly on the Android device:

1. In Syncthing-Fork -> **Settings** -> **Syncthing Options**:
   - Set **GUI Listen Address** to `0.0.0.0:8384` (or the device's Tailscale IP).
   - Enable HTTPS, set a strong GUI username/password, and copy the **API Key**.
2. Add a direct-API `[[nodes]]` entry in `fleet.toml` with `url = "https://<device>.<tailnet>.ts.net:8384"`, `api_key`, `platform = "android"`, and `verify_tls = false` (if using Syncthing's self-signed cert on Android). `syncfleet-tui` automatically sets `ignorePerms = true` for `platform = "android"`.

### Step 4: Camera Uploads & Inbox Safety

For phone camera folders or scan dropboxes:
- Press `m` in `syncfleet-tui` (or configure on the device) to set the mobile cell to **Send-Only (`[SO]`)** and enable `ignoreDelete` on the receiving server if an ingest script moves files out of the inbox. That prevents server-side cleanup from deleting original photos on the phone.

---

## 7. Creating & Migrating Folders (`syncfleet-tui add` or TUI `'n'`)

When migrating an existing directory (for example from Dropbox) or creating a new folder, `syncfleet-tui` automatically includes all `archival = true` hubs and enables 1-year **staggered file versioning** on them:

```bash
# Preview what will happen (paths, modes, archival versioning) without making changes
syncfleet-tui add notes --label Notes --nodes workstation --seed-from ~/Dropbox/Notes --dry-run

# Seed via rsync into the local Sync directory and register across archival hubs + workstation
syncfleet-tui add notes --label Notes --nodes workstation --seed-from ~/Dropbox/Notes

# Heavy-tier folder (uses heavy_path on nodes that define it, e.g. /srv/Sync/Books)
syncfleet-tui add books --label Books --heavy --nodes workstation --seed-from ~/Dropbox/Books
```

Inside the interactive TUI, pressing `n` opens the **Create New Synced Folder** dialog with archival nodes pre-checked and locked on, and pressing `a` creates the folder with staggered versioning enabled on archival hubs automatically.

---

## 8. Operational Tips & Safety Guardrails

- **Staggered File Versioning on Archival Hubs**: `syncfleet-tui` automatically enables `staggered` versioning (365-day `maxAge`) when creating folders on `archival = true` nodes so accidental edits or sync conflicts remain recoverable.
- **Asynchronous Replication**: After pressing `a` in `syncfleet-tui` (or running `syncfleet-tui add`), Syncthing creates `.stfolder` immediately while block exchange finishes in the background over the next 10–40 seconds (press `r` to refresh live status).
- **Safe Unchecking**: Unchecking a cell in `syncfleet-tui` stops synchronization for that folder on that device without deleting files already on disk.
- **Archival Coverage**: Press `f` in `syncfleet-tui` at any time to stage fixes for asymmetric shares or folders missing from an archival node.
