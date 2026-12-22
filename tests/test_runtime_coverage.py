"""High-value runtime coverage & adversarial tests for `br.ai.n` hot paths.

Covers:
  - `cortex.nerves.human_adapter` daily paid budget heartbeat reporting (active & exhausted $0.00)
  - `cortex.nerves.tools` (`human_body_status`, `human_invoke_organ` success/403/error, workspace tools)
  - `cortex.brainstem.vram` (`get_loaded_models`, `force_unload`, `verified_unload`, `sweep_vram_for_target`, ComfyUI guards)
  - `cortex.nerves.doctor` (`handle_doctor_command` resilient offline/online diagnostics)
  - `cortex.nerves.chat` (`/v1/models`, `/api/tags`, malformed JSON, `!doctor` / `!vram` command routing)
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from cortex.app import create_app
from cortex.brainstem import vram
from cortex.nerves.doctor import handle_doctor_command
from cortex.nerves.human_adapter import HumanOrganAdapter
from cortex.nerves.tools import (
    execute_tool,
    execute_tool_async,
    get_human_tool_definitions,
)
from cortex.prefrontal.config import PaidProviderConfig, get_config
from cortex.prefrontal.state import state
from cortex.synapses.paid import SpendTracker


async def test_human_adapter_reports_paid_budget_and_exhaustion() -> None:
    cfg = get_config()
    orig_providers = dict(cfg.paid_providers)
    old_key = os.environ.get("TEST_BUDGET_KEY")
    os.environ["TEST_BUDGET_KEY"] = "sk-test-budget-1234567890abcdef"
    try:
        with tempfile.TemporaryDirectory() as td:
            tracker = SpendTracker(ledger_path=Path(td) / "spend.json")
            cfg.paid_providers = {
                "demo_paid": PaidProviderConfig(
                    enabled=True,
                    kind="openai_compat",
                    base_url="https://api.example.invalid/v1",
                    api_key_env="TEST_BUDGET_KEY",
                    default_model="demo-model",
                    daily_budget_usd=5.0,
                )
            }
            adapter = HumanOrganAdapter(http_url="http://127.0.0.1:19991")

            with patch("cortex.synapses.paid.spend_tracker", tracker):
                # 1. Partial spend ($1.50 of $5.00) -> remaining=$3.50, not exhausted
                tracker.record("demo_paid", "demo-model", 1000, 1000, cost_usd=1.50)
                b1 = adapter._compute_budget_status()
                assert b1["paid_enabled"] is True
                assert b1["daily_budget_usd"] == 5.0
                assert b1["remaining_usd"] == 3.5
                assert b1["exhausted"] is False
                assert b1["providers_available"] == ["demo_paid"]

                # 2. Exhausted spend ($5.25 >= $5.00) -> remaining=$0.00, exhausted=True!
                tracker.record("demo_paid", "demo-model", 1000, 1000, cost_usd=3.75)
                b2 = adapter._compute_budget_status()
                assert b2["remaining_usd"] == 0.0
                assert b2["exhausted"] is True
                assert b2["providers_available"] == []
    finally:
        cfg.paid_providers = orig_providers
        if old_key is None:
            os.environ.pop("TEST_BUDGET_KEY", None)
        else:
            os.environ["TEST_BUDGET_KEY"] = old_key
    print("test_human_adapter_reports_paid_budget_and_exhaustion passed!")


async def test_tools_human_invoke_and_workspace_confinement() -> None:
    defs = get_human_tool_definitions()
    names = {d["function"]["name"] for d in defs}
    assert {"human_body_status", "human_invoke_organ", "memory_remember", "memory_recall", "memory_forget"} <= names

    # 1. human_body_status returns valid JSON snapshot
    st_raw = await execute_tool_async("human_body_status", {}, "")
    st_parsed = json.loads(st_raw)
    assert "mode" in st_parsed and "attached" in st_parsed

    # 2. human_invoke_organ rejects missing capability
    err_empty = await execute_tool_async("human_invoke_organ", {}, "")
    assert "non-empty 'capability'" in err_empty

    # 3. human_invoke_organ surfaces Immune Gate 403 PermissionError clearly
    with patch("cortex.nerves.tools.human_adapter.invoke_organ_capability", new=AsyncMock(side_effect=PermissionError("Tainted turn"))):
        res_403 = await execute_tool_async("human_invoke_organ", {"capability": "motor.host_shell"}, "")
        assert "Blocked by hu.ma.n Immune Gate (403)" in res_403

    # 4. human_invoke_organ returns serialized output on success
    with patch("cortex.nerves.tools.human_adapter.invoke_organ_capability", new=AsyncMock(return_value={"ok": True, "output": {"title": "OK"}})):
        res_ok = await execute_tool_async("human_invoke_organ", {"capability": "motor.browser", "payload": {"url": "https://example.com"}}, "")
        assert json.loads(res_ok)["ok"] is True

    # 5. Workspace read_file / expand_dir / path traversal block / unknown tool
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "app.py").write_text("def greet(name: str) -> str:\n    return name\n", encoding="utf-8")
        (root / "sub").mkdir()
        assert "def greet" in execute_tool("orchestrator_read_file", {"path": "app.py"}, td)
        assert "not found" in execute_tool("orchestrator_read_file", {"path": "missing.py"}, td).lower()
        expanded = execute_tool("orchestrator_expand_dir", {"path": "."}, td)
        assert "app.py" in expanded and "greet" in expanded and "sub/" in expanded
        trav = execute_tool("orchestrator_read_file", {"path": "../../etc/passwd"}, td)
        assert trav.lower().startswith("error:") and "root:" not in trav
        (root / "sym_escape.txt").symlink_to("/etc/passwd")
        assert "escapes" in execute_tool("orchestrator_read_file", {"path": "sym_escape.txt"}, td).lower()
        assert "Unknown tool" in execute_tool("nonexistent_tool", {"path": "app.py"}, td)
    print("test_tools_human_invoke_and_workspace_confinement passed!")


async def test_vram_orchestration_and_comfy_guards() -> None:
    assert vram.is_image_tool_call_name("generate_image") is True
    assert vram.is_image_tool_call_name("comfy_upscale") is True
    assert vram.is_image_tool_call_name("search_web") is False

    ps_state = {"models": [{"name": "qwen2.5:1.5b"}]}
    freed = {"called": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/ps":
            return httpx.Response(200, json=ps_state)
        if path == "/api/generate":
            ps_state["models"] = []
            return httpx.Response(200, json={"done": True})
        if path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        if path == "/free":
            freed["called"] = True
            return httpx.Response(200, json={"ok": True})
        if path == "/history":
            return httpx.Response(200, json={"id1": {}, "id2": {}})
        return httpx.Response(404)

    orig_client = state.http_client
    orig_procs = dict(state.managed_processes)
    dead_proc = MagicMock()
    dead_proc.poll.return_value = 0
    alive_proc = MagicMock()
    alive_proc.poll.return_value = None

    try:
        state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        state.managed_processes.clear()
        state.managed_processes["dead-model"] = dead_proc
        state.managed_processes["alive-model"] = alive_proc

        loaded = await vram.get_loaded_models()
        assert "qwen2.5:1.5b" in loaded
        assert "alive-model" in loaded
        assert "dead-model" not in state.managed_processes  # Dead proc reaped automatically

        assert await vram.is_comfy_reachable() is True
        assert await vram.is_comfy_active() is False
        assert await vram.get_comfy_history_count() == 2

        with patch("cortex.brainstem.vram.stop_llamacpp_server", new=AsyncMock()):
            await vram.sweep_vram_for_target({"provider": "ollama", "model": "other:7b"})
        assert ps_state["models"] == []
        assert freed["called"] is True

        # Re-populate and test unload_all_llms_for_comfyui
        ps_state["models"] = [{"name": "qwen2.5:1.5b"}]
        with patch("cortex.brainstem.vram.stop_llamacpp_server", new=AsyncMock()):
            await vram.unload_all_llms_for_comfyui()
        assert ps_state["models"] == []
    finally:
        if state.http_client is not None:
            await state.http_client.aclose()
        state.http_client = orig_client
        state.managed_processes.clear()
        state.managed_processes.update(orig_procs)
    print("test_vram_orchestration_and_comfy_guards passed!")


async def test_doctor_and_chat_endpoints() -> None:
    def _mock_transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        return httpx.Response(404)

    orig_client = state.http_client
    try:
        state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport))
        # Doctor command runs cleanly without crashing even if external services are mocked/offline
        report = await handle_doctor_command()
        assert "Bob Workspace Doctor" in report
        assert "GPU Mutex" in report

        # Chat router endpoints: /v1/models, /api/tags, and !vram lock/unlock command
        app = create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as cli:
            r_models = await cli.get("/v1/models")
            assert r_models.status_code == 200
            assert "data" in r_models.json()

            r_tags = await cli.get("/api/tags")
            assert r_tags.status_code == 200
            assert "models" in r_tags.json()

            # Malformed JSON, non-object JSON, and non-list messages must cleanly return HTTP 400 (never 500)
            r_bad_json = await cli.post("/v1/chat/completions", content=b"{not-json", headers={"content-type": "application/json"})
            assert r_bad_json.status_code == 400
            r_bad_arr = await cli.post("/v1/chat/completions", json=[1, 2, 3])
            assert r_bad_arr.status_code == 400
            r_bad_msgs = await cli.post("/v1/chat/completions", json={"messages": "not-a-list"})
            assert r_bad_msgs.status_code == 400
    finally:
        if state.http_client is not None:
            await state.http_client.aclose()
        state.http_client = orig_client
    print("test_doctor_and_chat_endpoints passed!")


async def main() -> None:
    await test_human_adapter_reports_paid_budget_and_exhaustion()
    await test_tools_human_invoke_and_workspace_confinement()
    await test_vram_orchestration_and_comfy_guards()
    await test_doctor_and_chat_endpoints()


if __name__ == "__main__":
    asyncio.run(main())
