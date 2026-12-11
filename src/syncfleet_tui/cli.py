from __future__ import annotations

import argparse
import asyncio
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .app import SyncFleetApp
from .config import DEFAULT_CONFIG_PATH, FleetConfig, load_fleet_config
from .model import FleetMatrix, FolderMeta, apply_plan, format_bytes, poll_fleet

MODE_ALIASES = {
    "rw": "sendreceive",
    "sendreceive": "sendreceive",
    "so": "sendonly",
    "sendonly": "sendonly",
    "ro": "receiveonly",
    "receiveonly": "receiveonly",
}


def render_snapshot(matrix: FleetMatrix) -> str:
    nodes = matrix.node_names
    node_headers: list[str] = []
    for n in nodes:
        ncfg = matrix.config.get_node(n)
        st = matrix.node_states[n]
        hdr_name = ncfg.header_name if ncfg else n
        arc = "/ARC" if (ncfg and ncfg.is_archival) else ""
        if ncfg and ncfg.auto_accept_from:
            tag = f"MOB{arc}"
        elif st.online:
            tag = f"ON{arc}"
        else:
            tag = f"OFF{arc}"
        node_headers.append(f"{hdr_name}[{tag}]")
    headers = ["Folder (ID)", "Size", *node_headers]
    rows: list[list[str]] = []
    corpus_bytes = 0
    for fid in sorted(matrix.folders.keys()):
        meta = matrix.folders[fid]
        corpus_bytes += meta.global_bytes
        row = [f"{meta.label} ({fid})", format_bytes(meta.global_bytes)]
        for n in nodes:
            row.append(matrix.get_cell(fid, n).render())
        rows.append(row)

    total_row: list[str] | None = None
    if rows:
        total_row = ["Total Used", format_bytes(corpus_bytes)]
        for n in nodes:
            total_b, _cnt, _proj, known = matrix.node_total_bytes(n)
            total_row.append(format_bytes(total_b) if known else "offline")

    widths = [len(h) for h in headers]
    for r in rows:
        for i, col in enumerate(r):
            widths[i] = max(widths[i], len(col))
    if total_row:
        for i, col in enumerate(total_row):
            widths[i] = max(widths[i], len(col))

    def fmt_row(cols: list[str]) -> str:
        return "  ".join(col.ljust(widths[i]) for i, col in enumerate(cols))

    sep = "  ".join("-" * w for w in widths)
    lines = [fmt_row(headers), sep]
    if not rows:
        lines.append("(no folders discovered)")
    else:
        lines.extend(fmt_row(r) for r in rows)
        if total_row:
            lines.append(sep)
            lines.append(fmt_row(total_row))

    asym = matrix.detect_asymmetries()
    if asym:
        lines.append("")
        lines.append("Asymmetries detected:")
        for fid, src, missing in asym:
            lines.append(f"  {fid}: {src} lists {missing}, but {missing} is not sharing back")

    missing_arch = matrix.detect_missing_archival()
    if missing_arch:
        lines.append("")
        lines.append("Archival coverage gaps:")
        for fid, arch_node in missing_arch:
            lines.append(f"  {fid}: missing on archival node {arch_node}")

    return "\n".join(lines)


def _parse_node_list(values: list[str]) -> list[str]:
    result: list[str] = []
    for raw in values:
        for part in raw.split(","):
            name = part.strip()
            if name and name not in result:
                result.append(name)
    return result


def _resolve_seed_node(cfg: FleetConfig, explicit_node: str | None) -> str:
    if explicit_node:
        if not cfg.get_node(explicit_node):
            raise ValueError(f"Unknown --seed-node '{explicit_node}' in {cfg.config_path}")
        return explicit_node
    hostname = socket.gethostname()
    if cfg.get_node(hostname):
        return hostname
    for n in cfg.nodes:
        if "127.0.0.1" in n.url or "localhost" in n.url:
            return n.name
    raise ValueError(
        f"Cannot auto-detect local seed node (hostname '{hostname}' not in {cfg.config_path}); "
        "pass --seed-node <name>."
    )


