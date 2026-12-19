"""Phase 1 tests: host GUI/shutdown guards, hardware/GGUF scanner, Control Plane & Pi SSH fallback."""

from __future__ import annotations

import asyncio
import struct
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import orchestrator
import router
from cortex.brainstem import host
from cortex.prefrontal.scanner import (
    format_scan_markdown,
    parse_gguf_metadata,
    recommend_context_budgets,
)
from cortex.prefrontal.state import state


def _write_synthetic_gguf(path: Path) -> None:
    """Create a minimal valid GGUF v3 file with hybrid recurrent/full-attention metadata & tensors."""
    def pack_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    kv_entries: list[bytes] = []

    def add_str(k: str, v: str):
        kv_entries.append(pack_str(k) + struct.pack("<I", 8) + pack_str(v))

    def add_u32(k: str, v: int):
        kv_entries.append(pack_str(k) + struct.pack("<I", 4) + struct.pack("<I", v))

    def add_bool_array(k: str, vals: list[bool]):
        body = b"".join(struct.pack("<?", v) for v in vals)
        kv_entries.append(pack_str(k) + struct.pack("<I", 9) + struct.pack("<IQ", 7, len(vals)) + body)

    add_str("general.architecture", "qwen4exp")
    add_u32("qwen4exp.block_count", 8)
    add_u32("qwen4exp.context_length", 262144)
    add_u32("qwen4exp.attention.head_count", 16)
    add_u32("qwen4exp.attention.head_count_kv", 2)
    add_u32("qwen4exp.attention.key_length", 256)
    add_u32("qwen4exp.attention.value_length", 256)
    add_bool_array("qwen4exp.attention.recurrent_layers", [True, True, True, False, True, True, True, False])

    # Two tensors: 1 GPU weight tensor (F16: 1024 * 1024 * 2 bytes = 2 MiB) + 1 CPU engram tensor (4 MiB)
    tensors = [
        pack_str("blk.0.attn_q.weight") + struct.pack("<IQQIQ", 2, 1024, 1024, 1, 0),
        pack_str("per_layer_token_embd.weight") + struct.pack("<IQQIQ", 2, 2048, 1024, 1, 2097152),
    ]

    header = struct.pack("<4sIQQ", b"GGUF", 3, len(tensors), len(kv_entries))
    path.write_bytes(header + b"".join(kv_entries) + b"".join(tensors))


def test_gguf_scanner_metadata_and_recommendations():
    with tempfile.TemporaryDirectory() as tmpdir:
        gguf_path = Path(tmpdir) / "test-model.gguf"
        _write_synthetic_gguf(gguf_path)

        info = parse_gguf_metadata(gguf_path, extra_args=["-ot", "per_layer_token_embd=CPU", "--spec-type", "draft-mtp"])
        assert info["architecture"] == "qwen4exp"
        assert info["full_attention_layers"] == 2
        assert info["recurrent_layers"] == 6
        assert info["gpu_weights_mb"] == 2
        assert info["cpu_offloaded_mb"] == 4
        assert info["uses_mtp"] is True
        assert info["kv_mib_per_1k_tokens"]["q8_0"] > info["kv_mib_per_1k_tokens"]["q4_0"]

        # Simulate a realistic 19.5 GiB GPU weight model on a 24 GiB card
        sim_info = dict(info, gpu_weights_mb=19555, kv_mib_per_1k_tokens={"q8_0": 15.94, "q4_0": 8.44, "f16": 30.0})
        recs = recommend_context_budgets(sim_info, vram_total_mb=24564)
        assert recs["headless"]["recommended_ctx"]["q8_0"] > recs["desktop_gui"]["recommended_ctx"]["q8_0"]
        assert recs["headless"]["recommended_ctx"]["q4_0"] > recs["headless"]["recommended_ctx"]["q8_0"]

        md = format_scan_markdown({
            "gpu": {"name": "RTX 4090", "vram_used_mb": 1200, "vram_total_mb": 24564, "vram_free_mb": 23364, "temperature_c": 38},
            "gui": {"mode": "headless", "gui_running": False},
            "ram": {"ram_total_mb": 32000, "ram_available_mb": 28000},
            "models": [{"name": "TestModel", "current_ctx_size": 102400, "gguf": sim_info, "recommendations": recs}],
        })
        assert "RTX 4090" in md and "TestModel" in md
    print("test_gguf_scanner_metadata_and_recommendations passed!")


