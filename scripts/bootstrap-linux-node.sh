#!/usr/bin/env bash
# Bootstrap Syncthing v2 + Tailscale Serve + optional UFW on a Debian/Ubuntu or Arch node,
# then print a ready-to-paste [[nodes]] block for ~/.config/syncfleet-tui/fleet.toml.
set -euo pipefail

ROLE="workstation"
ARCHIVAL=0
HEAVY_PATH=""
SYNC_ROOT="$HOME/Sync"
LAN_CIDR="192.168.1.0/24"
USE_UFW=1
USE_TAILSCALE=1
AUTO_PW=0
GUI_PASS=""
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: scripts/bootstrap-linux-node.sh [OPTIONS]

Installs Syncthing v2 (with apt pin 1001 on Debian/Ubuntu to bypass older distro/ESM 1.x),
enables systemd user lingering + syncthing.service, binds the Web GUI strictly to
127.0.0.1:8384 with authentication, configures Tailscale Serve HTTPS proxy on :8384,
opens optional UFW rules, and prints a [[nodes]] snippet for fleet.toml.

Options:
  --archival              Mark node as archival hub (sets role=hub unless --role given)
  --role ROLE             Node role for snippet: hub | workstation | laptop (default: workstation)
  --heavy-path DIR        Optional bulk storage root (e.g. /srv/Sync or /data/Sync)
  --sync-root DIR         Default sync root (default: ~/Sync)
  --lan-cidr CIDR         Trusted LAN subnet for UFW sync/discovery (default: 192.168.1.0/24)
  --no-ufw                Skip UFW firewall changes
  --no-tailscale          Skip tailscale serve setup (prints localhost URL instead)
  --auto-password         Generate a random GUI password instead of prompting
  --dry-run               Print planned commands without modifying the system
  -h, --help              Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --archival) ARCHIVAL=1; ROLE="hub"; shift ;;
    --role) ROLE="$2"; shift 2 ;;
    --heavy-path) HEAVY_PATH="$2"; shift 2 ;;
    --sync-root) SYNC_ROOT="$2"; shift 2 ;;
    --lan-cidr) LAN_CIDR="$2"; shift 2 ;;
    --no-ufw) USE_UFW=0; shift ;;
    --no-tailscale) USE_TAILSCALE=0; shift ;;
    --auto-password) AUTO_PW=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

run() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

if [[ "$DRY_RUN" == "0" && -z "$GUI_PASS" ]]; then
  if [[ "$AUTO_PW" == "1" ]]; then
    GUI_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  else
    read -r -s -p "Enter new Syncthing Web GUI password for $USER: " GUI_PASS
    echo
    if [[ -z "$GUI_PASS" ]]; then
      echo "Error: password cannot be empty (or pass --auto-password)." >&2
      exit 1
    fi
  fi
fi

# 1. Install Syncthing v2
if command -v apt-get >/dev/null 2>&1; then
  echo "Detected Debian/Ubuntu (apt)."
  run sudo mkdir -p /etc/apt/keyrings
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] configure apt.syncthing.net stable-v2 + pin 1001 + fs.inotify.max_user_watches=524288"
  else
    sudo curl -fsSL -o /etc/apt/keyrings/syncthing-archive-keyring.gpg https://syncthing.net/release-key.gpg
    echo "deb [signed-by=/etc/apt/keyrings/syncthing-archive-keyring.gpg] https://apt.syncthing.net/ syncthing stable-v2" \
      | sudo tee /etc/apt/sources.list.d/syncthing.list >/dev/null
    sudo tee /etc/apt/preferences.d/90-syncthing.pref >/dev/null <<'EOF'
Package: syncthing*
Pin: origin "apt.syncthing.net"
Pin-Priority: 1001
EOF
    sudo apt-get update
    sudo apt-get install -y syncthing
    echo "fs.inotify.max_user_watches=524288" | sudo tee /etc/sysctl.d/90-syncthing.conf >/dev/null
    sudo sysctl -p /etc/sysctl.d/90-syncthing.conf >/dev/null
  fi
elif command -v pacman >/dev/null 2>&1; then
  echo "Detected Arch Linux (pacman)."
  run sudo pacman -S --needed --noconfirm syncthing
else
  echo "Unsupported package manager. Install Syncthing v2 manually, then re-run Sections 3-4 of docs/SETUP.md." >&2
  exit 1
fi