def _run_seed_rsync(src: Path, dst: Path) -> None:
    if not src.is_dir():
        raise FileNotFoundError(f"--seed-from directory does not exist: {src}")
    rsync_bin = shutil.which("rsync")
    if not rsync_bin:
        raise RuntimeError("rsync is required for --seed-from but was not found on PATH")
    dst.mkdir(parents=True, exist_ok=True)
    cmd = [rsync_bin, "-a", f"{str(src).rstrip('/')}/", f"{str(dst).rstrip('/')}/"]
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"rsync failed with exit code {proc.returncode}")


async def _execute_add(cfg: FleetConfig, args: argparse.Namespace) -> int:
    mode_key = str(args.mode).strip().lower()
    if mode_key not in MODE_ALIASES:
        print(f"Error: invalid --mode '{args.mode}' (use RW, SO, or RO)", file=sys.stderr)
        return 1
    target_mode = MODE_ALIASES[mode_key]

    requested_nodes = _parse_node_list(args.nodes or [])
    for n in requested_nodes:
        if not cfg.get_node(n):
            print(f"Error: unknown node '{n}' in {cfg.config_path}", file=sys.stderr)
            return 1

    participants: list[tuple[str, str]] = []
    seen: set[str] = set()

    if not args.no_archival:
        for ncfg in cfg.nodes:
            if ncfg.is_archival and ncfg.name not in seen:
                seen.add(ncfg.name)
                participants.append((ncfg.name, "sendreceive"))

    if args.all_nodes:
        for ncfg in cfg.nodes:
            if ncfg.name not in seen:
                seen.add(ncfg.name)
                participants.append((ncfg.name, target_mode))
    else:
        for n in requested_nodes:
            if n not in seen:
                seen.add(n)
                participants.append((n, target_mode))

    if not participants:
        print("Error: no target nodes selected (pass --nodes or remove --no-archival).", file=sys.stderr)
        return 1

    seed_node: str | None = None
    seed_dst: Path | None = None
    leaf_name = args.path_name or args.label or args.folder_id
    if args.seed_from:
        try:
            seed_node = _resolve_seed_node(cfg, args.seed_node)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        seed_cfg = cfg.get_node(seed_node)
        assert seed_cfg is not None
        if seed_node not in seen:
            seen.add(seed_node)
            participants.append((seed_node, "sendreceive" if seed_cfg.is_archival else target_mode))
        seed_dst = Path(seed_cfg.folder_path_for(args.folder_id, leaf_name, heavy=args.heavy))

    matrix = await poll_fleet(cfg)
    meta = matrix.folders.get(args.folder_id) or FolderMeta(
        folder_id=args.folder_id,
        label=args.label or args.folder_id,
        heavy=bool(args.heavy),
        path_name=args.path_name or "",
    )
    if args.heavy:
        meta.heavy = True
    if args.path_name:
        meta.path_name = args.path_name

    staged: dict[tuple[str, str], str] = {}
    for node_name, mode in participants:
        cur = matrix.get_cell(args.folder_id, node_name).mode
        if cur != mode:
            staged[(args.folder_id, node_name)] = mode

    plan = matrix.validate_changes(staged, new_folders={args.folder_id: meta})

    print(f"Folder: {meta.label} (id={meta.folder_id}, heavy={meta.heavy})")
    if seed_dst and args.seed_from:
        print(f"Seed:   {Path(args.seed_from).expanduser()} -> {seed_dst} (on {seed_node})")
    print("Targets:")
    for node_name, mode in participants:
        ncfg = cfg.get_node(node_name)
        assert ncfg is not None
        cur_cell = matrix.get_cell(args.folder_id, node_name)
        path_str = cur_cell.path or ncfg.folder_path_for(args.folder_id, leaf_name, heavy=meta.heavy)
        ver_str = " [staggered versioning]" if (ncfg.is_archival and cur_cell.mode == "off") else ""
        change_str = "already set" if (args.folder_id, node_name) not in staged else f"{cur_cell.mode} -> {mode}"
        print(f"  - {node_name}: {change_str} @ {path_str}{ver_str}")

    if plan.warnings:
        print("Warnings:")
        for w in plan.warnings:
            print(f"  [{w.severity}] {w.message}")

    if plan.has_blocked:
        print("Aborted: plan has blocked operations.", file=sys.stderr)
        return 1

    if args.dry_run:
        print("Dry run complete; no changes made.")
        return 0

    if not staged and not args.seed_from:
        print("Nothing to change; all selected nodes already match.")
        return 0

    if (plan.has_critical or plan.warnings) and not args.yes:
        if not sys.stdin.isatty():
            print("Warnings present; re-run with --yes to apply non-interactively.", file=sys.stderr)
            return 1
        reply = input("Proceed? [y/N] ").strip().lower()
        if reply not in ("y", "yes"):
            print("Cancelled.")
            return 1

    if args.seed_from and seed_dst is not None:
        try:
            _run_seed_rsync(Path(args.seed_from).expanduser(), seed_dst)
        except Exception as exc:
            print(f"Seed failed: {exc}", file=sys.stderr)
            return 1

    if staged:
        logs = await apply_plan(matrix, plan)
        for line in logs:
            print(line)
    return 0


