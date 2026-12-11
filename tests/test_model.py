from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from syncfleet_tui.config import FleetConfig, NodeConfig
from syncfleet_tui.model import (
    CellState,
    FleetMatrix,
    FolderMeta,
    NodeState,
    apply_plan,
)


def _make_matrix() -> FleetMatrix:
    nodes = [
        NodeConfig(name="hub", url="https://hub:8384", api_key="k1", heavy_path="/srv/user/Sync"),
        NodeConfig(name="workstation", url="https://workstation:8384", api_key="k2"),
        NodeConfig(
            name="tablet",
            device_id="DEV-TABLET",
            platform="android",
            role="mobile",
            auto_accept_from="hub",
            default_path="/storage/emulated/0/Sync",
        ),
    ]
    cfg = FleetConfig(nodes=nodes, config_path=Path("/tmp/fleet.toml"))
    m = FleetMatrix(config=cfg)
    m.node_states = {
        "hub": NodeState(
            node=nodes[0],
            online=True,
            device_id="DEV-HUB",
            folders={
                "docs": {
                    "id": "docs",
                    "label": "Docs",
                    "type": "sendreceive",
                    "path": "/home/user/Sync/Docs",
                    "devices": [{"deviceID": "DEV-HUB"}, {"deviceID": "DEV-WS"}],
                }
            },
            known_devices={"DEV-HUB": {}, "DEV-WS": {}},
        ),
        "workstation": NodeState(
            node=nodes[1],
            online=True,
            device_id="DEV-WS",
            folders={
                "docs": {
                    "id": "docs",
                    "label": "Docs",
                    "type": "sendreceive",
                    "path": "/home/user/Sync/Docs",
                    "devices": [{"deviceID": "DEV-HUB"}, {"deviceID": "DEV-WS"}],
                }
            },
            known_devices={"DEV-HUB": {}, "DEV-WS": {}},
        ),
        "tablet": NodeState(node=nodes[2], online=False, device_id="DEV-TABLET"),
    }
    m.folders["docs"] = FolderMeta(folder_id="docs", label="Docs", global_bytes=1024)
    m.cells[("docs", "hub")] = CellState(
        folder_id="docs", node_name="hub", mode="sendreceive", global_bytes=1024, local_bytes=1024
    )
    m.cells[("docs", "workstation")] = CellState(
        folder_id="docs", node_name="workstation", mode="sendreceive", global_bytes=1024, local_bytes=1024
    )
    m.cells[("docs", "tablet")] = CellState(
        folder_id="docs", node_name="tablet", mode="off", via_hub="hub"
    )
    return m


def test_zero_copy_requires_confirm_word() -> None:
    m = _make_matrix()
    plan = m.validate_changes({("docs", "hub"): "off", ("docs", "workstation"): "off"})
    assert plan.requires_confirm_word is True
    assert plan.has_critical is True
    assert any("ZERO synced machines" in w.message for w in plan.warnings)


def test_single_copy_warning() -> None:
    m = _make_matrix()
    plan = m.validate_changes({("docs", "workstation"): "off"})
    assert not plan.requires_confirm_word
    assert any(w.severity == "WARNING" and "only 1 machine" in w.message for w in plan.warnings)


def test_no_writer_deadlock_warnings() -> None:
    m = _make_matrix()
    plan_ro = m.validate_changes({("docs", "hub"): "receiveonly", ("docs", "workstation"): "receiveonly"})
    assert any("ONLY Receive-Only" in w.message for w in plan_ro.warnings)

    plan_so = m.validate_changes({("docs", "hub"): "sendonly", ("docs", "workstation"): "sendonly"})
    assert any("ONLY Send-Only" in w.message for w in plan_so.warnings)


def test_unsynced_local_changes_guard() -> None:
    m = _make_matrix()
    m.cells[("docs", "workstation")].need_bytes = 512
    plan = m.validate_changes({("docs", "hub"): "off"})
    assert plan.has_critical
    assert any("pending sync bytes" in w.message for w in plan.warnings)


def test_detect_asymmetries() -> None:
    m = _make_matrix()
    # Workstation drops docs locally while hub still lists DEV-WS
    m.node_states["workstation"].folders.pop("docs")
    asym = m.detect_asymmetries()
    assert asym == [("docs", "hub", "workstation")]