async def test_host_gui_session_guard_and_start():
    # Active graphical user session blocks stop_gui(force=False)
    active_status = {
        "service": "gdm3",
        "gui_running": True,
        "mode": "desktop_session",
        "active_user_sessions": [{"Name": "mv", "Type": "wayland", "Class": "user"}],
    }
    with patch.object(host, "get_gui_status", AsyncMock(return_value=active_status)):
        res = await host.stop_gui(force=False)
        assert res["ok"] is False
        assert res["blocked_by_user_session"] is True

    # Greeter-only allows stop_gui(force=False)
    greeter_status = {
        "service": "gdm3",
        "gui_running": True,
        "mode": "greeter_only",
        "active_user_sessions": [],
    }
    with (
        patch.object(host, "get_gui_status", AsyncMock(return_value=greeter_status)),
        patch.object(host, "_run_cmd", AsyncMock(return_value=(0, "", ""))) as mock_run,
    ):
        res = await host.stop_gui(force=False)
        assert res["ok"] is True
        assert res["mode"] == "headless"
        mock_run.assert_awaited_once_with("sudo", "-n", "/usr/bin/systemctl", "stop", "gdm3", timeout=20.0)

    # Headless -> start_gui() calls systemctl start gdm3
    headless_status = {"service": "gdm3", "gui_running": False, "mode": "headless", "active_user_sessions": []}
    with (
        patch.object(host, "get_gui_status", AsyncMock(return_value=headless_status)),
        patch.object(host, "_run_cmd", AsyncMock(return_value=(0, "", ""))) as mock_run,
    ):
        res = await host.start_gui()
        assert res["ok"] is True
        mock_run.assert_awaited_once_with("sudo", "-n", "/usr/bin/systemctl", "start", "gdm3", timeout=20.0)

    print("test_host_gui_session_guard_and_start passed!")


async def test_host_shutdown_safety_guards():
    # Blocked when pipeline is active
    res = await host.shutdown_host(force=False, pipeline_active=True)
    assert res["ok"] is False
    assert res["blocked"] is True
    assert res["reason"] == "build_pipeline_active"

    # Blocked when gpu_lock is held
    await state.gpu_lock.acquire()
    try:
        res2 = await host.shutdown_host(force=False, pipeline_active=False)
        assert res2["ok"] is False
        assert res2["reason"] == "gpu_busy"
    finally:
        state.gpu_lock.release()

    # Blocked cleanly when sudoers poweroff isn't permitted
    with patch.object(host, "_run_cmd", AsyncMock(return_value=(1, "", "password required"))):
        res3 = await host.shutdown_host(force=False, pipeline_active=False)
        assert res3["ok"] is False
        assert "sudoers" in res3["hint"]

    print("test_host_shutdown_safety_guards passed!")


async def test_router_host_commands_and_ssh_fallback():
    for cmd in ("!screen on", "!screen off", "!gui on", "!shutdown", "!scan"):
        assert router._classify_request([{"role": "user", "content": cmd}]) == "desktop"

    # Verify _kill_desktop_gui falls back to SSH when waker fails
    orig_kill = router.KILL_GUI_ON_WAKE
    orig_user = router.DESKTOP_SSH_USER
    orig_host = router.DESKTOP_SSH_HOST
    orig_tok = router.WAKER_TOKEN
    try:
        router.KILL_GUI_ON_WAKE = True
        router.DESKTOP_SSH_USER = "mv"
        router.DESKTOP_SSH_HOST = "100.65.86.116"
        router.WAKER_TOKEN = ""

        fake_proc = MagicMock()
        fake_proc.returncode = 0
        fake_proc.communicate = AsyncMock(return_value=(b"", b""))
        with patch.object(router.asyncio, "create_subprocess_exec", AsyncMock(return_value=fake_proc)) as mock_exec:
            await router._kill_desktop_gui()
            mock_exec.assert_awaited_once()
            argv = mock_exec.call_args.args
            assert argv[0] == "ssh"
            assert "mv@100.65.86.116" in argv
            assert "systemctl stop gdm3" in argv[-1]
    finally:
        router.KILL_GUI_ON_WAKE = orig_kill
        router.DESKTOP_SSH_USER = orig_user
        router.DESKTOP_SSH_HOST = orig_host
        router.WAKER_TOKEN = orig_tok

    # Verify all Phase 1 Control Plane routes are mounted
    paths = set(orchestrator.app.openapi()["paths"].keys())
    for expected in (
        "/api/v1/control/events",
        "/api/v1/control/host/gui",
        "/api/v1/control/host/gui/start",
        "/api/v1/control/host/gui/stop",
        "/api/v1/control/host/shutdown",
        "/api/v1/control/hardware/scan",
    ):
        assert expected in paths, f"Missing Phase 1 route: {expected}"

    print("test_router_host_commands_and_ssh_fallback passed!")


async def main():
    test_gguf_scanner_metadata_and_recommendations()
    await test_host_gui_session_guard_and_start()
    await test_host_shutdown_safety_guards()
    await test_router_host_commands_and_ssh_fallback()


if __name__ == "__main__":
    asyncio.run(main())
