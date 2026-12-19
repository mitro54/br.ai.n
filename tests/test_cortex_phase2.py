"""Phase 2 tests: paid provider adapters, budget guard, routing policy matrix, and auto-escalation."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import orchestrator
import router
from cortex.prefrontal.config import BrainConfig, invalidate_config_cache, save_config
from cortex.synapses import catalog, paid
from cortex.synapses.registry import resolve_dropdown_model
from cortex.thalamus.escalation import escalate_blocker, should_escalate
from cortex.thalamus.policy import (
    format_routing_markdown,
    resolve_route,
    update_routing_settings,
)


async def test_paid_adapters_openai_compat_and_anthropic_plus_budget():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "brain.toml"
        spend_path = Path(tmpdir) / "spend.json"

        cfg = BrainConfig()
        cfg.paid_providers["deepseek"].enabled = True
        cfg.paid_providers["deepseek"].default_model = "deepseek-flash"
        cfg.paid_providers["deepseek"].daily_budget_usd = 0.05
        cfg.paid_providers["anthropic"].enabled = True
        cfg.paid_providers["anthropic"].default_model = "claude-sonnet-5-5"
        cfg.paid_providers["anthropic"].daily_budget_usd = 5.0
        cfg.paid_providers["openai"].default_model = "gpt-6.2-sol"
        save_config(cfg, config_path=cfg_path)

        tracker = paid.SpendTracker(ledger_path=spend_path)

        orig_cfg_env = os.environ.get("BRAIN_CONFIG_PATH")
        orig_cache_env = os.environ.get("BRAIN_PAID_CATALOG_CACHE")
        orig_ds = os.environ.get("DEEPSEEK_API_KEY")
        orig_anth = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["BRAIN_CONFIG_PATH"] = str(cfg_path)
        os.environ["BRAIN_PAID_CATALOG_CACHE"] = str(Path(tmpdir) / "catalog.json")
        os.environ["DEEPSEEK_API_KEY"] = "sk-fake-deepseek-key-1234567890"
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-fake-key-1234567890abcdef"
        invalidate_config_cache()

        try:
            # 1. DeepSeek (OpenAI-compatible Chinese provider)
            ds_resp = MagicMock(status_code=200)
            ds_resp.json.return_value = {
                "id": "chatcmpl-ds",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "DeepSeek fix"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            }
            mock_client = MagicMock()
            mock_client.post = AsyncMock(return_value=ds_resp)
            orchestrator.http_client = mock_client

            out = await paid.call_paid_chat(
                "deepseek",
                [{"role": "user", "content": "Solve this"}],
                tracker=tracker,
            )
            assert out["choices"][0]["message"]["content"] == "DeepSeek fix"
            call_kwargs = mock_client.post.call_args.kwargs
            assert call_kwargs["headers"]["Authorization"].startswith("Bearer sk-fake-deepseek")
            assert tracker.get_today_spend_usd("deepseek") > 0

            # 2. Anthropic native translation
            anth_resp = MagicMock(status_code=200)
            anth_resp.json.return_value = {
                "id": "msg_123",
                "content": [{"type": "text", "text": "Anthropic diagnosis"}],
                "usage": {"input_tokens": 200, "output_tokens": 100},
            }
            mock_client.post = AsyncMock(return_value=anth_resp)
            out_a = await paid.call_paid_chat(
                "anthropic",
                [{"role": "system", "content": "Be brief"}, {"role": "user", "content": "Debug"}],
                tracker=tracker,
            )
            assert out_a["choices"][0]["message"]["content"] == "Anthropic diagnosis"
            anth_kwargs = mock_client.post.call_args.kwargs
            assert "x-api-key" in anth_kwargs["headers"]
            assert anth_kwargs["json"]["system"] == "Be brief"

            # 3. OpenAI uses max_completion_tokens (required by GPT-6)
            cfg.paid_providers["openai"].enabled = True
            save_config(cfg, config_path=cfg_path)
            os.environ["OPENAI_API_KEY"] = "sk-fake-openai-key-1234567890"
            invalidate_config_cache()
            try:
                oa_resp = MagicMock(status_code=200)
                oa_resp.json.return_value = {
                    "id": "chatcmpl-oa",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "GPT-6 reply"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                }
                mock_client.post = AsyncMock(return_value=oa_resp)
                out_oa = await paid.call_paid_chat("openai", [{"role": "user", "content": "Hi"}], tracker=tracker)
                assert out_oa["choices"][0]["message"]["content"] == "GPT-6 reply"
                oa_body = mock_client.post.call_args.kwargs["json"]
                assert "max_completion_tokens" in oa_body and "max_tokens" not in oa_body
            finally:
                os.environ.pop("OPENAI_API_KEY", None)
                invalidate_config_cache()

            # 4. Budget cap enforcement
            tracker.record("deepseek", "deepseek-flash", 0, 0, cost_usd=0.06)
            try:
                await paid.call_paid_chat("deepseek", [{"role": "user", "content": "Over budget"}], tracker=tracker)
                raise AssertionError("Expected BudgetExceededError")
            except paid.BudgetExceededError:
                pass
        finally:
            if orig_cfg_env is None:
                os.environ.pop("BRAIN_CONFIG_PATH", None)
            else:
                os.environ["BRAIN_CONFIG_PATH"] = orig_cfg_env
            if orig_cache_env is None:
                os.environ.pop("BRAIN_PAID_CATALOG_CACHE", None)
            else:
                os.environ["BRAIN_PAID_CATALOG_CACHE"] = orig_cache_env
            if orig_ds is None:
                os.environ.pop("DEEPSEEK_API_KEY", None)
            else:
                os.environ["DEEPSEEK_API_KEY"] = orig_ds
            if orig_anth is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = orig_anth
            invalidate_config_cache()
    print("test_paid_adapters_openai_compat_and_anthropic_plus_budget passed!")


async def test_routing_policy_matrix_and_escalation():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "brain.toml"
        spend_path = Path(tmpdir) / "spend.json"

        cfg = BrainConfig()
        save_config(cfg, config_path=cfg_path)

        orig_cfg_env = os.environ.get("BRAIN_CONFIG_PATH")
        orig_or = os.environ.get("OPENROUTER_API_KEY")
        os.environ["BRAIN_CONFIG_PATH"] = str(cfg_path)
        os.environ["OPENROUTER_API_KEY"] = "sk-or-v1-testkey1234567890abcdef"
        invalidate_config_cache()

        try:
            # Update policy matrix via helper
            snap = update_routing_settings(
                {
                    "default_paid_provider": "openrouter",
                    "max_local_retries_before_escalate": 2,
                    "policies": {
                        "chat_general": "local_only",
                        "builder_architect": "paid_only",
                        "builder_unblocker": "auto_escalate",
                    },
                    "paid_providers": {"openrouter": {"enabled": True, "default_model": "anthropic/claude-sonnet-5.5", "daily_budget_usd": 10.0}},
                },
                config_path=cfg_path,
            )
            assert snap["policies"]["builder_architect"] == "paid_only"

            # local_only stays local even when escalated=True
            d_local = resolve_route("chat_general", escalated=True)
            assert d_local.target == "local"

            # paid_only routes to paid automatically
            d_paid = resolve_route("builder_architect")
            assert d_paid.target == "paid"
            assert d_paid.provider_name == "openrouter"

            # should_escalate logic
            esc_no, _ = should_escalate("builder_unblocker", retry_count=1)
            assert esc_no is False
            esc_yes, reason = should_escalate("builder_unblocker", retry_count=2)
            assert esc_yes is True and "retry_threshold" in reason

            # End-to-end escalate_blocker with mocked paid call
            tracker = paid.SpendTracker(ledger_path=spend_path)
            fake_paid = {
                "choices": [{"message": {"content": "1. Root Cause: race condition\n2. Fix: add lock"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 60},
            }
            with patch("cortex.thalamus.escalation.call_paid_chat", AsyncMock(return_value=fake_paid)):
                res = await escalate_blocker(
                    "Tests keep failing intermittently",
                    error_log="AssertionError: lock held",
                    subsystem="builder_unblocker",
                    retry_count=2,
                    tracker=tracker,
                )
                assert res.escalated is True
                assert res.provider == "openrouter"
                assert "Root Cause" in res.guidance

            # Markdown formatter runs cleanly
            md = format_routing_markdown()
            assert "builder_architect" in md and "openrouter" in md
        finally:
            if orig_cfg_env is None:
                os.environ.pop("BRAIN_CONFIG_PATH", None)
            else:
                os.environ["BRAIN_CONFIG_PATH"] = orig_cfg_env
            if orig_or is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = orig_or
            invalidate_config_cache()
    print("test_routing_policy_matrix_and_escalation passed!")


async def test_dropdown_paid_resolution_and_routes():
    resolved = await resolve_dropdown_model("Paid: openrouter/anthropic/claude-sonnet-4")
    assert resolved["provider"] == "paid"
    assert resolved["paid_provider"] == "openrouter"
    assert resolved["model"] == "anthropic/claude-sonnet-4"

    for cmd in ("!paid solve this", "!escalate stuck", "!routing"):
        assert router._classify_request([{"role": "user", "content": cmd}]) == "desktop"

    paths = set(orchestrator.app.openapi()["paths"].keys())
    for expected in (
        "/api/v1/control/routing",
        "/api/v1/control/spend",
        "/api/v1/control/escalate",
        "/api/v1/control/providers/{provider_name}/models",
    ):
        assert expected in paths, f"Missing Phase 2 route: {expected}"
    print("test_dropdown_paid_resolution_and_routes passed!")


async def test_subsystem_model_overrides_and_live_catalog():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "brain.toml"
        cfg = BrainConfig()
        save_config(cfg, config_path=cfg_path)

        orig_cfg_env = os.environ.get("BRAIN_CONFIG_PATH")
        orig_cache_env = os.environ.get("BRAIN_PAID_CATALOG_CACHE")
        orig_disable_env = os.environ.get("BRAIN_DISABLE_REMOTE_CATALOG")
        orig_anth = os.environ.get("ANTHROPIC_API_KEY")
        orig_oa = os.environ.get("OPENAI_API_KEY")
        os.environ["BRAIN_CONFIG_PATH"] = str(cfg_path)
        os.environ["BRAIN_PAID_CATALOG_CACHE"] = str(Path(tmpdir) / "catalog.json")
        os.environ["BRAIN_DISABLE_REMOTE_CATALOG"] = "1"
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-testkey1234567890abcdef"
        os.environ.pop("OPENAI_API_KEY", None)
        invalidate_config_cache()

        try:
            snap = update_routing_settings(
                {
                    "policies": {
                        "builder_architect": "paid_only",
                        "chat_coding": "local_only",
                    },
                    "subsystem_models": {
                        "builder_architect": {
                            "paid_provider": "anthropic",
                            "paid_model": "claude-opus-5-5",
                        },
                        "chat_coding": {
                            "local_model": "Qwen4-35B (llama.cpp)",
                        },
                    },
                    "paid_providers": {
                        "anthropic": {"enabled": True, "default_model": "claude-sonnet-5-5"},
                    },
                },
                config_path=cfg_path,
            )
            assert snap["subsystem_models"]["builder_architect"]["paid_model"] == "claude-opus-5-5"
            assert snap["subsystem_models"]["chat_coding"]["local_model"] == "Qwen4-35B (llama.cpp)"

            d_arch = resolve_route("builder_architect")
            assert d_arch.target == "paid"
            assert d_arch.provider_name == "anthropic"
            assert d_arch.model == "claude-opus-5-5"

            d_code = resolve_route("chat_coding")
            assert d_code.target == "local"
            assert d_code.model == "Qwen4-35B (llama.cpp)"

            # Dynamic models.dev registry sync (no API key needed, zero hardcoded models!)
            fake_models_dev = {
                "openai": {
                    "models": {
                        "gpt-6.3-astra": {"id": "gpt-6.3-astra", "release_date": "2026-11-15", "cost": {"input": 5.0, "output": 20.0}},
                        "gpt-6.2-sol": {"id": "gpt-6.2-sol", "release_date": "2026-09-01", "cost": {"input": 2.0, "output": 8.0}},
                        "text-embedding-3-small": {"id": "text-embedding-3-small", "release_date": "2024-01-25"},
                    }
                }
            }
            dev_res = await catalog.refresh_provider_catalog("openai", models_dev_payload=fake_models_dev, force=True)
            assert dev_res["source"] == "models_dev"
            assert dev_res["models"] == ["gpt-6.3-astra", "gpt-6.2-sol"]
            assert catalog.lookup_dynamic_pricing("gpt-6.3-astra", provider_name="openai") == (5.0, 20.0)
            assert paid.estimate_cost_usd("gpt-6.3-astra", 1_000_000, 1_000_000, provider_name="openai") == 25.0

            # Auto-default picks newest model from dynamic catalog when brain.toml default_model == ""
            cfg_now = BrainConfig()
            assert paid.get_effective_default_model("openai", cfg_now.paid_providers["openai"]) == "gpt-6.3-astra"

            # Live API parsing when key is present (Anthropic + Gemini models/ prefix + OpenRouter :batch filter)
            live_resp = MagicMock(status_code=200)
            live_resp.json.return_value = {
                "data": [{"id": "claude-opus-5-5"}, {"id": "claude-sonnet-5-5"}]
            }
            mock_client = MagicMock()
            mock_client.get = AsyncMock(return_value=live_resp)
            orchestrator.http_client = mock_client

            live_res = await paid.fetch_provider_models("anthropic")
            assert live_res["source"] == "live_api"
            assert "claude-opus-5-5" in live_res["models"]

            # Verify Gemini prefix normalization and OpenRouter :batch filtering
            gem_ids = paid._normalize_live_model_ids(
                "gemini",
                "gemini",
                [{"id": "models/gemini-4-hydrogen"}, {"id": "models/text-embedding-004"}],
            )
            assert gem_ids == ["gemini-4-hydrogen"]

            or_ids = paid._normalize_live_model_ids(
                "openrouter",
                "openrouter",
                [
                    {"id": "anthropic/claude-opus-5.5", "created": 200},
                    {"id": "anthropic/claude-opus-5.5:batch", "created": 200},
                    {"id": "openai/gpt-6.3-astra", "created": 300},
                ],
            )
            assert or_ids == ["openai/gpt-6.3-astra", "anthropic/claude-opus-5.5"]

            # Verify OpenAI uses max_completion_tokens (required for GPT-6) and Anthropic translates tool calls
            anth_payload = paid._build_anthropic_payload(
                [{"role": "user", "content": "Read file"}],
                "claude-sonnet-5-5",
                tools=[{"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}}],
            )
            assert anth_payload["tools"][0]["name"] == "read_file"
            assert "input_schema" in anth_payload["tools"][0]

            anth_oai = paid._anthropic_response_to_openai(
                {
                    "id": "msg_tool",
                    "content": [{"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a.py"}}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
                "claude-sonnet-5-5",
            )
            assert anth_oai["choices"][0]["finish_reason"] == "tool_calls"
            assert anth_oai["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read_file"
        finally:
            if orig_cfg_env is None:
                os.environ.pop("BRAIN_CONFIG_PATH", None)
            else:
                os.environ["BRAIN_CONFIG_PATH"] = orig_cfg_env
            if orig_cache_env is None:
                os.environ.pop("BRAIN_PAID_CATALOG_CACHE", None)
            else:
                os.environ["BRAIN_PAID_CATALOG_CACHE"] = orig_cache_env
            if orig_disable_env is None:
                os.environ.pop("BRAIN_DISABLE_REMOTE_CATALOG", None)
            else:
                os.environ["BRAIN_DISABLE_REMOTE_CATALOG"] = orig_disable_env
            if orig_anth is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = orig_anth
            if orig_oa is not None:
                os.environ["OPENAI_API_KEY"] = orig_oa
            invalidate_config_cache()
    print("test_subsystem_model_overrides_and_live_catalog passed!")


async def main():
    await test_paid_adapters_openai_compat_and_anthropic_plus_budget()
    await test_routing_policy_matrix_and_escalation()
    await test_dropdown_paid_resolution_and_routes()
    await test_subsystem_model_overrides_and_live_catalog()


if __name__ == "__main__":
    asyncio.run(main())
