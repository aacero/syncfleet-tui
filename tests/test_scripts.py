from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_rewrite_module():
    path = REPO_ROOT / "scripts" / "rewrite-migrated-symlinks.py"
    spec = importlib.util.spec_from_file_location("rewrite_migrated_symlinks", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_rewrite_migrated_symlinks_dry_run_and_apply(tmp_path: Path) -> None:
    mod = _load_rewrite_module()
    old_root = tmp_path / "Dropbox"
    sync_root = tmp_path / "Sync"
    books = sync_root / "Books"
    notes = sync_root / "Notes"
    (books / "sub").mkdir(parents=True)
    notes.mkdir(parents=True)

    target_same = books / "a.epub"
    target_same.write_text("x", encoding="utf-8")
    target_cross = notes / "readme.txt"
    target_cross.write_text("y", encoding="utf-8")

    same_link = books / "sub" / "link_a.epub"
    cross_link = books / "link_note.txt"
    unmig_link = books / "unmigrated.txt"
    same_link.symlink_to(old_root / "Books" / "a.epub")
    cross_link.symlink_to(old_root / "Notes" / "readme.txt")
    unmig_link.symlink_to(old_root / "Other" / "foo.txt")

    roots = {"Books": books, "Notes": notes}

    # Dry-run must not modify links on disk
    rel_cnt, cross_cnt, unmig = mod.rewrite_symlinks(roots, old_root, sync_root, apply=False)
    assert (rel_cnt, cross_cnt) == (1, 1)
    assert len(unmig) == 1
    assert os.readlink(same_link) == str(old_root / "Books" / "a.epub")

    # Apply rewrites same-folder to relative and cross-folder to sync_root/<Folder>/...
    rel_cnt2, cross_cnt2, unmig2 = mod.rewrite_symlinks(roots, old_root, sync_root, apply=True)
    assert (rel_cnt2, cross_cnt2) == (1, 1)
    assert len(unmig2) == 1
    assert os.readlink(same_link) == "../a.epub"
    assert same_link.resolve() == target_same.resolve()
    assert os.readlink(cross_link) == str(sync_root / "Notes" / "readme.txt")
    assert cross_link.resolve() == target_cross.resolve()


def test_link_heavy_folders_script(tmp_path: Path) -> None:
    heavy = tmp_path / "srv" / "Sync"
    sync = tmp_path / "home" / "Sync"
    (heavy / "Books" / ".stfolder").mkdir(parents=True)
    (heavy / "NotSynced").mkdir(parents=True)

    res = subprocess.run(
        [str(REPO_ROOT / "scripts" / "link-heavy-folders.sh"), str(heavy), str(sync)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Created symlink" in res.stdout
    assert (sync / "Books").is_symlink()
    assert (sync / "Books").resolve() == (heavy / "Books").resolve()
    assert not (sync / "NotSynced").exists()