def _build_add_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="syncfleet-tui add",
        description="Add or extend a synced folder across archival hubs and selected nodes",
    )
    parser.add_argument("folder_id", help="Syncthing folder ID (e.g. docs, chess, notes)")
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to fleet.toml (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument("--label", default="", help="Display label (default: folder_id)")
    parser.add_argument(
        "--path-name",
        default="",
        help="Directory leaf name under Sync root (default: label or folder_id)",
    )
    parser.add_argument(
        "--heavy",
        action="store_true",
        help="Use heavy_path (e.g. /srv/Sync) on nodes that define it",
    )
    parser.add_argument(
        "--nodes",
        action="append",
        default=[],
        help="Comma-separated non-archival node names to include (archival hubs auto-included)",
    )
    parser.add_argument(
        "--all-nodes",
        action="store_true",
        help="Include all configured nodes in fleet.toml",
    )
    parser.add_argument(
        "--mode",
        default="RW",
        help="Sync mode for non-archival --nodes: RW, SO, or RO (default: RW)",
    )
    parser.add_argument(
        "--no-archival",
        action="store_true",
        help="Do not automatically include archival nodes",
    )
    parser.add_argument(
        "--seed-from",
        type=Path,
        default=None,
        help="Local directory to rsync into the local node's Sync folder before creating in Syncthing",
    )
    parser.add_argument(
        "--seed-node",
        default=None,
        help="Node name owning the local filesystem for --seed-from (default: local hostname)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned paths, versioning, and warnings without applying changes",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Apply without prompting if non-blocked warnings occur",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # Support `syncfleet-tui add ...` as well as `syncfleet-tui -c path add ...`
    if "add" in raw_argv:
        idx = raw_argv.index("add")
        pre = raw_argv[:idx]
        post = raw_argv[idx + 1 :]
        add_parser = _build_add_parser()
        args = add_parser.parse_args(pre + post)
        try:
            cfg = load_fleet_config(args.config)
        except Exception as exc:
            print(f"Error loading config: {exc}", file=sys.stderr)
            return 1
        return asyncio.run(_execute_add(cfg, args))

    parser = argparse.ArgumentParser(
        description="Syncthing Fleet Folder x Machine Matrix TUI (use 'syncfleet-tui add --help' for CLI folder creation)"
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to fleet.toml (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print current Folder x Machine matrix snapshot to stdout and exit",
    )
    parser.add_argument(
        "--unlock-archival",
        action="store_true",
        help="Allow unchecking folders on archival nodes (requires typed DELETE confirmation)",
    )
    args = parser.parse_args(raw_argv)

    try:
        cfg = load_fleet_config(args.config)
    except Exception as exc:
        print(f"Error loading config: {exc}", file=sys.stderr)
        return 1

    if args.once:
        matrix = asyncio.run(poll_fleet(cfg))
        print(render_snapshot(matrix))
        return 0

    app = SyncFleetApp(cfg, unlock_archival=args.unlock_archival)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
