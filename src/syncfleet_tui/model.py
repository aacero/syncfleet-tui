from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import segno

from .client import SyncthingClient
from .config import FleetConfig, NodeConfig, append_node_to_config

VALID_MODES = ("off", "sendreceive", "sendonly", "receiveonly")
MODE_BADGE = {
    "off": "[  ]",
    "sendreceive": "[RW]",
    "sendonly": "[SO]",
    "receiveonly": "[RO]",
}


def format_bytes(num: int) -> str:
    if num <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(num)
    for unit in units:
        if val < 1024 or unit == units[-1]:
            if unit in ("B", "KB"):
                return f"{int(val)} {unit}"
            return f"{val:.1f} {unit}"
        val /= 1024
    return f"{num} B"


@dataclass(slots=True)
class PendingDeviceOffer:
    host_name: str
    device_id: str
    name: str = ""
    address: str = ""
    time: str = ""


@dataclass(slots=True)
class PendingFolderOffer:
    host_name: str
    folder_id: str
    label: str
    offering_device_id: str
    offering_device_name: str = ""
    time: str = ""
    receive_encrypted: bool = False


@dataclass(slots=True)
class NodeState:
    node: NodeConfig
    online: bool = False
    device_id: str = ""
    error: str = ""
    folders: dict[str, dict[str, Any]] = field(default_factory=dict)
    folder_status: dict[str, dict[str, Any]] = field(default_factory=dict)
    known_devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_folders: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class FolderMeta:
    folder_id: str
    label: str
    global_bytes: int = 0
    global_files: int = 0
    heavy: bool = False
    path_name: str = ""


@dataclass(slots=True)
class CellState:
    folder_id: str
    node_name: str
    mode: str = "off"
    path: str = ""
    global_bytes: int = 0
    local_bytes: int = 0
    need_bytes: int = 0
    state: str = "off"
    asymmetric: bool = False
    via_hub: str = ""
    error_msg: str = ""
    paused: bool = False

    def render(self, staged_mode: str | None = None) -> str:
        effective = staged_mode if staged_mode is not None else self.mode
        badge = MODE_BADGE.get(effective, "[??]")
        dirty = "*" if (staged_mode is not None and staged_mode != self.mode) else ""

        if effective == "off":
            if dirty:
                return f"{badge}{dirty} drop"
            return badge

        if self.via_hub:
            status_tag = "hub" if not dirty else "add"
            return f"{badge}{dirty} {status_tag}"

        if self.state == "offline":
            return f"{badge}{dirty} offln"
        if self.paused and not dirty:
            return f"{badge} paus"
        if self.asymmetric:
            return f"{badge}{dirty} ASYM!"
        if self.error_msg:
            return f"{badge}{dirty} ERR"
        if self.need_bytes > 0 and self.global_bytes > 0:
            pct = max(0, min(99, int(100 * (1 - self.need_bytes / self.global_bytes))))
            return f"{badge}{dirty} {pct}%"
        if self.state in ("syncing", "scanning", "sync-preparing"):
            return f"{badge}{dirty} sync"
        if self.mode == "off" and dirty:
            return f"{badge}{dirty} add"
        return f"{badge}{dirty} ok"


@dataclass(slots=True)
class ValidationWarning:
    severity: str  # "BLOCKED" | "CRITICAL" | "WARNING" | "INFO"
    folder_id: str
    message: str
    requires_confirm_word: bool = False


@dataclass(slots=True)
class ChangePlan:
    staged: dict[tuple[str, str], str]
    warnings: list[ValidationWarning]
    new_folders: dict[str, FolderMeta] = field(default_factory=dict)

    @property
    def has_blocked(self) -> bool:
        return any(w.severity == "BLOCKED" for w in self.warnings)

    @property
    def has_critical(self) -> bool:
        return any(w.severity == "CRITICAL" for w in self.warnings)

    @property
    def requires_confirm_word(self) -> bool:
        return any(w.requires_confirm_word for w in self.warnings)


