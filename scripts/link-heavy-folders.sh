#!/usr/bin/env bash
# Create ~/Sync/<Folder> symlinks for all Syncthing folders stored under a heavy_path directory.
set -euo pipefail

HEAVY_DIR="${1:-}"
SYNC_DIR="${2:-$HOME/Sync}"
PRUNE=0

usage() {
  cat <<'EOF'
Usage: scripts/link-heavy-folders.sh HEAVY_DIR [SYNC_DIR] [--prune]

Scans HEAVY_DIR (for example /srv/Sync or /data/Sync) for subdirectories containing a
.stfolder marker and ensures SYNC_DIR/<name> -> HEAVY_DIR/<name> symlinks exist.

Options:
  --prune     Remove broken symlinks in SYNC_DIR that point into HEAVY_DIR
  -h, --help  Show this help
EOF
}

ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --prune) PRUNE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) ARGS+=("$1"); shift ;;
  esac
done

HEAVY_DIR="${ARGS[0]:-}"
SYNC_DIR="${ARGS[1]:-$HOME/Sync}"

if [[ -z "$HEAVY_DIR" ]]; then
  usage >&2
  exit 2
fi
if [[ ! -d "$HEAVY_DIR" ]]; then
  echo "Heavy directory does not exist: $HEAVY_DIR" >&2
  exit 1
fi

mkdir -p "$SYNC_DIR"
created=0
skipped=0

for dir in "$HEAVY_DIR"/*; do
  [[ -d "$dir" ]] || continue
  [[ -e "$dir/.stfolder" ]] || continue
  name="$(basename "$dir")"
  link="$SYNC_DIR/$name"
  if [[ -L "$link" ]]; then
    cur="$(readlink "$link")"
    if [[ "$cur" == "$dir" ]]; then
      skipped=$((skipped + 1))
      continue
    fi
    ln -sfn "$dir" "$link"
    echo "Updated symlink: $link -> $dir"
    created=$((created + 1))
  elif [[ -e "$link" ]]; then
    echo "Warning: $link already exists and is not a symlink; skipping." >&2
  else
    ln -s "$dir" "$link"
    echo "Created symlink: $link -> $dir"
    created=$((created + 1))
  fi
done

if [[ "$PRUNE" == "1" ]]; then
  for entry in "$SYNC_DIR"/*; do
    [[ -L "$entry" ]] || continue
    tgt="$(readlink "$entry")"
    if [[ "$tgt" == "$HEAVY_DIR/"* && ! -e "$entry" ]]; then
      rm -f "$entry"
      echo "Pruned broken symlink: $entry -> $tgt"
    fi
  done
fi

echo "Done (linked/updated=$created, unchanged=$skipped)."