def test_archival_protection_and_gap_detection() -> None:
    m = _make_matrix()
    m.config.nodes[0].archival = True

    # Default validation blocks unchecking an archival node
    plan_blocked = m.validate_changes({("docs", "hub"): "off"})
    assert plan_blocked.has_blocked is True
    assert any(w.severity == "BLOCKED" for w in plan_blocked.warnings)

    # With allow_archival_edits=True, it becomes CRITICAL requiring confirm word
    plan_override = m.validate_changes({("docs", "hub"): "off"}, allow_archival_edits=True)
    assert plan_override.has_blocked is False
    assert plan_override.requires_confirm_word is True

    # Detect folder present on workstation but missing on archival hub
    m.folders["notes"] = FolderMeta(folder_id="notes", label="Notes", global_bytes=500)
    m.cells[("notes", "hub")] = CellState(folder_id="notes", node_name="hub", mode="off")
    m.cells[("notes", "workstation")] = CellState(folder_id="notes", node_name="workstation", mode="sendreceive")
    assert m.detect_missing_archival() == [("notes", "hub")]


@pytest.mark.asyncio
async def test_apply_plan_auto_accept_hub_scoping(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _make_matrix()
    calls: list[tuple[str, str, Any]] = []

    class FakeClient:
        def __init__(self, base_url: str, api_key: str, **kwargs: Any) -> None:
            self.base_url = base_url

        async def get_default_device(self) -> dict[str, Any]:
            return {"deviceID": "", "name": "", "addresses": ["dynamic"]}

        async def put_device(self, dev: dict[str, Any]) -> None:
            calls.append((self.base_url, "PUT_DEVICE", dev["deviceID"]))

        async def patch_folder(self, fid: str, body: dict[str, Any]) -> None:
            calls.append((self.base_url, "PATCH_FOLDER", body))

        async def delete_folder(self, fid: str) -> None:
            calls.append((self.base_url, "DELETE_FOLDER", fid))

    monkeypatch.setattr("syncfleet_tui.model.SyncthingClient", FakeClient)

    plan = m.validate_changes({("docs", "tablet"): "sendreceive"})
    await apply_plan(m, plan)

    hub_patches = [b for url, op, b in calls if url == "https://hub:8384" and op == "PATCH_FOLDER"]
    ws_patches = [b for url, op, b in calls if url == "https://workstation:8384" and op == "PATCH_FOLDER"]
    assert len(hub_patches) == 1
    assert any(d["deviceID"] == "DEV-TABLET" for d in hub_patches[0]["devices"])
    assert len(ws_patches) == 1
    assert not any(d["deviceID"] == "DEV-TABLET" for d in ws_patches[0]["devices"])


def test_node_total_bytes_live_staged_and_offline() -> None:
    m = _make_matrix()
    m.folders["music"] = FolderMeta(folder_id="music", label="Music", global_bytes=2048)
    m.cells[("music", "hub")] = CellState(
        folder_id="music", node_name="hub", mode="sendreceive", global_bytes=2048, local_bytes=2048
    )
    m.cells[("music", "workstation")] = CellState(folder_id="music", node_name="workstation", mode="off")
    m.cells[("music", "tablet")] = CellState(
        folder_id="music", node_name="tablet", mode="sendreceive", global_bytes=2048, via_hub="hub"
    )

    assert m.node_total_bytes("hub") == (3072, 2, False, True)
    assert m.node_total_bytes("workstation") == (1024, 1, False, True)
    assert m.node_total_bytes("tablet") == (2048, 1, False, True)

    # Staging music onto workstation projects 3072 across 2 folders
    assert m.node_total_bytes("workstation", staged={("music", "workstation"): "sendreceive"}) == (
        3072,
        2,
        True,
        True,
    )

    # Offline direct-API node returns unknown
    m.node_states["workstation"].online = False
    assert m.node_total_bytes("workstation") == (0, 0, False, False)


@pytest.mark.asyncio
async def test_apply_plan_enables_staggered_versioning_on_archival(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m = _make_matrix()
    m.config.nodes[0].archival = True
    created: list[tuple[str, dict[str, Any]]] = []

    class FakeClient:
        def __init__(self, base_url: str, api_key: str, **kwargs: Any) -> None:
            self.base_url = base_url

        async def get_default_folder(self) -> dict[str, Any]:
            return {
                "id": "",
                "label": "",
                "path": "",
                "type": "sendreceive",
                "devices": [],
                "versioning": {"cleanupIntervalS": 3600, "fsPath": "", "fsType": "basic"},
            }

        async def put_folder(self, cfg: dict[str, Any]) -> None:
            created.append((self.base_url, cfg))

    monkeypatch.setattr("syncfleet_tui.model.SyncthingClient", FakeClient)

    meta = FolderMeta(folder_id="notes", label="Notes", heavy=False)
    plan = m.validate_changes(
        {("notes", "hub"): "sendreceive", ("notes", "workstation"): "sendreceive"},
        new_folders={"notes": meta},
    )
    logs = await apply_plan(m, plan)

    hub_cfg = next(c for url, c in created if url == "https://hub:8384")
    ws_cfg = next(c for url, c in created if url == "https://workstation:8384")
    assert hub_cfg["versioning"]["type"] == "staggered"
    assert hub_cfg["versioning"]["params"]["maxAge"] == "31536000"
    assert ws_cfg["versioning"].get("type", "") != "staggered"
    assert any("[staggered versioning]" in line for line in logs)


def test_cli_add_subcommand_seed_and_archival(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from syncfleet_tui import cli

    src_dir = tmp_path / "src_notes"
    src_dir.mkdir()
    (src_dir / "hello.txt").write_text("hi", encoding="utf-8")

    hub_sync = tmp_path / "hub_sync"
    ws_sync = tmp_path / "ws_sync"
    cfg_file = tmp_path / "fleet.toml"
    cfg_file.write_text(
        f"""[[nodes]]
name = "hub"
url = "https://hub:8384"
api_key = "k1"
archival = true
default_path = "{hub_sync}"

[[nodes]]
name = "workstation"
url = "https://workstation:8384"
api_key = "k2"
default_path = "{ws_sync}"
""",
        encoding="utf-8",
    )

    m = _make_matrix()
    m.config = cli.load_fleet_config(cfg_file)
    m.node_states["hub"].node = m.config.nodes[0]
    m.node_states["workstation"].node = m.config.nodes[1]
    m.node_states.pop("tablet")

    async def fake_poll(_cfg: FleetConfig) -> FleetMatrix:
        return m

    applied: list[dict[str, Any]] = []

    async def fake_apply(_matrix: FleetMatrix, plan: Any) -> list[str]:
        applied.append({"staged": dict(plan.staged), "meta": plan.new_folders})
        return ["CREATE notes on hub"]

    monkeypatch.setattr(cli, "poll_fleet", fake_poll)
    monkeypatch.setattr(cli, "apply_plan", fake_apply)
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/bin/rsync")

    copied: list[tuple[Path, Path]] = []

    def fake_rsync(src: Path, dst: Path) -> None:
        copied.append((src, dst))

    monkeypatch.setattr(cli, "_run_seed_rsync", fake_rsync)

    rc = cli.main(
        [
            "-c",
            str(cfg_file),
            "add",
            "notes",
            "--label",
            "Notes",
            "--nodes",
            "workstation",
            "--seed-from",
            str(src_dir),
            "--seed-node",
            "hub",
            "--yes",
        ]
    )
    assert rc == 0
    assert copied == [(src_dir, hub_sync / "Notes")]
    assert len(applied) == 1
    assert applied[0]["staged"] == {("notes", "hub"): "sendreceive", ("notes", "workstation"): "sendreceive"}


def test_render_snapshot_uses_display_name() -> None:
    from syncfleet_tui.cli import render_snapshot

    m = _make_matrix()
    m.config.nodes[1].display_name = "ws"
    m.config.nodes[2].display_name = "tab"
    snap = render_snapshot(m)
    assert "ws[ON]" in snap
    assert "tab[MOB]" in snap
    assert "workstation[ON]" not in snap


def test_paused_cell_render() -> None:
    from syncfleet_tui.model import CellState

    c = CellState(folder_id="pilot", node_name="hub", mode="sendreceive", state="idle", paused=True)
    assert c.render() == "[RW] paus"
    assert c.render("off") == "[  ]* drop"
