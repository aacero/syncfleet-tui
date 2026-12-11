#!/usr/bin/env bash
# Install syncfleet-tui locally using uv (or pip fallback) and initialize fleet.toml.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${SYNCFLEET_BIN_DIR:-$HOME/.local/bin}"
CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/syncfleet-tui"
CFG_FILE="$CFG_DIR/fleet.toml"

usage() {
  cat <<'EOF'
Usage: scripts/install.sh [--no-config] [--bin-dir DIR]

Installs syncfleet-tui into the repo .venv via uv (or python3 -m venv + pip),
links the executable into ~/.local/bin/syncfleet-tui, and copies fleet.example.toml
to ~/.config/syncfleet-tui/fleet.toml (mode 600) if it does not already exist.
EOF
}

INIT_CFG=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-config) INIT_CFG=0; shift ;;
    --bin-dir) BIN_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

cd "$REPO_DIR"

if command -v uv >/dev/null 2>&1; then
  echo "Installing dependencies with uv..."
  uv sync
else
  echo "uv not found; falling back to python3 -m venv + pip..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -e .
fi

mkdir -p "$BIN_DIR"
ln -sfn "$REPO_DIR/.venv/bin/syncfleet-tui" "$BIN_DIR/syncfleet-tui"
echo "Linked: $BIN_DIR/syncfleet-tui -> $REPO_DIR/.venv/bin/syncfleet-tui"

if [[ "$INIT_CFG" == "1" ]]; then
  mkdir -p "$CFG_DIR"
  if [[ -e "$CFG_FILE" ]]; then
    echo "Keeping existing config: $CFG_FILE"
  else
    cp "$REPO_DIR/fleet.example.toml" "$CFG_FILE"
    chmod 600 "$CFG_FILE"
    echo "Created starter config (mode 600): $CFG_FILE"
    echo "Edit $CFG_FILE with your nodes, URLs, and Syncthing API keys."
  fi
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: add $BIN_DIR to your PATH (e.g. export PATH=\"$BIN_DIR:\$PATH\")." ;;
esac

echo "Done. Run: syncfleet-tui --once"
