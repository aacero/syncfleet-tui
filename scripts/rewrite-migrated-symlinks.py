#!/usr/bin/env python3
"""Rewrite absolute legacy cloud-drive symlinks inside ~/Sync folders.

When migrating from a monolithic cloud folder (e.g. ~/Dropbox) into per-dataset
Syncthing folders under ~/Sync, internal deduplication symlinks that previously
pointed to /home/user/Dropbox/<Folder>/... will break on machines without the
old cloud folder or once the old service is retired.

This utility scans one or more Syncthing folder roots and rewrites symlinks
pointing into --old-root:
- Same-folder targets -> portable relative symlinks
- Cross-folder targets -> <sync_root>/<Folder>/... (resolving via ~/Sync symlinks)

Runs in dry-run mode unless --apply is passed.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def rewrite_symlinks(
    folder_roots: dict[str, Path],
    old_root: Path,
    sync_root: Path,
    *,
    apply: bool = False,
) -> tuple[int, int, list[tuple[str, str]]]:
    old_prefix = str(old_root).rstrip("/") + "/"
    rel_count = 0
    cross_count = 0
    unmigrated: list[tuple[str, str]] = []

    for folder_name, root in folder_roots.items():
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            for name in [*dirnames, *filenames]:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    continue
                target = os.readlink(p)
                if not target.startswith(old_prefix):
                    continue
                rel_old = target[len(old_prefix) :]
                top = rel_old.split("/", 1)[0]
                rest = rel_old.split("/", 1)[1] if "/" in rel_old else ""
                if top not in folder_roots:
                    unmigrated.append((str(p), target))
                    continue

                if top == folder_name:
                    real_target = root / rest if rest else root
                    new_target = os.path.relpath(real_target, start=p.parent)
                    rel_count += 1
                else:
                    new_target = str(sync_root / rel_old)
                    cross_count += 1

                if apply:
                    p.unlink()
                    p.symlink_to(new_target)
                else:
                    print(f"[dry-run] {p}: {target} -> {new_target}")

    return rel_count, cross_count, unmigrated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--old-root",
        type=Path,
        required=True,
        help="Old cloud folder prefix to replace (e.g. /home/alice/Dropbox)",
    )
    parser.add_argument(
        "--sync-root",
        type=Path,
        default=Path.home() / "Sync",
        help="Canonical Sync root containing <Folder> entries/symlinks (default: ~/Sync)",
    )
    parser.add_argument(
        "--folders",
        nargs="+",
        required=True,
        help="Migrated folder names under --sync-root (e.g. Books Calibre Apps)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually rewrite symlinks on disk (default: dry-run only)",
    )
    args = parser.parse_args(argv)

    sync_root = args.sync_root.expanduser()
    roots = {name: (sync_root / name).resolve() if (sync_root / name).is_symlink() else (sync_root / name) for name in args.folders}
    rel_cnt, cross_cnt, unmigrated = rewrite_symlinks(
        roots,
        args.old_root.expanduser(),
        sync_root,
        apply=args.apply,
    )
    mode = "Applied" if args.apply else "Dry-run"
    print(f"{mode}: {rel_cnt} relative symlink(s), {cross_cnt} cross-folder symlink(s).")
    if unmigrated:
        print(f"Skipped {len(unmigrated)} symlink(s) pointing outside --folders:")
        for src, tgt in unmigrated[:20]:
            print(f"  {src} -> {tgt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
