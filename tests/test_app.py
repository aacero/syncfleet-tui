from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input, Static, TextArea

from syncfleet_tui.app import (
    AcceptDeviceModal,
    ConfirmApplyModal,
    EditIgnoresModal,
    EditNodeNameModal,
    FolderOpsModal,
    NewFolderModal,
    PendingModal,
    ShowIDModal,
    SyncFleetApp,
)
from syncfleet_tui.config import FleetConfig, NodeConfig, load_fleet_config, save_node_display_name
from syncfleet_tui.model import (
    CellState,
    FleetMatrix,
    FolderMeta,
    NodeState,
    PendingDeviceOffer,
    PendingFolderOffer,
    render_qr_halfblock,
)


def _mock_matrix() -> FleetMatrix:
    nodes = [
        NodeConfig(name="hub", url="https://hub:8384", api_key="k1"),
        NodeConfig(name="workstation", url="https://workstation:8384", api_key="k2"),
        NodeConfig(
            name="phone",
            device_id="DEV-PHONE",
            platform="android",
            role="mobile",
            auto_accept_from="hub",
        ),
    ]
    cfg = FleetConfig(nodes=nodes, config_path=Path("/tmp/fleet.toml"))
    m = FleetMatrix(config=cfg)
    m.node_states = {
        "hub": NodeState(node=nodes[0], online=True, device_id="DEV-HUB"),
        "workstation": NodeState(node=nodes[1], online=True, device_id="DEV-WS"),
        "phone": NodeState(node=nodes[2], online=False, device_id="DEV-PHONE"),
    }
    m.folders["pilot"] = FolderMeta(folder_id="pilot", label="Pilot", global_bytes=163)
    m.cells[("pilot", "hub")] = CellState(
        folder_id="pilot", node_name="hub", mode="sendreceive", global_bytes=163, local_bytes=163
    )
    m.cells[("pilot", "workstation")] = CellState(
        folder_id="pilot", node_name="workstation", mode="off"
    )
    m.cells[("pilot", "phone")] = CellState(
        folder_id="pilot", node_name="phone", mode="off", via_hub="hub"
    )
    return m


@pytest.mark.asyncio
async def test_tui_toggle_and_zero_copy_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return _mock_matrix()

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    cfg = _mock_matrix().config
    app = SyncFleetApp(cfg)

    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one("#matrix", DataTable)
        assert table.fixed_columns == 1
        col_labels = [c.label.plain for c in table.columns.values()]
        assert "phone\n[MOB]" in col_labels
        # Cursor starts on row 0, col 1 (hub, currently sendreceive)
        await pilot.press("space")
        assert app.staged == {("pilot", "hub"): "off"}

        # Open confirmation modal; zero-copy requires typing DELETE
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmApplyModal)
        apply_btn = app.screen.query_one("#apply-btn", Button)
        assert apply_btn.disabled is True

        confirm_input = app.screen.query_one("#confirm-input", Input)
        confirm_input.value = "DELETE"
        await pilot.pause()
        assert apply_btn.disabled is False


