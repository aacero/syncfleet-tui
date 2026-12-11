from __future__ import annotations

import asyncio
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    OptionList,
    Static,
    TextArea,
)
from textual.widgets.option_list import Option

from .config import FleetConfig, NodeConfig, save_node_display_name
from .model import (
    VALID_MODES,
    ChangePlan,
    FleetMatrix,
    FolderMeta,
    PendingDeviceOffer,
    PendingFolderOffer,
    accept_pending_device,
    accept_pending_folder_share,
    apply_plan,
    dismiss_pending_device,
    dismiss_pending_folder,
    fetch_folder_ignores,
    format_bytes,
    ignore_pending_device,
    ignore_pending_folder,
    poll_fleet,
    render_qr_halfblock,
    rescan_cells,
    save_folder_ignores,
    toggle_pause_folder,
)


class EditNodeNameModal(ModalScreen[str | None]):
    """Edit a device column's display_name (persisted to fleet.toml)."""

    CSS = """
    EditNodeNameModal {
        align: center middle;
    }
    #rename-box {
        width: 64;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #display-name-input { margin: 1 0; }
    #btn-row { height: auto; margin-top: 1; }
    Button { margin-right: 2; }
    """

    def __init__(self, node: NodeConfig) -> None:
        super().__init__()
        self.node = node

    def compose(self) -> ComposeResult:
        with Vertical(id="rename-box"):
            yield Label(f"Rename Column Header: {self.node.name}")
            yield Static(
                f"Leave blank (or match '{self.node.name}') to reset to default.",
                classes="info",
            )
            yield Input(
                value=self.node.display_name or self.node.name,
                placeholder=self.node.name,
                id="display-name-input",
            )
            with Horizontal(id="btn-row"):
                yield Button("Save", variant="primary", id="save-btn")
                yield Button("Cancel", id="cancel-btn")

    def on_mount(self) -> None:
        inp = self.query_one("#display-name-input", Input)
        inp.focus()

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-btn":
            self._save()
        else:
            self.dismiss(None)

    def _save(self) -> None:
        val = self.query_one("#display-name-input", Input).value.strip()
        if val == self.node.name:
            val = ""
        self.dismiss(val)

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class ConfirmApplyModal(ModalScreen[bool]):
    """Review staged changes and edge-case warnings before mutating Syncthing."""

    CSS = """
    ConfirmApplyModal {
        align: center middle;
    }
    #modal-box {
        width: 82;
        max-height: 85%;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #warnings-box {
        max-height: 14;
        margin: 1 0;
        border: solid $warning;
        padding: 0 1;
    }
    .crit { color: $error; text-style: bold; }
    .warn { color: $warning; }
    .info { color: $accent; }
    #confirm-input { margin: 1 0; }
    #btn-row { height: auto; margin-top: 1; }
    Button { margin-right: 2; }
    """

    def __init__(self, matrix: FleetMatrix, plan: ChangePlan) -> None:
        super().__init__()
        self.matrix = matrix
        self.plan = plan

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label("Review Syncthing Fleet Changes", id="title")
            diff_lines: list[str] = []
            for (fid, node_name), new_mode in sorted(self.plan.staged.items()):
                old_mode = self.matrix.get_cell(fid, node_name).mode
                diff_lines.append(f"  {fid} @ {node_name}: {old_mode} -> {new_mode}")
            yield Static("\n".join(diff_lines) or "No changes staged.")

            if self.plan.warnings:
                with VerticalScroll(id="warnings-box"):
                    for w in self.plan.warnings:
                        cls = (
                            "crit"
                            if w.severity in ("BLOCKED", "CRITICAL")
                            else ("warn" if w.severity == "WARNING" else "info")
                        )
                        yield Static(f"[{w.severity}] {w.message}", classes=cls)

            if self.plan.has_blocked:
                yield Label("BLOCKED: Archival node removals are disabled unless --unlock-archival is set.")
            elif self.plan.requires_confirm_word:
                yield Label("CRITICAL: Confirmation required! Type DELETE to confirm:")
                yield Input(placeholder="Type DELETE", id="confirm-input")

            with Horizontal(id="btn-row"):
                yield Button("Apply Changes", variant="primary", id="apply-btn")
                yield Button("Cancel", variant="default", id="cancel-btn")

    def on_mount(self) -> None:
        if self.plan.has_blocked or self.plan.requires_confirm_word:
            self.query_one("#apply-btn", Button).disabled = True

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "confirm-input":
            self.query_one("#apply-btn", Button).disabled = (
                self.plan.has_blocked or event.value.strip() != "DELETE"
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "apply-btn":
            self.dismiss(True)
        else:
            self.dismiss(False)

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(False)


class NewFolderModal(ModalScreen[tuple[FolderMeta, list[str]] | None]):
    """Create a new Syncthing folder row and select initial machines."""

    CSS = """
    NewFolderModal {
        align: center middle;
    }
    #new-box {
        width: 78;
        max-width: 92%;
        max-height: 85%;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    Input { margin-bottom: 1; }
    #node-checks { max-height: 18; margin: 1 0; }
    #btn-row { height: auto; margin-top: 1; }
    Button { margin-right: 2; }
    """

    def __init__(
        self,
        node_names: list[str],
        archival_nodes: set[str] | None = None,
        *,
        unlock_archival: bool = False,
        initial_fid: str = "",
        initial_label: str = "",
    ) -> None:
        super().__init__()
        self.node_names = node_names
        self.archival_nodes = archival_nodes or set()
        self.unlock_archival = unlock_archival
        self.initial_fid = initial_fid
        self.initial_label = initial_label

    def compose(self) -> ComposeResult:
        with Vertical(id="new-box"):
            yield Label("Create New Synced Folder")
            yield Input(value=self.initial_fid, placeholder="Folder ID (e.g. fleet-docs)", id="fid-input")
            yield Input(value=self.initial_label, placeholder="Label (e.g. Docs)", id="label-input")
            yield Checkbox("Heavy storage tier (use heavy_path e.g. /srv when available)", id="heavy-check")
            yield Label("Initial machines (archival hubs auto-included w/ staggered versioning):")
            with VerticalScroll(id="node-checks"):
                for name in self.node_names:
                    is_arch = name in self.archival_nodes
                    lbl = f"{name} (archival)" if is_arch else name
                    yield Checkbox(
                        lbl,
                        value=True if is_arch or not self.archival_nodes else False,
                        disabled=is_arch and not self.unlock_archival,
                        id=f"node-{name}",
                    )
            with Horizontal(id="btn-row"):
                yield Button("Stage Folder", variant="primary", id="create-btn")
                yield Button("Cancel", id="cancel-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "create-btn":
            self.dismiss(None)
            return
        fid = self.query_one("#fid-input", Input).value.strip()
        label = self.query_one("#label-input", Input).value.strip() or fid
        if not fid:
            return
        heavy = self.query_one("#heavy-check", Checkbox).value
        selected = [
            name
            for name in self.node_names
            if self.query_one(f"#node-{name}", Checkbox).value
        ]
        if not selected:
            return
        self.dismiss((FolderMeta(folder_id=fid, label=label, heavy=heavy), selected))

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class ShowIDModal(ModalScreen[None]):
    """Display a node's Syncthing Device ID and terminal QR code."""

    CSS = """
    ShowIDModal {
        align: center middle;
    }
    #showid-box {
        width: 74;
        height: 94%;
        max-height: 28;
        border: thick $primary;
        background: $surface;
        padding: 0 2;
    }
    #did-text {
        border: solid $accent;
        padding: 0 1;
        margin: 0;
        text-style: bold;
    }
    #qr-scroll {
        height: 1fr;
        margin: 0;
    }
    #qr-text {
        content-align: center middle;
        width: 100%;
    }
    #btn-row { height: auto; margin-top: 0; }
    Button { margin-right: 2; }
    """

    def __init__(self, node_label: str, device_id: str, gui_url: str = "") -> None:
        super().__init__()
        self.node_label = node_label
        self.device_id = device_id
        self.gui_url = gui_url

    def compose(self) -> ComposeResult:
        with Vertical(id="showid-box"):
            yield Label(f"Syncthing Device ID: {self.node_label}")
            if self.gui_url:
                yield Static(f"Web GUI: {self.gui_url}", classes="info")
            yield Static(self.device_id, id="did-text")
            with VerticalScroll(id="qr-scroll"):
                yield Static(Text(render_qr_halfblock(self.device_id)), id="qr-text")
            with Horizontal(id="btn-row"):
                yield Button("Copy ID", variant="primary", id="copy-btn")
                yield Button("Close", id="close-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "copy-btn":
            self.app.copy_to_clipboard(self.device_id)
            self.app.notify(f"Copied Device ID for {self.node_label}")
        else:
            self.dismiss(None)

    def on_key(self, event: Any) -> None:
        if event.key in ("escape", "q"):
            self.dismiss(None)


class AcceptDeviceModal(ModalScreen[NodeConfig | None]):
    """Configure a newly accepted pending device before saving to fleet.toml."""

    CSS = """
    AcceptDeviceModal {
        align: center middle;
    }
    #accept-dev-box {
        width: 74;
        height: auto;
        max-height: 96%;
        border: thick $primary;
        background: $surface;
        padding: 0 2;
    }
    #accept-scroll {
        height: auto;
        max-height: 16;
    }
    Input { margin-bottom: 0; }
    #btn-row { height: auto; margin-top: 1; }
    Button { margin-right: 2; }
    """

    def __init__(self, offer: PendingDeviceOffer) -> None:
        super().__init__()
        self.offer = offer

    def compose(self) -> ComposeResult:
        raw_name = (self.offer.name or self.offer.device_id[:7]).strip()
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in raw_name.lower()).strip("-")
        if not slug:
            slug = self.offer.device_id[:7].lower()
        with Vertical(id="accept-dev-box"):
            yield Label(f"Accept Pending Device on {self.offer.host_name}")
            yield Static(f"Device ID: {self.offer.device_id}", classes="info")
            with VerticalScroll(id="accept-scroll"):
                yield Input(value=slug, placeholder="Canonical fleet.toml name", id="dev-name")
                yield Input(value=raw_name if raw_name != slug else "", placeholder="Display name (optional)", id="dev-disp")
                yield Input(value="android", placeholder="Platform (android | linux | windows)", id="dev-plat")
                yield Input(value="mobile", placeholder="Role (mobile | workstation | laptop)", id="dev-role")
                yield Input(value=self.offer.host_name, placeholder="auto_accept_from hub (blank if direct)", id="dev-hub")
                yield Input(value="/storage/emulated/0/Sync", placeholder="default_path", id="dev-path")
            with Horizontal(id="btn-row"):
                yield Button("Accept & Save", variant="primary", id="save-btn")
                yield Button("Cancel", id="cancel-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "save-btn":
            self.dismiss(None)
            return
        name = self.query_one("#dev-name", Input).value.strip()
        if not name:
            return
        disp = self.query_one("#dev-disp", Input).value.strip()
        plat = self.query_one("#dev-plat", Input).value.strip() or "android"
        role = self.query_one("#dev-role", Input).value.strip() or "mobile"
        hub = self.query_one("#dev-hub", Input).value.strip()
        path = self.query_one("#dev-path", Input).value.strip() or "~/Sync"
        self.dismiss(
            NodeConfig(
                name=name,
                display_name="" if disp == name else disp,
                device_id=self.offer.device_id,
                platform=plat,
                role=role,
                auto_accept_from=hub,
                default_path=path,
            )
        )

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class PendingModal(ModalScreen[tuple[str, Any] | None]):
    """Review pending device and folder share offers across online fleet nodes."""

    CSS = """
    PendingModal {
        align: center middle;
    }
    #pending-box {
        width: 78;
        height: auto;
        max-height: 96%;
        border: thick $primary;
        background: $surface;
        padding: 0 2;
    }
    #pending-list {
        height: 6;
        margin: 0 0 1 0;
        border: solid $accent;
    }
    #pending-detail {
        min-height: 3;
        padding: 0 1;
        border: solid $panel;
        margin-bottom: 0;
    }
    #btn-row { height: auto; margin-top: 1; }
    Button { margin-right: 1; }
    """

    def __init__(self, matrix: FleetMatrix) -> None:
        super().__init__()
        self.matrix = matrix
        self.items: list[tuple[str, PendingDeviceOffer | PendingFolderOffer]] = [
            ("device", d) for d in matrix.pending_devices
        ] + [("folder", f) for f in matrix.pending_folders]

    def compose(self) -> ComposeResult:
        with Vertical(id="pending-box"):
            yield Label(f"Pending Syncthing Offers ({len(self.items)})")
            if not self.items:
                yield Static("No pending device or folder offers on any online node.")
                with Horizontal(id="btn-row"):
                    yield Button("Close", id="close-btn")
            else:
                options: list[Option] = []
                for idx, (kind, offer) in enumerate(self.items):
                    if kind == "device":
                        assert isinstance(offer, PendingDeviceOffer)
                        lbl = offer.name or offer.device_id[:7]
                        txt = f"[DEV] {offer.host_name} <- {lbl} ({offer.device_id[:11]}...) @ {offer.address or '?'}"
                    else:
                        assert isinstance(offer, PendingFolderOffer)
                        txt = f"[FLD] {offer.host_name} <- {offer.label} ({offer.folder_id}) from {offer.offering_device_name}"
                    options.append(Option(txt, id=str(idx)))
                yield OptionList(*options, id="pending-list")
                yield Static("", id="pending-detail")
                with Horizontal(id="btn-row"):
                    yield Button("Accept", variant="primary", id="accept-btn")
                    yield Button("Dismiss", id="dismiss-btn")
                    yield Button("Ignore", variant="warning", id="ignore-btn")
                    yield Button("Close", id="close-btn")

    def on_mount(self) -> None:
        if self.items:
            olist = self.query_one("#pending-list", OptionList)
            olist.highlighted = 0
            olist.focus()
            self._update_selected(0)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._update_selected(event.option_index)

    def _current_offer(self) -> tuple[str, PendingDeviceOffer | PendingFolderOffer] | None:
        if not self.items:
            return None
        idx = self.query_one("#pending-list", OptionList).highlighted
        if idx is None or idx < 0 or idx >= len(self.items):
            return None
        return self.items[idx]

    def _update_selected(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.items):
            return
        kind, offer = self.items[idx]
        det = self.query_one("#pending-detail", Static)
        acc_btn = self.query_one("#accept-btn", Button)
        if kind == "device":
            assert isinstance(offer, PendingDeviceOffer)
            det.update(
                f"Host: {offer.host_name} | Offered Name: {offer.name or '(unnamed)'}\n"
                f"Device ID: {offer.device_id}\n"
                f"Address: {offer.address or '?'} | Seen: {offer.time or '?'}"
            )
            acc_btn.label = "Accept & Add to Fleet"
        else:
            assert isinstance(offer, PendingFolderOffer)
            host_st = self.matrix.node_states.get(offer.host_name)
            exists = bool(host_st and offer.folder_id in host_st.folders)
            det.update(
                f"Host: {offer.host_name} | Folder: {offer.label} ({offer.folder_id})\n"
                f"From: {offer.offering_device_name} ({offer.offering_device_id})\n"
                f"Status on host: {'exists (will share)' if exists else 'new folder (will open New Folder modal)'}"
            )
            acc_btn.label = "Share Folder" if exists else "Add New Folder"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "close-btn":
            self.dismiss(None)
            return
        cur = self._current_offer()
        if not cur:
            return
        kind, offer = cur
        if bid == "accept-btn":
            self.dismiss((f"accept_{kind}", offer))
        elif bid == "dismiss-btn":
            self.dismiss((f"dismiss_{kind}", offer))
        elif bid == "ignore-btn":
            self.dismiss((f"ignore_{kind}", offer))

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class EditIgnoresModal(ModalScreen[list[str] | None]):
    """Edit .stignore patterns for a folder on a specific node."""

    CSS = """
    EditIgnoresModal {
        align: center middle;
    }
    #ignores-box {
        width: 78;
        height: 24;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #ignores-area {
        height: 1fr;
        margin: 1 0;
    }
    #btn-row { height: auto; }
    Button { margin-right: 2; }
    """

    def __init__(self, folder_id: str, node_label: str, lines: list[str]) -> None:
        super().__init__()
        self.folder_id = folder_id
        self.node_label = node_label
        self.initial_text = "\n".join(lines)

    def compose(self) -> ComposeResult:
        with Vertical(id="ignores-box"):
            yield Label(f"Edit .stignore: {self.folder_id} @ {self.node_label}")
            yield TextArea(self.initial_text, id="ignores-area")
            with Horizontal(id="btn-row"):
                yield Button("Save", variant="primary", id="save-btn")
                yield Button("Cancel", id="cancel-btn")

    def on_mount(self) -> None:
        self.query_one("#ignores-area", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-btn":
            text = self.query_one("#ignores-area", TextArea).text
            lines = text.splitlines()
            self.dismiss(lines)
        else:
            self.dismiss(None)

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class FolderOpsModal(ModalScreen[str | None]):
    """Quick per-folder/per-cell operations: Rescan, Pause/Resume, Edit .stignore."""

    CSS = """
    FolderOpsModal {
        align: center middle;
    }
    #ops-box {
        width: 64;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #ops-info { margin: 1 0; }
    .ops-btn { width: 100%; margin-bottom: 1; }
    """

    def __init__(
        self,
        folder_id: str,
        node_name: str | None,
        node_label: str | None,
        *,
        can_node_ops: bool,
        is_paused: bool,
    ) -> None:
        super().__init__()
        self.folder_id = folder_id
        self.node_name = node_name
        self.node_label = node_label
        self.can_node_ops = can_node_ops
        self.is_paused = is_paused

    def compose(self) -> ComposeResult:
        pause_lbl = "Resume Folder" if self.is_paused else "Pause Folder"
        scope = f"{self.folder_id} @ {self.node_label}" if self.node_label else self.folder_id
        with Vertical(id="ops-box"):
            yield Label(f"Folder Operations: {scope}")
            if self.can_node_ops:
                yield Static("Actions for selected node or across all online nodes:", id="ops-info")
                yield Button(f"Rescan on {self.node_label}", variant="primary", id="rescan-one", classes="ops-btn")
                yield Button("Rescan on ALL online nodes", id="rescan-all", classes="ops-btn")
                yield Button(f"{pause_lbl} on {self.node_label}", id="toggle-pause", classes="ops-btn")
                yield Button(f"Edit .stignore on {self.node_label}", id="edit-ignores", classes="ops-btn")
            else:
                yield Static("Node is offline / mobile / unselected — fleet actions only:", id="ops-info")
                yield Button("Rescan on ALL online nodes", variant="primary", id="rescan-all", classes="ops-btn")
            yield Button("Close", id="close-btn", classes="ops-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "close-btn" or bid is None:
            self.dismiss(None)
        else:
            self.dismiss(bid)

    def on_key(self, event: Any) -> None:
        if event.key == "escape":
            self.dismiss(None)


class SyncFleetApp(App[None]):
    TITLE = "syncfleet-tui"
    SUB_TITLE = "Syncthing Folder x Machine Matrix"

    CSS = """
    #matrix {
        height: 1fr;
    }
    #detail-bar {
        height: 5;
        border-top: solid $primary;
        padding: 0 1;
        background: $panel;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("space", "toggle_cell", "Toggle [RW/OFF]"),
        Binding("enter", "toggle_cell", "Toggle", show=False),
        Binding("m", "cycle_mode", "m/M Mode"),
        Binding("M", "cycle_mode_reverse", "Prev Mode", show=False),
        Binding("a", "apply", "Apply"),
        Binding("u", "undo_all", "Discard"),
        Binding("f", "fix_asymmetries", "Fix Asym"),
        Binding("n", "new_folder", "New Folder"),
        Binding("e", "edit_node_name", "Rename Col"),
        Binding("p", "pending_offers", "Pending"),
        Binding("i", "show_id", "Show ID"),
        Binding("s", "rescan", "Rescan"),
        Binding("o", "folder_ops", "Ops"),
        Binding("h", "cursor_left", "Left", show=False),
        Binding("l", "cursor_right", "Right", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]

    def __init__(self, config: FleetConfig, *, unlock_archival: bool = False) -> None:
        super().__init__()
        self.config = config
        self.unlock_archival = unlock_archival
        self.matrix = FleetMatrix(config=config)
        self.staged: dict[tuple[str, str], str] = {}
        self.new_folders: dict[str, FolderMeta] = {}
        self._row_folder_ids: list[str] = []
        self._last_apply_msg: str = ""

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(
            id="matrix",
            cursor_type="cell",
            fixed_columns=1,
            header_height=2,
            zebra_stripes=True,
        )
        yield Static("Loading fleet state...", id="detail-bar")
        yield Footer()

    async def on_mount(self) -> None:
        await self._reload()

    async def _reload(self) -> None:
        detail = self.query_one("#detail-bar", Static)
        detail.update("Polling fleet Syncthing REST APIs...")
        self.matrix = await poll_fleet(self.config)
        self._rebuild_table()
        self._update_detail()

    def _all_folder_ids(self) -> list[str]:
        ids = set(self.matrix.folders.keys()) | set(self.new_folders.keys())
        return sorted(ids)

    def _rebuild_table(self) -> None:
        table = self.query_one("#matrix", DataTable)
        cur_coord = table.cursor_coordinate
        table.clear(columns=True)

        table.add_column(Text("Folder\n(Size)"), key="__folder__")
        for name in self.matrix.node_names:
            st = self.matrix.node_states.get(name)
            ncfg = self.config.get_node(name)
            col_label = ncfg.header_name if ncfg else name
            if ncfg and ncfg.auto_accept_from:
                hdr = f"{col_label}\n[MOB]"
            elif st and st.online:
                hdr = f"{col_label}\n[ON/ARC]" if (ncfg and ncfg.is_archival) else f"{col_label}\n[ON]"
            else:
                hdr = f"{col_label}\n[OFF/ARC]" if (ncfg and ncfg.is_archival) else f"{col_label}\n[OFF]"
            table.add_column(Text(hdr), key=name)

        self._row_folder_ids = self._all_folder_ids()
        corpus_bytes = 0
        for fid in self._row_folder_ids:
            meta = self.matrix.folders.get(fid) or self.new_folders[fid]
            corpus_bytes += meta.global_bytes
            size_str = format_bytes(meta.global_bytes) if meta.global_bytes else "new"
            if meta.label.lower() == fid.lower():
                row_label = f"{meta.label} [{size_str}]"
            else:
                row_label = f"{meta.label} ({fid}) [{size_str}]"
            row_cells = [row_label]
            for name in self.matrix.node_names:
                cell = self.matrix.get_cell(fid, name)
                staged_mode = self.staged.get((fid, name))
                row_cells.append(cell.render(staged_mode))
            table.add_row(*(Text(c) for c in row_cells), key=fid)

        if self._row_folder_ids:
            total_row: list[Text] = [Text(f"Total Used [{format_bytes(corpus_bytes)}]", style="bold")]
            for name in self.matrix.node_names:
                total_b, _cnt, projected, known = self.matrix.node_total_bytes(
                    name, self.staged, self.new_folders
                )
                if not known:
                    total_row.append(Text("offline", style="dim"))
                else:
                    suffix = "*" if projected else ""
                    style = "bold yellow" if projected else "bold cyan"
                    total_row.append(Text(f"{format_bytes(total_b)}{suffix}", style=style))
            table.add_row(*total_row, key="__total__")

            row_idx = min(cur_coord.row, len(self._row_folder_ids))
            col_idx = max(1, min(cur_coord.column, len(self.matrix.node_names)))
            table.move_cursor(row=row_idx, column=col_idx)

    def _selected_cell_key(self) -> tuple[str, str] | None:
        table = self.query_one("#matrix", DataTable)
        if not self._row_folder_ids:
            return None
        row = table.cursor_row
        col = table.cursor_column
        if row < 0 or row >= len(self._row_folder_ids):
            return None
        if col < 1 or col > len(self.matrix.node_names):
            return None
        return (self._row_folder_ids[row], self.matrix.node_names[col - 1])

    def _update_detail(self) -> None:
        detail = self.query_one("#detail-bar", Static)
        table = self.query_one("#matrix", DataTable)
        sel = self._selected_cell_key()
        staged_count = len(self.staged)
        pending_count = len(self.matrix.pending_devices) + len(self.matrix.pending_folders)
        pending_info = f" | Pending: {pending_count} (press 'p')" if pending_count else ""
        apply_line = f"\nLast apply: {self._last_apply_msg}" if self._last_apply_msg else ""
        if not sel:
            if self._row_folder_ids and table.cursor_row == len(self._row_folder_ids):
                col = table.cursor_column
                if 1 <= col <= len(self.matrix.node_names):
                    node_name = self.matrix.node_names[col - 1]
                    ncfg = self.config.get_node(node_name)
                    node_label = (
                        f"{ncfg.display_name} ({node_name})"
                        if (ncfg and ncfg.display_name)
                        else node_name
                    )
                    total_b, cnt, projected, known = self.matrix.node_total_bytes(
                        node_name, self.staged, self.new_folders
                    )
                    proj_note = " (projected with staged edits)" if projected else ""
                    used_str = format_bytes(total_b) if known else "offline (unknown)"
                    detail.update(
                        f"Total @ {node_label} | Used: {used_str} across {cnt} folder(s){proj_note}\n"
                        f"Staged edits: {staged_count}{pending_info} | 'n' new, 'e' rename, 'i' Show ID, 'r' refresh.{apply_line}"
                    )
                    return
                corpus_b = sum(
                    (self.matrix.folders.get(fid) or self.new_folders[fid]).global_bytes
                    for fid in self._row_folder_ids
                )
                detail.update(
                    f"Fleet corpus total: {format_bytes(corpus_b)} across {len(self._row_folder_ids)} folder(s)\n"
                    f"Staged edits: {staged_count}{pending_info} | 'n' new, 'r' refresh.{apply_line}"
                )
                return
            detail.update(f"Staged edits: {staged_count}{pending_info} | 'n' new, 'r' refresh.{apply_line}")
            return
        fid, node_name = sel
        cell = self.matrix.get_cell(fid, node_name)
        staged = self.staged.get((fid, node_name))
        effective = staged if staged is not None else cell.mode
        st = self.matrix.node_states.get(node_name)
        ncfg = self.config.get_node(node_name)
        node_label = f"{ncfg.display_name} ({node_name})" if (ncfg and ncfg.display_name) else node_name
        node_status = "online" if (st and st.online) else (f"via {cell.via_hub}" if cell.via_hub else f"offline ({st.error if st else ''})")
        if cell.paused:
            node_status = f"{node_status}, PAUSED"
        path_info = cell.path or ncfg.folder_path_for(fid)  # type: ignore[union-attr]
        asym_info = " | ASYMMETRIC SHARE (press 'f' to fix)" if cell.asymmetric else ""
        detail.update(
            f"Cell: {fid} @ {node_label} ({node_status}) | Mode: {effective} | Path: {path_info}\n"
            f"Global: {format_bytes(cell.global_bytes)} | Local: {format_bytes(cell.local_bytes)} | "
            f"Need: {format_bytes(cell.need_bytes)} | Staged: {staged_count}{pending_info}{asym_info}{apply_line}"
        )

    def on_data_table_cell_highlighted(self, _event: DataTable.CellHighlighted) -> None:
        self._last_apply_msg = ""
        self._update_detail()

    def _stage_mode(self, fid: str, node_name: str, new_mode: str) -> None:
        ncfg = self.config.get_node(node_name)
        cur_mode = self.matrix.get_cell(fid, node_name).mode
        if ncfg and ncfg.is_archival and cur_mode != "off" and new_mode == "off" and not self.unlock_archival:
            self.notify(
                f"{node_name} is archival — cannot uncheck (restart with --unlock-archival to override)",
                severity="warning",
            )
            return
        if new_mode == cur_mode:
            self.staged.pop((fid, node_name), None)
        else:
            self.staged[(fid, node_name)] = new_mode
        self._rebuild_table()
        self._update_detail()

    def action_toggle_cell(self) -> None:
        sel = self._selected_cell_key()
        if not sel:
            return
        fid, node_name = sel
        cur = self.staged.get((fid, node_name), self.matrix.get_cell(fid, node_name).mode)
        new_mode = "sendreceive" if cur == "off" else "off"
        self._stage_mode(fid, node_name, new_mode)

    def _cycle_mode(self, delta: int) -> None:
        sel = self._selected_cell_key()
        if not sel:
            return
        fid, node_name = sel
        ncfg = self.config.get_node(node_name)
        live_mode = self.matrix.get_cell(fid, node_name).mode
        cur = self.staged.get((fid, node_name), live_mode)
        if ncfg and ncfg.is_archival and live_mode != "off" and not self.unlock_archival:
            modes: tuple[str, ...] = ("sendreceive", "sendonly", "receiveonly")
        else:
            modes = VALID_MODES
        idx = modes.index(cur) if cur in modes else 0
        next_mode = modes[(idx + delta) % len(modes)]
        self._stage_mode(fid, node_name, next_mode)

    def action_cycle_mode(self) -> None:
        self._cycle_mode(1)

    def action_cycle_mode_reverse(self) -> None:
        self._cycle_mode(-1)

    def action_undo_all(self) -> None:
        self.staged.clear()
        self.new_folders.clear()
        self._rebuild_table()
        self._update_detail()

    def action_fix_asymmetries(self) -> None:
        asym = self.matrix.detect_asymmetries()
        missing_arch = self.matrix.detect_missing_archival()
        if not asym and not missing_arch:
            self.notify("No asymmetric shares or missing archival folders detected.")
            return
        count = 0
        for fid, _src, missing_peer in asym:
            cur = self.matrix.get_cell(fid, missing_peer).mode
            if cur == "off":
                self.staged[(fid, missing_peer)] = "sendreceive"
                count += 1
        for fid, arch_node in missing_arch:
            if (fid, arch_node) not in self.staged:
                self.staged[(fid, arch_node)] = "sendreceive"
                count += 1
        self._rebuild_table()
        self._update_detail()
        self.notify(f"Staged fixes for {count} peer/archival gap(s). Press 'a' to review & apply.")

    def _selected_node_name(self) -> str | None:
        table = self.query_one("#matrix", DataTable)
        col = table.cursor_column
        if col < 1 or col > len(self.matrix.node_names):
            return None
        return self.matrix.node_names[col - 1]

    def action_edit_node_name(self) -> None:
        node_name = self._selected_node_name()
        if not node_name:
            self.notify("Move cursor to a device column to rename it.")
            return
        ncfg = self.config.get_node(node_name)
        if not ncfg:
            return

        def _on_close(result: str | None) -> None:
            if result is None:
                return
            clean = "" if (not result or result == ncfg.name) else result
            ncfg.display_name = clean
            if self.config.config_path.is_file():
                try:
                    save_node_display_name(self.config.config_path, ncfg.name, clean)
                except Exception as exc:
                    self.notify(f"Saved in memory, failed to update config: {exc}", severity="error")
            self._rebuild_table()
            self._update_detail()
            self.notify(f"Column '{ncfg.name}' -> '{ncfg.header_name}'")

        self.push_screen(EditNodeNameModal(ncfg), _on_close)

    def _selected_folder_id(self) -> str | None:
        table = self.query_one("#matrix", DataTable)
        row = table.cursor_row
        if not self._row_folder_ids or row < 0 or row >= len(self._row_folder_ids):
            return None
        return self._row_folder_ids[row]

    def action_show_id(self) -> None:
        node_name = self._selected_node_name()
        if not node_name:
            self.notify("Move cursor to a device column to view its ID & QR code.")
            return
        ncfg = self.config.get_node(node_name)
        st = self.matrix.node_states.get(node_name)
        did = (st.device_id if st and st.device_id else "") or (ncfg.device_id if ncfg else "")
        if not did:
            self.notify(f"Device ID unknown for '{node_name}' (node offline or unconfigured).", severity="warning")
            return
        label = ncfg.header_name if ncfg else node_name
        url = ncfg.url if ncfg else ""
        self.push_screen(ShowIDModal(label, did, url))

    def action_pending_offers(self) -> None:
        def _on_close(result: tuple[str, Any] | None) -> None:
            if not result:
                return
            action, offer = result
            if action == "accept_device":
                assert isinstance(offer, PendingDeviceOffer)

                def _on_dev_cfg(new_node: NodeConfig | None) -> None:
                    if new_node is None:
                        return
                    asyncio.create_task(self._accept_device(offer, new_node))

                self.push_screen(AcceptDeviceModal(offer), _on_dev_cfg)
            elif action == "dismiss_device":
                asyncio.create_task(self._handle_pending_op(lambda: dismiss_pending_device(self.matrix, offer), "Dismissed device offer"))
            elif action == "ignore_device":
                asyncio.create_task(self._handle_pending_op(lambda: ignore_pending_device(self.matrix, offer), "Ignored device"))
            elif action == "accept_folder":
                assert isinstance(offer, PendingFolderOffer)
                asyncio.create_task(self._accept_folder(offer))
            elif action == "dismiss_folder":
                asyncio.create_task(self._handle_pending_op(lambda: dismiss_pending_folder(self.matrix, offer), "Dismissed folder offer"))
            elif action == "ignore_folder":
                asyncio.create_task(self._handle_pending_op(lambda: ignore_pending_folder(self.matrix, offer), "Ignored folder offer"))

        self.push_screen(PendingModal(self.matrix), _on_close)

    async def _accept_device(self, offer: PendingDeviceOffer, new_node: NodeConfig) -> None:
        try:
            msg = await accept_pending_device(self.matrix, offer, new_node)
            self._last_apply_msg = msg
            await self._reload()
            self.notify(msg)
        except Exception as exc:
            self.notify(f"Accept device failed: {exc}", severity="error")

    async def _accept_folder(self, offer: PendingFolderOffer) -> None:
        try:
            res = await accept_pending_folder_share(self.matrix, offer)
            if res == "NEW":
                archival_nodes = {n.name for n in self.config.nodes if n.is_archival}

                def _on_new(result: tuple[FolderMeta, list[str]] | None) -> None:
                    if not result:
                        return
                    meta, selected = result
                    self.new_folders[meta.folder_id] = meta
                    for node_name in selected:
                        self.staged[(meta.folder_id, node_name)] = "sendreceive"
                    self._rebuild_table()
                    self._update_detail()

                self.push_screen(
                    NewFolderModal(
                        self.matrix.node_names,
                        archival_nodes=archival_nodes,
                        unlock_archival=self.unlock_archival,
                        initial_fid=offer.folder_id,
                        initial_label=offer.label,
                    ),
                    _on_new,
                )
                return
            self._last_apply_msg = res
            await self._reload()
            self.notify(res)
        except Exception as exc:
            self.notify(f"Accept folder failed: {exc}", severity="error")

    async def _handle_pending_op(self, coro_fn: Any, ok_msg: str) -> None:
        try:
            await coro_fn()
            self._last_apply_msg = ok_msg
            await self._reload()
            self.notify(ok_msg)
        except Exception as exc:
            self.notify(f"Pending action failed: {exc}", severity="error")

    def action_rescan(self) -> None:
        fid = self._selected_folder_id()
        if not fid:
            self.notify("Move cursor to a folder row to rescan.")
            return
        node_name = self._selected_node_name()
        if node_name:
            ncfg = self.config.get_node(node_name)
            st = self.matrix.node_states.get(node_name)
            if not (ncfg and ncfg.is_direct_api and st and st.online and fid in st.folders):
                node_name = None
        asyncio.create_task(self._run_rescan(fid, node_name))

    async def _run_rescan(self, fid: str, node_name: str | None) -> None:
        try:
            nodes = await rescan_cells(self.matrix, fid, node_name)
            if not nodes:
                self.notify(f"No online nodes hosting '{fid}' to rescan.", severity="warning")
                return
            msg = f"Rescan triggered for '{fid}' on {', '.join(nodes)}"
            self._last_apply_msg = msg
            self._update_detail()
            self.notify(msg)
        except Exception as exc:
            self.notify(f"Rescan failed: {exc}", severity="error")

    def action_folder_ops(self) -> None:
        fid = self._selected_folder_id()
        if not fid:
            self.notify("Move cursor to a folder row for folder operations.")
            return
        node_name = self._selected_node_name()
        ncfg = self.config.get_node(node_name) if node_name else None
        st = self.matrix.node_states.get(node_name) if node_name else None
        can_node_ops = bool(node_name and ncfg and ncfg.is_direct_api and st and st.online and fid in st.folders)
        node_label = ncfg.header_name if (ncfg and node_name) else node_name
        is_paused = self.matrix.get_cell(fid, node_name).paused if (node_name and can_node_ops) else False

        def _on_choice(choice: str | None) -> None:
            if not choice:
                return
            if choice == "rescan-one" and node_name:
                asyncio.create_task(self._run_rescan(fid, node_name))
            elif choice == "rescan-all":
                asyncio.create_task(self._run_rescan(fid, None))
            elif choice == "toggle-pause" and node_name:
                asyncio.create_task(self._run_toggle_pause(fid, node_name))
            elif choice == "edit-ignores" and node_name:
                asyncio.create_task(self._open_ignores(fid, node_name, node_label or node_name))

        self.push_screen(
            FolderOpsModal(
                fid,
                node_name,
                node_label,
                can_node_ops=can_node_ops,
                is_paused=is_paused,
            ),
            _on_choice,
        )

    async def _run_toggle_pause(self, fid: str, node_name: str) -> None:
        try:
            paused = await toggle_pause_folder(self.matrix, fid, node_name)
            state_str = "paused" if paused else "resumed"
            self._last_apply_msg = f"{fid} @ {node_name} {state_str}"
            await self._reload()
            self.notify(self._last_apply_msg)
        except Exception as exc:
            self.notify(f"Pause/resume failed: {exc}", severity="error")

    async def _open_ignores(self, fid: str, node_name: str, node_label: str) -> None:
        try:
            lines = await fetch_folder_ignores(self.matrix, fid, node_name)
        except Exception as exc:
            self.notify(f"Failed to load .stignore: {exc}", severity="error")
            return

        def _on_save(new_lines: list[str] | None) -> None:
            if new_lines is None:
                return
            asyncio.create_task(self._save_ignores(fid, node_name, new_lines))

        self.push_screen(EditIgnoresModal(fid, node_label, lines), _on_save)

    async def _save_ignores(self, fid: str, node_name: str, lines: list[str]) -> None:
        try:
            await save_folder_ignores(self.matrix, fid, node_name, lines)
            self._last_apply_msg = f"Saved .stignore for {fid} @ {node_name} ({len(lines)} line(s))"
            self._update_detail()
            self.notify(self._last_apply_msg)
        except Exception as exc:
            self.notify(f"Failed to save .stignore: {exc}", severity="error")

    def action_new_folder(self) -> None:
        def _on_close(result: tuple[FolderMeta, list[str]] | None) -> None:
            if not result:
                return
            meta, selected = result
            self.new_folders[meta.folder_id] = meta
            for node_name in selected:
                self.staged[(meta.folder_id, node_name)] = "sendreceive"
            self._rebuild_table()
            self._update_detail()

        archival_nodes = {n.name for n in self.config.nodes if n.is_archival}
        self.push_screen(
            NewFolderModal(
                self.matrix.node_names,
                archival_nodes=archival_nodes,
                unlock_archival=self.unlock_archival,
            ),
            _on_close,
        )

    def action_apply(self) -> None:
        if not self.staged:
            self.notify("No staged changes to apply.")
            return
        plan = self.matrix.validate_changes(
            self.staged,
            self.new_folders,
            allow_archival_edits=self.unlock_archival,
        )

        def _after_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            asyncio.create_task(self._run_apply(plan))

        self.push_screen(ConfirmApplyModal(self.matrix, plan), _after_confirm)

    async def _run_apply(self, plan: ChangePlan) -> None:
        detail = self.query_one("#detail-bar", Static)
        detail.update("Applying changes via Syncthing REST API...")
        try:
            logs = await apply_plan(self.matrix, plan)
            self.staged.clear()
            self.new_folders.clear()
            self._last_apply_msg = "; ".join(logs) if logs else "no-op"
            await self._reload()
            self.notify("Applied: " + self._last_apply_msg)
        except Exception as exc:
            self._last_apply_msg = f"FAILED: {exc}"
            self.notify(f"Apply failed: {exc}", severity="error")
            self._update_detail()

    def action_refresh(self) -> None:
        asyncio.create_task(self._reload())

    def action_cursor_left(self) -> None:
        self.query_one("#matrix", DataTable).action_cursor_left()

    def action_cursor_right(self) -> None:
        self.query_one("#matrix", DataTable).action_cursor_right()

    def action_cursor_up(self) -> None:
        self.query_one("#matrix", DataTable).action_cursor_up()

    def action_cursor_down(self) -> None:
        self.query_one("#matrix", DataTable).action_cursor_down()
