from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "syncfleet-tui" / "fleet.toml"


@dataclass(slots=True)
class NodeConfig:
    name: str
    url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    api_key_file: str = ""
    device_id: str = ""
    platform: str = "linux"
    role: str = "workstation"
    default_path: str = "~/Sync"
    heavy_path: str = ""
    auto_accept_from: str = ""
    verify_tls: bool = True
    archival: bool = False
    display_name: str = ""

    @property
    def header_name(self) -> str:
        return self.display_name or self.name

    @property
    def is_archival(self) -> bool:
        return self.archival or self.role == "archival"

    @property
    def is_direct_api(self) -> bool:
        return bool(self.url and not self.auto_accept_from)

    def resolve_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            val = os.environ.get(self.api_key_env, "").strip()
            if val:
                return val
        if self.api_key_file:
            p = Path(self.api_key_file).expanduser()
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace").strip()
                m = re.search(r"<apikey>([^<]+)</apikey>", text)
                if m:
                    return m.group(1).strip()
                return text
        return ""

    def folder_path_for(self, folder_id: str, label: str = "", heavy: bool = False) -> str:
        raw_base = self.heavy_path if (heavy and self.heavy_path) else self.default_path
        base = os.path.expanduser(raw_base)
        leaf = (label or folder_id).strip().replace("/", "_")
        return f"{base.rstrip('/')}/{leaf}"


@dataclass(slots=True)
class FleetConfig:
    nodes: list[NodeConfig]
    config_path: Path

    def get_node(self, name: str) -> NodeConfig | None:
        for n in self.nodes:
            if n.name == name:
                return n
        return None


def load_fleet_config(path: Path | None = None) -> FleetConfig:
    cfg_path = (path or DEFAULT_CONFIG_PATH).expanduser()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Fleet config not found: {cfg_path}")

    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    nodes: list[NodeConfig] = []
    for entry in raw.get("nodes", []):
        nodes.append(
            NodeConfig(
                name=str(entry["name"]),
                url=str(entry.get("url", "")).rstrip("/"),
                api_key=str(entry.get("api_key", "")),
                api_key_env=str(entry.get("api_key_env", "")),
                api_key_file=str(entry.get("api_key_file", "")),
                device_id=str(entry.get("device_id", "")),
                platform=str(entry.get("platform", "linux")),
                role=str(entry.get("role", "workstation")),
                default_path=str(entry.get("default_path", "~/Sync")),
                heavy_path=str(entry.get("heavy_path", "")),
                auto_accept_from=str(entry.get("auto_accept_from", "")),
                verify_tls=bool(entry.get("verify_tls", True)),
                archival=bool(entry.get("archival", False)),
                display_name=str(entry.get("display_name", "")).strip(),
            )
        )
    if not nodes:
        raise ValueError(f"No [[nodes]] configured in {cfg_path}")
    return FleetConfig(nodes=nodes, config_path=cfg_path)


def save_node_display_name(config_path: Path, node_name: str, display_name: str) -> None:
    """Persist or clear `display_name` for a `[[nodes]]` entry while preserving comments/formatting."""
    cfg_path = config_path.expanduser()
    text = cfg_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)

    # Split into preamble + [[nodes]] blocks
    header_indices = [
        idx
        for idx, line in enumerate(lines)
        if re.match(r"^\s*\[\[nodes\]\]\s*(#.*)?$", line)
    ]
    if not header_indices:
        raise ValueError(f"No [[nodes]] sections found in {cfg_path}")

    ranges: list[tuple[int, int]] = []
    for pos, start in enumerate(header_indices):
        end = header_indices[pos + 1] if pos + 1 < len(header_indices) else len(lines)
        ranges.append((start, end))

    clean_display = "" if (not display_name.strip() or display_name.strip() == node_name) else display_name.strip()
    updated = False

    for start, end in ranges:
        block_lines = lines[start:end]
        block_text = "".join(block_lines)
        try:
            parsed = tomllib.loads(block_text)
        except Exception:
            continue
        entries = parsed.get("nodes") or []
        if not entries or str(entries[0].get("name", "")) != node_name:
            continue

        new_block: list[str] = []
        disp_re = re.compile(r"^(\s*)display_name\s*=.*$")
        name_re = re.compile(r"^(\s*)name\s*=.*$")
        replaced_disp = False
        newline = "\n"
        for ln in block_lines:
            if ln.endswith("\r\n"):
                newline = "\r\n"
                break
            if ln.endswith("\n"):
                newline = "\n"
                break

        for ln in block_lines:
            if (m_disp := disp_re.match(ln)) is not None:
                if clean_display and not replaced_disp:
                    indent = m_disp.group(1)
                    new_block.append(f"{indent}display_name = {json.dumps(clean_display)}{newline}")
                    replaced_disp = True
                # If clearing display_name (or duplicate), omit this line
                continue
            new_block.append(ln)
            if clean_display and not replaced_disp and (m_name := name_re.match(ln)) is not None:
                indent = m_name.group(1)
                new_block.append(f"{indent}display_name = {json.dumps(clean_display)}{newline}")
                replaced_disp = True

        lines[start:end] = new_block
        updated = True
        break

    if not updated:
        raise ValueError(f"Node '{node_name}' not found in {cfg_path}")

    new_text = "".join(lines)
    # Validate syntax before writing
    tomllib.loads(new_text)
    mode = cfg_path.stat().st_mode & 0o777
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.tmp")
    tmp_path.write_text(new_text, encoding="utf-8")
    os.chmod(tmp_path, mode)
    os.replace(tmp_path, cfg_path)


def append_node_to_config(config_path: Path, node: NodeConfig) -> None:
    """Append a new `[[nodes]]` block to fleet.toml while preserving existing content and permissions."""
    cfg_path = config_path.expanduser()
    existing_cfg = load_fleet_config(cfg_path)
    if existing_cfg.get_node(node.name) is not None:
        raise ValueError(f"Node '{node.name}' already exists in {cfg_path}")

    block_lines = ["\n[[nodes]]\n", f"name = {json.dumps(node.name)}\n"]
    if node.display_name and node.display_name != node.name:
        block_lines.append(f"display_name = {json.dumps(node.display_name)}\n")
    if node.url:
        block_lines.append(f"url = {json.dumps(node.url)}\n")
    if node.api_key:
        block_lines.append(f"api_key = {json.dumps(node.api_key)}\n")
    if node.device_id:
        block_lines.append(f"device_id = {json.dumps(node.device_id)}\n")
    block_lines.append(f"platform = {json.dumps(node.platform)}\n")
    block_lines.append(f"role = {json.dumps(node.role)}\n")
    if node.archival:
        block_lines.append("archival = true\n")
    if node.auto_accept_from:
        block_lines.append(f"auto_accept_from = {json.dumps(node.auto_accept_from)}\n")
    block_lines.append(f"default_path = {json.dumps(node.default_path)}\n")
    if node.heavy_path:
        block_lines.append(f"heavy_path = {json.dumps(node.heavy_path)}\n")

    orig_text = cfg_path.read_text(encoding="utf-8")
    if orig_text and not orig_text.endswith("\n"):
        orig_text += "\n"
    new_text = orig_text + "".join(block_lines)
    tomllib.loads(new_text)
    mode = cfg_path.stat().st_mode & 0o777
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.tmp")
    tmp_path.write_text(new_text, encoding="utf-8")
    os.chmod(tmp_path, mode)
    os.replace(tmp_path, cfg_path)