@pytest.mark.asyncio
async def test_tui_blocks_archival_uncheck(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = _mock_matrix()
    matrix.config.nodes[0].archival = True

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    app = SyncFleetApp(matrix.config)

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("space")
        # Attempting to uncheck archival hub should refuse to stage
        assert app.staged == {}

        # Cycling forward on locked archival node wraps RW -> SO -> RO -> RW (skipping off)
        await pilot.press("m")
        assert app.staged == {("pilot", "hub"): "sendonly"}
        await pilot.press("m")
        assert app.staged == {("pilot", "hub"): "receiveonly"}
        await pilot.press("m")
        assert app.staged == {}

        # Cycling in reverse (Shift+M) goes RW -> RO -> SO -> RW
        await pilot.press("M")
        assert app.staged == {("pilot", "hub"): "receiveonly"}
        await pilot.press("M")
        assert app.staged == {("pilot", "hub"): "sendonly"}
        await pilot.press("M")
        assert app.staged == {}


@pytest.mark.asyncio
async def test_tui_total_used_row_updates_on_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = _mock_matrix()

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    app = SyncFleetApp(matrix.config)

    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one("#matrix", DataTable)
        assert table.row_count == 2
        assert table.get_row("__total__")[0].plain == "Total Used [163 B]"
        assert table.get_row("__total__")[1].plain == "163 B"
        assert table.get_row("__total__")[2].plain == "0 B"

        # Stage pilot onto workstation -> projected total becomes 163 B*
        await pilot.press("right")
        await pilot.press("space")
        assert table.get_row("__total__")[2].plain == "163 B*"

        # Moving cursor down onto Total Used row should not toggle on space
        await pilot.press("down")
        await pilot.press("space")
        assert app.staged == {("pilot", "workstation"): "sendreceive"}


@pytest.mark.asyncio
async def test_tui_new_folder_modal_locks_archival(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = _mock_matrix()
    matrix.config.nodes[0].archival = True

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    app = SyncFleetApp(matrix.config)

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, NewFolderModal)
        hub_cb = app.screen.query_one("#node-hub", Checkbox)
        ws_cb = app.screen.query_one("#node-workstation", Checkbox)
        assert hub_cb.value is True
        assert hub_cb.disabled is True
        assert ws_cb.value is False
        assert ws_cb.disabled is False


@pytest.mark.asyncio
async def test_tui_edit_column_display_name_persists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg_file = tmp_path / "fleet.toml"
    cfg_file.write_text(
        """# Leading comment
[[nodes]]
name = "hub"
url = "https://hub:8384"
api_key = "k1"

[[nodes]]
name = "workstation-long"
url = "https://workstation:8384"
api_key = "k2"
""",
        encoding="utf-8",
    )
    cfg = load_fleet_config(cfg_file)
    matrix = FleetMatrix(config=cfg)
    matrix.node_states = {
        "hub": NodeState(node=cfg.nodes[0], online=True, device_id="DEV-HUB"),
        "workstation-long": NodeState(node=cfg.nodes[1], online=True, device_id="DEV-WS"),
    }
    matrix.folders["pilot"] = FolderMeta(folder_id="pilot", label="Pilot", global_bytes=100)
    matrix.cells[("pilot", "hub")] = CellState(
        folder_id="pilot", node_name="hub", mode="sendreceive", global_bytes=100, local_bytes=100
    )
    matrix.cells[("pilot", "workstation-long")] = CellState(
        folder_id="pilot", node_name="workstation-long", mode="off"
    )

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    app = SyncFleetApp(cfg)

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("right")
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, EditNodeNameModal)
        inp = app.screen.query_one("#display-name-input", Input)
        inp.value = "ws"
        await pilot.click("#save-btn")
        await pilot.pause()

        table = app.query_one("#matrix", DataTable)
        col_labels = [c.label.plain for c in table.columns.values()]
        assert "ws\n[ON]" in col_labels
        assert cfg.nodes[1].display_name == "ws"

    reloaded = load_fleet_config(cfg_file)
    assert reloaded.nodes[1].display_name == "ws"
    assert "# Leading comment" in cfg_file.read_text(encoding="utf-8")

    # Clearing back to empty removes display_name cleanly
    save_node_display_name(cfg_file, "workstation-long", "")
    reloaded2 = load_fleet_config(cfg_file)
    assert reloaded2.nodes[1].display_name == ""
    assert "display_name" not in cfg_file.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_tui_show_id_qr_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = _mock_matrix()
    did = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH"
    matrix.node_states["hub"].device_id = did

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    qr = render_qr_halfblock(did)
    assert any(ch in qr for ch in ("█", "▀", "▄"))

    app = SyncFleetApp(matrix.config)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("i")
        await pilot.pause()
        assert isinstance(app.screen, ShowIDModal)
        assert app.screen.device_id == did
        await pilot.click("#close-btn")
        await pilot.pause()
        assert not isinstance(app.screen, ShowIDModal)