# 2. Optional UFW rules
if [[ "$USE_UFW" == "1" ]] && command -v ufw >/dev/null 2>&1; then
  if sudo ufw status 2>/dev/null | grep -qi "Status: active"; then
    echo "Configuring active UFW rules (LAN=$LAN_CIDR, GUI restricted to tailscale0)..."
    run sudo ufw allow in on tailscale0 to any port 22000 proto tcp comment 'syncthing-tailscale'
    run sudo ufw allow in on tailscale0 to any port 22000 proto udp comment 'syncthing-tailscale'
    run sudo ufw allow from "$LAN_CIDR" to any port 22000 proto tcp comment 'syncthing-lan'
    run sudo ufw allow from "$LAN_CIDR" to any port 22000 proto udp comment 'syncthing-lan'
    run sudo ufw allow from "$LAN_CIDR" to any port 21027 proto udp comment 'syncthing-discovery-lan'
    run sudo ufw allow in on tailscale0 to any port 8384 proto tcp comment 'syncthing-gui-tailscale'
  else
    echo "UFW installed but inactive; skipping firewall rules."
  fi
fi

# 3. User linger, directories, systemd user service
run sudo loginctl enable-linger "$USER"
run mkdir -p "$SYNC_ROOT"
if [[ -n "$HEAVY_PATH" ]]; then
  run mkdir -p "$HEAVY_PATH"
fi

if [[ "$DRY_RUN" == "0" ]]; then
  if [[ ! -f "$HOME/.local/state/syncthing/config.xml" && ! -f "$HOME/.config/syncthing/config.xml" ]]; then
    syncthing generate
  fi
fi

run systemctl --user enable --now syncthing.service

# Wait briefly for CLI socket
if [[ "$DRY_RUN" == "0" ]]; then
  for _ in $(seq 1 15); do
    if syncthing cli show system >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi

# 4. Secure GUI settings
run syncthing cli config gui raw-address set 127.0.0.1:8384
run syncthing cli config gui user set "$USER"
if [[ "$DRY_RUN" == "0" ]]; then
  syncthing cli config gui password set "$GUI_PASS"
else
  echo "[dry-run] syncthing cli config gui password set <REDACTED>"
fi
run syncthing cli config gui raw-use-tls set false
run syncthing cli config gui insecure-skip-host-check set true
run syncthing cli config options start-browser set false
run syncthing cli config options ur-accepted set -1
if [[ "$DRY_RUN" == "0" ]]; then
  syncthing cli config folders default delete 2>/dev/null || true
fi

# 5. Tailscale Serve HTTPS proxy
TS_DNS=""
if [[ "$USE_TAILSCALE" == "1" ]] && command -v tailscale >/dev/null 2>&1; then
  run tailscale serve --bg --https=8384 http://127.0.0.1:8384
  if [[ "$DRY_RUN" == "0" ]]; then
    TS_DNS="$(tailscale status --json 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print((d.get("Self",{}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true)"
  fi
fi

if [[ "$DRY_RUN" == "1" ]]; then
  echo "Dry run finished."
  exit 0
fi

# 6. Print fleet.toml snippet
CFG_XML="$HOME/.local/state/syncthing/config.xml"
if [[ ! -f "$CFG_XML" ]]; then
  CFG_XML="$HOME/.config/syncthing/config.xml"
fi
API_KEY="$(grep -oP '(?<=<apikey>)[^<]+' "$CFG_XML" | head -n1)"
DEVICE_ID="$(syncthing cli show system | python3 -c 'import sys,json; print(json.load(sys.stdin)["myID"])')"
HOST_SHORT="$(hostname -s)"
NODE_URL="${TS_DNS:+https://${TS_DNS}:8384}"
NODE_URL="${NODE_URL:-http://127.0.0.1:8384}"

cat <<EOF

========================================================================
Syncthing node bootstrapped! Paste this into ~/.config/syncfleet-tui/fleet.toml:
========================================================================

[[nodes]]
name = "$HOST_SHORT"
url = "$NODE_URL"
api_key = "$API_KEY"
device_id = "$DEVICE_ID"
platform = "linux"
role = "$ROLE"
EOF
if [[ "$ARCHIVAL" == "1" ]]; then
  echo "archival = true"
fi
echo "default_path = \"$SYNC_ROOT\""
if [[ -n "$HEAVY_PATH" ]]; then
  echo "heavy_path = \"$HEAVY_PATH\""
fi
if [[ "$AUTO_PW" == "1" ]]; then
  echo ""
  echo "# Generated Web GUI password (user=$USER): $GUI_PASS"
fi