@dataclass
class FleetMatrix:
    config: FleetConfig
    node_states: dict[str, NodeState] = field(default_factory=dict)
    folders: dict[str, FolderMeta] = field(default_factory=dict)
    cells: dict[tuple[str, str], CellState] = field(default_factory=dict)
    pending_devices: list[PendingDeviceOffer] = field(default_factory=list)
    pending_folders: list[PendingFolderOffer] = field(default_factory=list)

    @property
    def node_names(self) -> list[str]:
        return [n.name for n in self.config.nodes]

    def device_id_to_node_name(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for name, st in self.node_states.items():
            if st.device_id:
                mapping[st.device_id] = name
        return mapping

    def get_cell(self, folder_id: str, node_name: str) -> CellState:
        return self.cells.get((folder_id, node_name), CellState(folder_id=folder_id, node_name=node_name))

    def node_total_bytes(
        self,
        node_name: str,
        staged: dict[tuple[str, str], str] | None = None,
        new_folders: dict[str, FolderMeta] | None = None,
    ) -> tuple[int, int, bool, bool]:
        """Returns (total_bytes, folder_count, is_projected, is_known) for a node."""
        ncfg = self.config.get_node(node_name)
        st = self.node_states.get(node_name)
        if ncfg and ncfg.is_direct_api and (not st or not st.online):
            return (0, 0, False, False)

        all_fids = sorted(set(self.folders.keys()) | set((new_folders or {}).keys()))
        total = 0
        count = 0
        projected = False
        for fid in all_fids:
            cell = self.get_cell(fid, node_name)
            meta = self.folders.get(fid) or (new_folders or {}).get(fid)
            global_b = meta.global_bytes if meta else cell.global_bytes
            staged_mode = (staged or {}).get((fid, node_name))
            effective_mode = staged_mode if staged_mode is not None else cell.mode
            if staged_mode is not None and staged_mode != cell.mode:
                projected = True
            if effective_mode == "off":
                continue
            count += 1
            if cell.mode != "off" and not cell.via_hub:
                total += cell.local_bytes
            else:
                total += global_b
        return (total, count, projected, True)

    def detect_asymmetries(self) -> list[tuple[str, str, str]]:
        """Returns list of (folder_id, source_node, missing_peer_node)."""
        did_to_name = self.device_id_to_node_name()
        issues: list[tuple[str, str, str]] = []
        for fid in self.folders:
            for node_name in self.node_names:
                st = self.node_states.get(node_name)
                if not st or not st.online or fid not in st.folders:
                    continue
                fcfg = st.folders[fid]
                for dev in fcfg.get("devices", []):
                    peer_did = dev.get("deviceID", "")
                    if not peer_did or peer_did == st.device_id:
                        continue
                    peer_name = did_to_name.get(peer_did)
                    if not peer_name:
                        continue
                    peer_node = self.config.get_node(peer_name)
                    if peer_node and peer_node.auto_accept_from == node_name:
                        continue
                    peer_state = self.node_states.get(peer_name)
                    if not peer_state or not peer_state.online:
                        continue
                    peer_folder = peer_state.folders.get(fid)
                    if not peer_folder:
                        issues.append((fid, node_name, peer_name))
                        continue
                    peer_dids = {d.get("deviceID", "") for d in peer_folder.get("devices", [])}
                    if st.device_id not in peer_dids:
                        issues.append((fid, node_name, peer_name))
        return issues

    def detect_missing_archival(self) -> list[tuple[str, str]]:
        """Returns (folder_id, archival_node_name) for any folder absent on an online archival node."""
        missing: list[tuple[str, str]] = []
        for fid in sorted(self.folders.keys()):
            for ncfg in self.config.nodes:
                if not ncfg.is_archival:
                    continue
                st = self.node_states.get(ncfg.name)
                if ncfg.is_direct_api and (not st or not st.online):
                    continue
                if self.get_cell(fid, ncfg.name).mode == "off":
                    missing.append((fid, ncfg.name))
        return missing

    def validate_changes(
        self,
        staged: dict[tuple[str, str], str],
        new_folders: dict[str, FolderMeta] | None = None,
        *,
        allow_archival_edits: bool = False,
    ) -> ChangePlan:
        warnings: list[ValidationWarning] = []
        new_folders = new_folders or {}

        touched_folders = sorted({fid for (fid, _node) in staged})
        for fid in touched_folders:
            final_modes: dict[str, str] = {}
            for node_name in self.node_names:
                mode = staged.get((fid, node_name), self.get_cell(fid, node_name).mode)
                if mode != "off":
                    final_modes[node_name] = mode

            # 0. Archival node protection
            for node_name in self.node_names:
                ncfg = self.config.get_node(node_name)
                if not (ncfg and ncfg.is_archival):
                    continue
                staged_mode = staged.get((fid, node_name))
                if staged_mode == "off":
                    if not allow_archival_edits:
                        warnings.append(
                            ValidationWarning(
                                severity="BLOCKED",
                                folder_id=fid,
                                message=(
                                    f"'{node_name}' is designated ARCHIVAL — removing '{fid}' is blocked. "
                                    "Restart with --unlock-archival to override."
                                ),
                            )
                        )
                    else:
                        warnings.append(
                            ValidationWarning(
                                severity="CRITICAL",
                                folder_id=fid,
                                message=(
                                    f"ARCHIVAL OVERRIDE: removing '{fid}' from archival node '{node_name}'."
                                ),
                                requires_confirm_word=True,
                            )
                        )

            # 1. Zero-copy protection
            if len(final_modes) == 0:
                warnings.append(
                    ValidationWarning(
                        severity="CRITICAL",
                        folder_id=fid,
                        message=(
                            f"Folder '{fid}' will have ZERO synced machines remaining! "
                            "Sync will stop across the entire fleet (files stay on disk)."
                        ),
                        requires_confirm_word=True,
                    )
                )
            elif len(final_modes) == 1:
                only_node = next(iter(final_modes))
                warnings.append(
                    ValidationWarning(
                        severity="WARNING",
                        folder_id=fid,
                        message=f"Folder '{fid}' will remain on only 1 machine ({only_node}) — zero redundancy.",
                    )
                )

            # 2. Writer deadlock checks
            if len(final_modes) >= 2:
                modes_set = set(final_modes.values())
                if modes_set == {"receiveonly"}:
                    warnings.append(
                        ValidationWarning(
                            severity="WARNING",
                            folder_id=fid,
                            message=f"Folder '{fid}' has ONLY Receive-Only machines — changes cannot originate anywhere.",
                        )
                    )
                elif "sendreceive" not in modes_set and "sendonly" in modes_set and len(final_modes) > 1:
                    if list(final_modes.values()).count("sendonly") == len(final_modes):
                        warnings.append(
                            ValidationWarning(
                                severity="WARNING",
                                folder_id=fid,
                                message=f"Folder '{fid}' has ONLY Send-Only machines — peers won't pull from each other.",
                            )
                        )

            # 3. Unsynced edits / offline / auto-accept checks per cell
            for node_name in self.node_names:
                new_mode = staged.get((fid, node_name))
                if new_mode is None:
                    continue
                cur = self.get_cell(fid, node_name)
                ncfg = self.config.get_node(node_name)
                nst = self.node_states.get(node_name)

                if cur.mode != "off" and new_mode == "off":
                    # Check if remaining peers still need bytes that this node might hold
                    remaining_need = any(
                        self.get_cell(fid, other).need_bytes > 0
                        for other in final_modes
                        if other != node_name
                    )
                    if cur.need_bytes == 0 and cur.local_bytes > 0 and remaining_need:
                        warnings.append(
                            ValidationWarning(
                                severity="CRITICAL",
                                folder_id=fid,
                                message=(
                                    f"Removing '{node_name}' from '{fid}' while remaining peers still have "
                                    "pending sync bytes — newer edits on this node could be stranded."
                                ),
                            )
                        )

                    if ncfg and ncfg.auto_accept_from:
                        warnings.append(
                            ValidationWarning(
                                severity="INFO",
                                folder_id=fid,
                                message=(
                                    f"'{node_name}' is auto-accept via '{ncfg.auto_accept_from}': "
                                    "hub sharing will stop, though local folder copy remains on mobile until cleared."
                                ),
                            )
                        )

                if ncfg and ncfg.is_direct_api and nst and not nst.online:
                    warnings.append(
                        ValidationWarning(
                            severity="WARNING",
                            folder_id=fid,
                            message=(
                                f"Node '{node_name}' is offline — its local Syncthing config won't update "
                                "until it comes back online."
                            ),
                        )
                    )

        return ChangePlan(staged=dict(staged), warnings=warnings, new_folders=dict(new_folders))


async def poll_fleet(config: FleetConfig) -> FleetMatrix:
    """Query all configured nodes concurrently and assemble the matrix."""
    matrix = FleetMatrix(config=config)

    async def _poll_node(ncfg: NodeConfig) -> NodeState:
        st = NodeState(node=ncfg, device_id=ncfg.device_id)
        if not ncfg.is_direct_api:
            st.online = False
            return st

        key = ncfg.resolve_api_key()
        if not key:
            st.online = False
            st.error = "Missing API key"
            return st

        client = SyncthingClient(ncfg.url, key, verify_tls=ncfg.verify_tls)
        try:
            sys_status, cfg, pend_devs, pend_flds = await asyncio.gather(
                client.get_system_status(),
                client.get_config(),
                client.get_pending_devices(),
                client.get_pending_folders(),
                return_exceptions=True,
            )
            if isinstance(sys_status, BaseException):
                raise sys_status
            if isinstance(cfg, BaseException):
                raise cfg
            st.online = True
            st.device_id = str(sys_status.get("myID", "") or ncfg.device_id)
            st.known_devices = {d["deviceID"]: d for d in cfg.get("devices", []) if d.get("deviceID")}
            st.folders = {f["id"]: f for f in cfg.get("folders", []) if f.get("id")}
            if isinstance(pend_devs, dict):
                st.pending_devices = pend_devs
            if isinstance(pend_flds, dict):
                st.pending_folders = pend_flds

            if st.folders:
                statuses = await asyncio.gather(
                    *(client.get_folder_status(fid) for fid in st.folders),
                    return_exceptions=True,
                )
                for fid, fstat in zip(st.folders.keys(), statuses, strict=True):
                    if isinstance(fstat, dict):
                        st.folder_status[fid] = fstat
                    else:
                        st.folder_status[fid] = {"state": "error", "error": str(fstat)}
        except Exception as exc:
            st.online = False
            st.error = str(exc)
        return st

    states = await asyncio.gather(*(_poll_node(n) for n in config.nodes))
    for st in states:
        matrix.node_states[st.node.name] = st

    # Discover all folders
    for st in states:
        for fid, fcfg in st.folders.items():
            fstat = st.folder_status.get(fid, {})
            gbytes = int(fstat.get("globalBytes", 0) or 0)
            gfiles = int(fstat.get("globalFiles", 0) or 0)
            if fid not in matrix.folders:
                matrix.folders[fid] = FolderMeta(
                    folder_id=fid,
                    label=str(fcfg.get("label") or fid),
                    global_bytes=gbytes,
                    global_files=gfiles,
                    heavy=bool(st.node.heavy_path and str(fcfg.get("path", "")).startswith(st.node.heavy_path)),
                )
            else:
                meta = matrix.folders[fid]
                meta.global_bytes = max(meta.global_bytes, gbytes)
                meta.global_files = max(meta.global_files, gfiles)

    # Populate cells for direct-API nodes
    for fid, meta in matrix.folders.items():
        for ncfg in config.nodes:
            st = matrix.node_states[ncfg.name]
            if ncfg.auto_accept_from:
                hub_st = matrix.node_states.get(ncfg.auto_accept_from)
                hub_folder = hub_st.folders.get(fid) if hub_st else None
                shared = False
                if hub_folder and st.device_id:
                    shared = any(d.get("deviceID") == st.device_id for d in hub_folder.get("devices", []))
                matrix.cells[(fid, ncfg.name)] = CellState(
                    folder_id=fid,
                    node_name=ncfg.name,
                    mode="sendreceive" if shared else "off",
                    global_bytes=meta.global_bytes if shared else 0,
                    via_hub=ncfg.auto_accept_from,
                    state="auto-accept" if shared else "off",
                )
                continue

            if not st.online:
                matrix.cells[(fid, ncfg.name)] = CellState(
                    folder_id=fid,
                    node_name=ncfg.name,
                    mode="off",
                    state="offline",
                    error_msg=st.error,
                )
                continue

            if fid not in st.folders:
                matrix.cells[(fid, ncfg.name)] = CellState(
                    folder_id=fid,
                    node_name=ncfg.name,
                    mode="off",
                    state="off",
                )
                continue

            fcfg = st.folders[fid]
            fstat = st.folder_status.get(fid, {})
            matrix.cells[(fid, ncfg.name)] = CellState(
                folder_id=fid,
                node_name=ncfg.name,
                mode=str(fcfg.get("type", "sendreceive")),
                path=str(fcfg.get("path", "")),
                global_bytes=int(fstat.get("globalBytes", meta.global_bytes) or 0),
                local_bytes=int(fstat.get("localBytes", 0) or 0),
                need_bytes=int(fstat.get("needBytes", 0) or 0),
                state=str(fstat.get("state", "idle")),
                error_msg=str(fstat.get("error", "") or ""),
                paused=bool(fcfg.get("paused", False)),
            )

    # Mark asymmetric cells
    for fid, src, missing_peer in matrix.detect_asymmetries():
        if (fid, src) in matrix.cells:
            matrix.cells[(fid, src)].asymmetric = True
        if (fid, missing_peer) in matrix.cells:
            matrix.cells[(fid, missing_peer)].asymmetric = True

    # Aggregate pending device & folder offers across online direct-API nodes
    did_to_name = matrix.device_id_to_node_name()
    for st in states:
        if not st.online:
            continue
        for did, info in sorted(st.pending_devices.items()):
            if not isinstance(info, dict):
                continue
            matrix.pending_devices.append(
                PendingDeviceOffer(
                    host_name=st.node.name,
                    device_id=did,
                    name=str(info.get("name", "") or ""),
                    address=str(info.get("address", "") or ""),
                    time=str(info.get("time", "") or ""),
                )
            )
        for fid, fentry in sorted(st.pending_folders.items()):
            if not isinstance(fentry, dict):
                continue
            offered_by = fentry.get("offeredBy")
            if not isinstance(offered_by, dict):
                continue
            for did, finfo in sorted(offered_by.items()):
                if not isinstance(finfo, dict):
                    continue
                known = st.known_devices.get(did, {})
                dev_name = did_to_name.get(did) or str(known.get("name", "") or did[:7])
                matrix.pending_folders.append(
                    PendingFolderOffer(
                        host_name=st.node.name,
                        folder_id=fid,
                        label=str(finfo.get("label", "") or fid),
                        offering_device_id=did,
                        offering_device_name=dev_name,
                        time=str(finfo.get("time", "") or ""),
                        receive_encrypted=bool(finfo.get("receiveEncrypted", False)),
                    )
                )

    return matrix


async def apply_plan(matrix: FleetMatrix, plan: ChangePlan) -> list[str]:
    """Execute staged folder changes over Syncthing REST API. Returns log lines."""
    logs: list[str] = []
    touched_folders = sorted({fid for (fid, _node) in plan.staged})

    for fid in touched_folders:
        meta = matrix.folders.get(fid) or plan.new_folders.get(fid) or FolderMeta(folder_id=fid, label=fid)
        target_modes: dict[str, str] = {}
        for node_name in matrix.node_names:
            mode = plan.staged.get((fid, node_name), matrix.get_cell(fid, node_name).mode)
            if mode != "off":
                target_modes[node_name] = mode

        # Collect Device IDs of participating direct machines + auto-accept mobiles
        direct_dids: dict[str, str] = {}
        hub_scoped_dids: dict[str, dict[str, str]] = {}  # hub_name -> {mobile_name: did}
        for node_name in target_modes:
            st = matrix.node_states.get(node_name)
            ncfg_peer = matrix.config.get_node(node_name)
            if not st or not st.device_id:
                continue
            if ncfg_peer and ncfg_peer.auto_accept_from:
                hub_scoped_dids.setdefault(ncfg_peer.auto_accept_from, {})[node_name] = st.device_id
            else:
                direct_dids[node_name] = st.device_id

        # Apply to every reachable direct-API node
        for ncfg in matrix.config.nodes:
            if not ncfg.is_direct_api:
                continue
            st = matrix.node_states.get(ncfg.name)
            if not st or not st.online:
                if (fid, ncfg.name) in plan.staged:
                    logs.append(f"SKIP {ncfg.name} ({fid}): node offline")
                continue

            key = ncfg.resolve_api_key()
            client = SyncthingClient(ncfg.url, key, verify_tls=ncfg.verify_tls)
            desired_mode = target_modes.get(ncfg.name, "off")
            exists_here = fid in st.folders

            if desired_mode == "off":
                if exists_here:
                    await client.delete_folder(fid)
                    logs.append(f"DELETE {fid} on {ncfg.name}")
                continue

            node_peer_dids = dict(direct_dids)
            node_peer_dids.update(hub_scoped_dids.get(ncfg.name, {}))

            # Ensure all participating peer devices are registered on this node
            for peer_name, peer_did in node_peer_dids.items():
                if peer_did == st.device_id:
                    continue
                if peer_did not in st.known_devices:
                    dev_tmpl = await client.get_default_device()
                    dev_tmpl["deviceID"] = peer_did
                    dev_tmpl["name"] = peer_name
                    await client.put_device(dev_tmpl)
                    st.known_devices[peer_did] = dev_tmpl
                    logs.append(f"ADD DEVICE {peer_name} on {ncfg.name}")

            # Build folder devices list (always include self + peers)
            devices_list = []
            seen_dids = set()
            for d_id in [st.device_id, *node_peer_dids.values()]:
                if d_id and d_id not in seen_dids:
                    seen_dids.add(d_id)
                    devices_list.append({"deviceID": d_id, "introducedBy": "", "encryptionPassword": ""})

            if exists_here:
                patch_body: dict[str, Any] = {
                    "type": desired_mode,
                    "devices": devices_list,
                }
                if ncfg.platform == "android":
                    patch_body["ignorePerms"] = True
                await client.patch_folder(fid, patch_body)
                logs.append(f"PATCH {fid} on {ncfg.name} -> {desired_mode} ({len(devices_list)} peers)")
            else:
                tmpl = await client.get_default_folder()
                tmpl["id"] = fid
                tmpl["label"] = meta.label or fid
                # Prefer an existing peer's leaf directory name if available (avoids label-vs-dir mismatches)
                leaf_name = meta.path_name or meta.label or fid
                for peer_name in matrix.node_names:
                    peer_cell = matrix.get_cell(fid, peer_name)
                    if peer_cell.path:
                        leaf_name = peer_cell.path.rstrip("/").rsplit("/", 1)[-1]
                        break
                tmpl["path"] = ncfg.folder_path_for(fid, leaf_name, heavy=meta.heavy)
                tmpl["type"] = desired_mode
                tmpl["devices"] = devices_list
                if ncfg.platform == "android":
                    tmpl["ignorePerms"] = True
                versioning_note = ""
                if ncfg.is_archival:
                    ver = dict(tmpl.get("versioning") or {})
                    ver["type"] = "staggered"
                    ver["params"] = {"cleanInterval": "3600", "maxAge": "31536000"}
                    ver.setdefault("cleanupIntervalS", 3600)
                    ver.setdefault("fsPath", "")
                    ver.setdefault("fsType", "basic")
                    tmpl["versioning"] = ver
                    versioning_note = " [staggered versioning]"
                await client.put_folder(tmpl)
                logs.append(f"CREATE {fid} on {ncfg.name} at {tmpl['path']} ({desired_mode}){versioning_note}")

    return logs


def render_qr_halfblock(text: str) -> str:
    """Render text as a compact half-block Unicode QR code with 1-row quiet zone."""
    qr = segno.make(text, error="l")
    # border=2 modules -> 1 half-block row top/bottom and 2 columns left/right
    rows = [list(r) for r in qr.matrix_iter(border=2)]
    out: list[str] = []
    glyphs = {
        (True, True): "█",
        (True, False): "▀",
        (False, True): "▄",
        (False, False): " ",
    }
    for y in range(0, len(rows), 2):
        line_chars: list[str] = []
        top_row = rows[y]
        bot_row = rows[y + 1] if y + 1 < len(rows) else [0] * len(top_row)
        for t_bit, b_bit in zip(top_row, bot_row, strict=True):
            line_chars.append(glyphs[(bool(t_bit), bool(b_bit))])
        out.append("".join(line_chars))
    return "\n".join(out)


def _client_for_node(matrix: FleetMatrix, node_name: str) -> SyncthingClient:
    ncfg = matrix.config.get_node(node_name)
    if not ncfg or not ncfg.is_direct_api:
        raise ValueError(f"Node '{node_name}' is not a direct-API node")
    st = matrix.node_states.get(node_name)
    if not st or not st.online:
        raise ValueError(f"Node '{node_name}' is offline")
    key = ncfg.resolve_api_key()
    if not key:
        raise ValueError(f"Missing API key for '{node_name}'")
    return SyncthingClient(ncfg.url, key, verify_tls=ncfg.verify_tls)


async def accept_pending_device(
    matrix: FleetMatrix,
    offer: PendingDeviceOffer,
    new_node: NodeConfig,
) -> str:
    """Register a pending device on its offering hub and persist it to fleet.toml."""
    client = _client_for_node(matrix, offer.host_name)
    dev_tmpl = await client.get_default_device()
    dev_tmpl["deviceID"] = offer.device_id
    dev_tmpl["name"] = new_node.name
    await client.put_device(dev_tmpl)

    if matrix.config.config_path.is_file():
        append_node_to_config(matrix.config.config_path, new_node)
    if matrix.config.get_node(new_node.name) is None:
        matrix.config.nodes.append(new_node)
    return f"Added device '{new_node.name}' on {offer.host_name} and saved to fleet.toml"


async def dismiss_pending_device(matrix: FleetMatrix, offer: PendingDeviceOffer) -> None:
    client = _client_for_node(matrix, offer.host_name)
    await client.dismiss_pending_device(offer.device_id)


async def ignore_pending_device(matrix: FleetMatrix, offer: PendingDeviceOffer) -> None:
    client = _client_for_node(matrix, offer.host_name)
    cfg = await client.get_config()
    ignored = list(cfg.get("remoteIgnoredDevices") or [])
    if not any(d.get("deviceID") == offer.device_id for d in ignored):
        ignored.append(
            {
                "deviceID": offer.device_id,
                "name": offer.name,
                "address": offer.address,
                "time": offer.time or datetime.now(UTC).isoformat(),
            }
        )
        cfg["remoteIgnoredDevices"] = ignored
        await client.put_config(cfg)


async def accept_pending_folder_share(matrix: FleetMatrix, offer: PendingFolderOffer) -> str:
    """If folder already exists on offer.host_name, add offering_device_id; else return 'NEW'."""
    st = matrix.node_states.get(offer.host_name)
    if not st or offer.folder_id not in st.folders:
        return "NEW"
    client = _client_for_node(matrix, offer.host_name)
    fcfg = st.folders[offer.folder_id]
    devices = list(fcfg.get("devices") or [])
    if not any(d.get("deviceID") == offer.offering_device_id for d in devices):
        devices.append({"deviceID": offer.offering_device_id, "introducedBy": "", "encryptionPassword": ""})
        await client.patch_folder(offer.folder_id, {"devices": devices})
    return f"Shared '{offer.folder_id}' with {offer.offering_device_name} on {offer.host_name}"


async def dismiss_pending_folder(matrix: FleetMatrix, offer: PendingFolderOffer) -> None:
    client = _client_for_node(matrix, offer.host_name)
    await client.dismiss_pending_folder(offer.folder_id, offer.offering_device_id)


async def ignore_pending_folder(matrix: FleetMatrix, offer: PendingFolderOffer) -> None:
    client = _client_for_node(matrix, offer.host_name)
    cfg = await client.get_config()
    for dev in cfg.get("devices") or []:
        if dev.get("deviceID") == offer.offering_device_id:
            ignored = list(dev.get("ignoredFolders") or [])
            if not any(f.get("id") == offer.folder_id for f in ignored):
                ignored.append(
                    {
                        "id": offer.folder_id,
                        "label": offer.label,
                        "time": offer.time or datetime.now(UTC).isoformat(),
                    }
                )
                dev["ignoredFolders"] = ignored
            break
    await client.put_config(cfg)


async def rescan_cells(matrix: FleetMatrix, folder_id: str, node_name: str | None = None) -> list[str]:
    """Trigger /rest/db/scan on one node or all online nodes hosting folder_id."""
    targets: list[str] = []
    if node_name is not None:
        targets = [node_name]
    else:
        for n in matrix.node_names:
            st = matrix.node_states.get(n)
            if st and st.online and folder_id in st.folders:
                targets.append(n)
    rescanned: list[str] = []
    for n in targets:
        client = _client_for_node(matrix, n)
        await client.rescan_folder(folder_id)
        rescanned.append(n)
    return rescanned


async def toggle_pause_folder(matrix: FleetMatrix, folder_id: str, node_name: str) -> bool:
    """Toggle `paused` on folder_id on node_name. Returns the new paused boolean."""
    st = matrix.node_states.get(node_name)
    if not st or folder_id not in st.folders:
        raise ValueError(f"Folder '{folder_id}' is not configured on '{node_name}'")
    client = _client_for_node(matrix, node_name)
    cur_paused = bool(st.folders[folder_id].get("paused", False))
    new_paused = not cur_paused
    await client.patch_folder(folder_id, {"paused": new_paused})
    st.folders[folder_id]["paused"] = new_paused
    return new_paused


async def fetch_folder_ignores(matrix: FleetMatrix, folder_id: str, node_name: str) -> list[str]:
    client = _client_for_node(matrix, node_name)
    return await client.get_ignores(folder_id)


async def save_folder_ignores(
    matrix: FleetMatrix, folder_id: str, node_name: str, lines: list[str]
) -> None:
    client = _client_for_node(matrix, node_name)
    await client.set_ignores(folder_id, lines)