@pytest.mark.asyncio
async def test_tui_pending_offers_accept_device_persists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg_file = tmp_path / "fleet.toml"
    cfg_file.write_text(
        """[[nodes]]
name = "hub"
url = "https://hub:8384"
api_key = "k1"
platform = "linux"
role = "hub"
archival = true
default_path = "~/Sync"
""",
        encoding="utf-8",
    )
    cfg_file.chmod(0o600)
    cfg = load_fleet_config(cfg_file)
    new_did = "1111111-2222222-3333333-4444444-5555555-6666666-7777777-8888888"

    def _build_matrix(accepted: bool) -> FleetMatrix:
        m = FleetMatrix(config=cfg)
        m.node_states["hub"] = NodeState(
            node=cfg.nodes[0],
            online=True,
            device_id="DEV-HUB",
            folders={"pilot": {"id": "pilot", "label": "Pilot", "type": "sendreceive", "devices": []}},
        )
        m.folders["pilot"] = FolderMeta(folder_id="pilot", label="Pilot", global_bytes=100)
        m.cells[("pilot", "hub")] = CellState(
            folder_id="pilot", node_name="hub", mode="sendreceive", global_bytes=100, local_bytes=100
        )
        if not accepted:
            m.pending_devices = [
                PendingDeviceOffer(
                    host_name="hub",
                    device_id=new_did,
                    name="Android Tablet",
                    address="192.0.2.42:22000",
                )
            ]
            m.pending_folders = [
                PendingFolderOffer(
                    host_name="hub",
                    folder_id="notes",
                    label="Notes",
                    offering_device_id="DEV-PEER",
                    offering_device_name="peer",
                )
            ]
        return m

    state = {"accepted": False}
    put_devices: list[dict[str, object]] = []

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return _build_matrix(state["accepted"])

    async def fake_default_dev(_self: object) -> dict[str, object]:
        return {"deviceID": "", "name": "", "addresses": ["dynamic"]}

    async def fake_put_dev(_self: object, body: dict[str, object]) -> None:
        put_devices.append(body)
        state["accepted"] = True

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.get_default_device", fake_default_dev)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.put_device", fake_put_dev)

    app = SyncFleetApp(cfg)
    async with app.run_test() as pilot:
        await pilot.pause()
        detail_txt = str(app.query_one("#detail-bar", Static).content)
        assert "Pending: 2 (press 'p')" in detail_txt

        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, PendingModal)
        await pilot.click("#accept-btn")
        await pilot.pause()
        assert isinstance(app.screen, AcceptDeviceModal)

        app.screen.query_one("#dev-name", Input).value = "tablet"
        app.screen.query_one("#dev-disp", Input).value = "tab"
        await pilot.click("#save-btn")
        await pilot.pause()

    assert len(put_devices) == 1
    assert put_devices[0]["deviceID"] == new_did
    assert put_devices[0]["name"] == "tablet"
    reloaded = load_fleet_config(cfg_file)
    tab = reloaded.get_node("tablet")
    assert tab is not None
    assert tab.display_name == "tab"
    assert tab.device_id == new_did
    assert tab.auto_accept_from == "hub"
    assert (cfg_file.stat().st_mode & 0o777) == 0o600


@pytest.mark.asyncio
async def test_tui_folder_ops_rescan_pause_ignores(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = _mock_matrix()
    matrix.node_states["hub"].folders = {
        "pilot": {"id": "pilot", "label": "Pilot", "type": "sendreceive", "paused": False}
    }
    rescanned: list[str] = []
    paused_patches: list[tuple[str, dict[str, object]]] = []
    saved_ignores: list[tuple[str, list[str]]] = []

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return matrix

    async def fake_rescan(_self: object, fid: str) -> None:
        rescanned.append(fid)

    async def fake_patch(_self: object, fid: str, body: dict[str, object]) -> None:
        paused_patches.append((fid, body))

    async def fake_get_ignores(_self: object, _fid: str) -> list[str]:
        return ["*.tmp", ".DS_Store"]

    async def fake_set_ignores(_self: object, fid: str, lines: list[str]) -> None:
        saved_ignores.append((fid, lines))

    monkeypatch.setattr("syncfleet_tui.app.poll_fleet", fake_poll)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.rescan_folder", fake_rescan)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.patch_folder", fake_patch)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.get_ignores", fake_get_ignores)
    monkeypatch.setattr("syncfleet_tui.client.SyncthingClient.set_ignores", fake_set_ignores)

    app = SyncFleetApp(matrix.config)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Direct 's' rescan
        await pilot.press("s")
        await pilot.pause()
        assert rescanned == ["pilot"]

        # 'o' -> FolderOpsModal -> toggle pause
        await pilot.press("o")
        await pilot.pause()
        assert isinstance(app.screen, FolderOpsModal)
        await pilot.click("#toggle-pause")
        await pilot.pause()
        assert paused_patches == [("pilot", {"paused": True})]

        # 'o' -> Edit .stignore -> Save
        await pilot.press("o")
        await pilot.pause()
        assert isinstance(app.screen, FolderOpsModal)
        await pilot.click("#edit-ignores")
        await pilot.pause()
        assert isinstance(app.screen, EditIgnoresModal)
        area = app.screen.query_one("#ignores-area", TextArea)
        area.text = "*.tmp\nnode_modules/"
        await pilot.click("#save-btn")
        await pilot.pause()
        assert saved_ignores == [("pilot", ["*.tmp", "node_modules/"])]
