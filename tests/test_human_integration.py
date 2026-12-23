"""Isolated tests for `br.ai.n` <-> `hu.ma.n` zero-config Organ Protocol integration.

Runs completely isolated (temp paths, in-memory ASGI app, zero GPU/network calls,
zero modification of real `brain.toml` or `.env`).
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException

from cortex.app import create_app
from cortex.nerves.human_adapter import HumanOrganAdapter
from cortex.prefrontal.config import (
    BrainConfig,
    get_config,
    invalidate_config_cache,
    save_config,
)
from cortex.thalamus.policy import resolve_route


def _build_mock_human_body_app(resource_profile: str = "shared_work") -> tuple[FastAPI, dict]:
    """Minimal isolated ASGI implementation of the `hu.ma.n` Body Coordinator contract."""
    store: dict = {
        "organs": {},
        "heartbeats": 0,
        "resource_profile": resource_profile,
        "restart_once": False,
    }
    body_app = FastAPI()

    @body_app.post("/v1/organs/attach")
    async def attach(manifest: dict):
        store["organs"][manifest["organ_id"]] = manifest
        return {"status": "attached", "organ_id": manifest["organ_id"]}

    @body_app.post("/v1/organs/heartbeat")
    async def heartbeat(payload: dict):
        if store["restart_once"]:
            store["restart_once"] = False
            store["organs"].clear()
            raise HTTPException(status_code=404, detail="Body restarted")
        if payload["organ_id"] not in store["organs"]:
            raise HTTPException(status_code=404, detail="Not attached")
        store["heartbeats"] += 1
        return {"status": "ok"}

    @body_app.post("/v1/organs/{organ_id}/detach")
    async def detach(organ_id: str):
        store["organs"].pop(organ_id, None)
        return {"status": "detached"}

    @body_app.get("/v1/proprioception")
    async def proprioception(format: str = "json"):
        attached_ids = list(store["organs"].keys())
        if format == "prompt":
            from fastapi.responses import PlainTextResponse

            return PlainTextResponse(
                f"[hu.ma.n SELF-STATE]\n"
                f"host=desktop-primary | display=wayland | profile={store['resource_profile']}\n"
                f"attached_organs: {', '.join(attached_ids) or 'none'}\n"
                f"installable_organs: vi.si.on, h.an.ds, vo.ic.e\n"
                f"[/hu.ma.n SELF-STATE]"
            )
        return {
            "body_name": "hu.ma.n",
            "resource_profile": store["resource_profile"],
            "display_mode": "wayland",
            "attached_organs": [{"organ_id": oid, "organ_type": "brain"} for oid in attached_ids],
            "active_capabilities": ["cognition.chat", "cognition.plan", "cognition.build", "memory.kb"],
            "missing_capabilities": ["audio.speak", "motor.browser"],
            "installable_organs": {"vi.si.on": "HUD & eyes", "h.an.ds": "Motor", "vo.ic.e": "Audio"},
        }

    return body_app, store


async def _test_standalone_mode_has_zero_side_effects() -> None:
    adapter = HumanOrganAdapter(http_url="http://127.0.0.1:19997", bus_token="")
    attached = await adapter.try_attach()
    assert attached is False
    assert adapter.mode == "standalone"
    assert adapter.current_resource_profile() is None
    assert adapter.get_proprioception_prompt() == ""

    msgs = [{"role": "user", "content": "hello"}]
    assert adapter.inject_proprioception(msgs) == msgs
    print("test_standalone_mode_has_zero_side_effects passed!")


async def _test_zero_config_attach_proprioception_reattach_and_control_route() -> None:
    body_app, store = _build_mock_human_body_app(resource_profile="shared_work")
    adapter = HumanOrganAdapter(asgi_app=body_app, bus_token="isolated-test-token")

    # 1. Auto-attach & manifest verification
    assert await adapter.try_attach() is True
    assert adapter.mode == "attached"
    assert len(store["organs"]) == 1
    manifest = next(iter(store["organs"].values()))
    cap_names = {c["name"] for c in manifest["capabilities"]}
    assert {"cognition.chat", "cognition.plan", "cognition.build", "memory.kb"}.issubset(cap_names)

    # 2. Proprioception cached & injected cleanly without duplication
    assert adapter.current_resource_profile() == "shared_work"
    assert "[hu.ma.n SELF-STATE]" in adapter.get_proprioception_prompt()
    msgs = [{"role": "user", "content": "Can you speak out loud?"}]
    injected = adapter.inject_proprioception(msgs)
    assert injected[0]["role"] == "system"
    assert "[hu.ma.n SELF-STATE]" in injected[0]["content"]
    assert "vo.ic.e" in injected[0]["content"]
    # Second injection is a clean no-op
    assert adapter.inject_proprioception(injected) == injected

    # 3. Heartbeat & transparent re-attach after Body restart (404 -> re-attach)
    assert await adapter.send_heartbeat() is True
    assert store["heartbeats"] == 1
    store["restart_once"] = True
    assert await adapter.send_heartbeat() is True
    assert adapter.mode == "attached"
    assert len(store["organs"]) == 1

    # 4. Control API `/api/v1/control/body` reports live state
    app = create_app()
    with patch("cortex.nerves.control.host.human_adapter", adapter):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.get("/api/v1/control/body")
            assert resp.status_code == 200
            data = resp.json()
            assert data["attached"] is True
            assert data["resource_profile"] == "shared_work"

    # 5. Clean detach drops back to standalone and clears cached profile
    await adapter.detach(reason="test_done")
    assert adapter.mode == "standalone"
    assert adapter.current_resource_profile() is None
    assert adapter.get_proprioception_prompt() == ""
    print("test_zero_config_attach_proprioception_reattach_and_control_route passed!")


def _test_resource_profile_dynamic_model_scaling() -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg_path = Path(td) / "brain.toml"
        cfg = BrainConfig()
        cfg.routing.policies.chat_general = "local_only"
        cfg.routing.policies.chat_coding = "auto_escalate"
        cfg.paid_providers["openai"].enabled = True
        cfg.paid_providers["openai"].default_model = "gpt-5.4"
        cfg.routing.default_paid_provider = "openai"
        save_config(cfg, config_path=cfg_path)

        invalidate_config_cache()
        try:
            with patch.dict(
                os.environ,
                {"BRAIN_CONFIG_PATH": str(cfg_path), "OPENAI_API_KEY": "sk-test-isolated-key"},
            ):
                get_config(config_path=cfg_path)
                # Dedicated -> normal local policy
                d_ded = resolve_route("chat_general", resource_profile="dedicated")
                assert d_ded.target == "local"
                assert d_ded.reason == "policy=local_only"

                # Shared-Work -> local_only steps down to lightweight router_model; auto_escalate offloads to paid!
                d_sw_gen = resolve_route("chat_general", resource_profile="shared_work")
                assert d_sw_gen.target == "local"
                assert d_sw_gen.model == cfg.models.router_model
                assert "shared_work" in d_sw_gen.reason

                d_sw_code = resolve_route("chat_coding", resource_profile="shared_work")
                assert d_sw_code.target == "paid"
                assert d_sw_code.provider_name == "openai"
                assert "shared_work" in d_sw_code.reason

                # Cloud-Only -> even local_only shifts to paid provider to leave local GPU 100% untouched
                d_cloud = resolve_route("chat_general", resource_profile="cloud_only")
                assert d_cloud.target == "paid"
                assert d_cloud.provider_name == "openai"
                assert d_cloud.reason == "resource_profile=cloud_only"
        finally:
            invalidate_config_cache()
    print("test_resource_profile_dynamic_model_scaling passed!")


async def _test_typed_heart_and_reflection_tool_schemas() -> None:
    from cortex.hippocampus.kb_store import KBStore
    from cortex.hippocampus.memory import MemoryStore
    from cortex.nerves.tools import execute_tool_async, get_human_tool_definitions

    defs = {d["function"]["name"]: d["function"] for d in get_human_tool_definitions()}
    assert {"human_schedule_task", "human_watch_target", "human_reflection", "human_invoke_organ"} <= set(defs)

    captured: list[tuple[str, dict]] = []

    async def _fake_invoke(capability: str, payload: dict | None = None, **kwargs: object) -> dict:
        captured.append((capability, dict(payload or {})))
        return {"ok": True, "capability": capability, "payload": payload}

    with tempfile.TemporaryDirectory() as td:
        iso_mem = MemoryStore(store=KBStore(kb_dir=Path(td) / "kb"))
        with (
            patch("cortex.nerves.tools.human_adapter.invoke_organ_capability", side_effect=_fake_invoke),
            patch("cortex.nerves.tools.memory_store", iso_mem),
        ):
            out_sched = await execute_tool_async(
                "human_schedule_task",
                {
                    "op": "add",
                    "name": "nightly-reflect",
                    "cron_expr": "0 3 * * *",
                    "action": "invoke_capability",
                    "action_capability": "system.reflect",
                },
                "",
            )
            assert '"ok": true' in out_sched.lower()
            assert captured[-1][0] == "heart.schedule"
            assert captured[-1][1]["job"]["action_capability"] == "system.reflect"

            out_watch = await execute_tool_async(
                "human_watch_target",
                {
                    "op": "add",
                    "name": "spot-price",
                    "kind": "json_watch",
                    "target": "https://api.example.test/spot.json",
                    "json_path": "market.eur_mwh",
                    "max_value": 5.0,
                },
                "",
            )
            assert '"ok": true' in out_watch.lower()
            assert captured[-1][0] == "heart.watch"
            assert captured[-1][1]["job"]["kind"] == "json_watch"
            assert captured[-1][1]["job"]["max_value"] == 5.0

            out_refl = await execute_tool_async("human_reflection", {"op": "run_now"}, "")
            assert '"ok": true' in out_refl.lower()
            assert captured[-1][0] == "system.reflect"

            # Round 9: NaN/Inf/negative price must be rejected cleanly before RPC
            out_nan = await execute_tool_async(
                "human_watch_target",
                {"op": "add", "name": "nan-test", "kind": "json_watch", "target": "https://example.test/x", "max_value": float("nan")},
                "",
            )
            assert "error:" in out_nan.lower()
            out_neg = await execute_tool_async(
                "human_watch_target",
                {"op": "add", "name": "neg-test", "kind": "web_watch", "target": "https://example.test/x", "max_price": -5},
                "",
            )
            assert "error:" in out_neg.lower()
    print("test_typed_heart_and_reflection_tool_schemas passed!")


async def _run_all() -> None:
    await _test_standalone_mode_has_zero_side_effects()
    await _test_zero_config_attach_proprioception_reattach_and_control_route()
    _test_resource_profile_dynamic_model_scaling()
    await _test_typed_heart_and_reflection_tool_schemas()


if __name__ == "__main__":
    asyncio.run(_run_all())
