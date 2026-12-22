"""Tests for structured `supports_vision` metadata & expanded Dashboard human proxy allowlist."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from cortex.nerves.human_adapter import is_allowed_human_subpath
from cortex.nerves.telegram_media import pick_vision_model
from cortex.synapses.catalog import (
    extract_live_vision_models,
    extract_models_dev_vision_models,
    is_paid_model_vision_capable,
    save_catalog_cache,
)
from cortex.synapses.registry import preset_supports_vision


def test_structured_vision_metadata_extraction() -> None:
    models_dev = {
        "anthropic": {
            "models": {
                "claude-sonnet-4-6": {
                    "id": "claude-sonnet-4-6",
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                },
                "claude-text-only-dev": {
                    "id": "claude-text-only-dev",
                    "modalities": {"input": ["text"], "output": ["text"]},
                },
            }
        }
    }
    vision_ids = extract_models_dev_vision_models("anthropic", "anthropic", models_dev)
    assert "claude-sonnet-4-6" in vision_ids
    assert "claude-text-only-dev" not in vision_ids

    live_entries = [
        {"id": "openai/gpt-5.4", "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "deepseek/deepseek-reasoner", "architecture": {"input_modalities": ["text"]}},
    ]
    live_vision = extract_live_vision_models("openrouter", live_entries)
    assert "openai/gpt-5.4" in live_vision
    assert "deepseek/deepseek-reasoner" not in live_vision


def test_cached_paid_vision_lookup_and_preset_mmproj() -> None:
    with tempfile.TemporaryDirectory() as td:
        cache_file = Path(td) / "paid_cache.json"
        old = os.environ.get("BRAIN_PAID_CATALOG_CACHE")
        os.environ["BRAIN_PAID_CATALOG_CACHE"] = str(cache_file)
        try:
            save_catalog_cache(
                {
                    "updated_at": 1700000000,
                    "providers": {
                        "openai": {
                            "models": ["gpt-5.4", "o3-text-only"],
                            "vision_models": ["gpt-5.4"],
                            "pricing": {},
                            "source": "models_dev",
                            "updated_at": 1700000000,
                        }
                    },
                }
            )
            assert is_paid_model_vision_capable("openai", "gpt-5.4") is True
            assert is_paid_model_vision_capable("openai", "o3-text-only") is False
            assert is_paid_model_vision_capable("openai", "unknown-future-model") is None
        finally:
            if old is None:
                os.environ.pop("BRAIN_PAID_CATALOG_CACHE", None)
            else:
                os.environ["BRAIN_PAID_CATALOG_CACHE"] = old

    assert preset_supports_vision({"provider": "llamacpp", "args": ["--mmproj", "/models/mm.gguf"]}) is True
    assert preset_supports_vision({"provider": "llamacpp", "args": ["-c", "32768"]}) is False
    assert preset_supports_vision({"provider": "llamacpp", "vision": True}) is True


def test_pick_vision_model_prefers_structured_flags_over_hints() -> None:
    models = ["Bob", "Qwen4-35B (llama.cpp)", "CustomLocalMM", "Paid: openai/gpt-5.4"]
    flags = {
        "Bob": False,
        "Qwen4-35B (llama.cpp)": False,  # Even though name has 'qwen4', structured flag says NO mmproj!
        "CustomLocalMM": True,  # Structured flag says YES even without 'vision' in name!
        "Paid: openai/gpt-5.4": True,
    }
    # Current model is Bob (supports_vision=False) -> prefers local CustomLocalMM over Paid
    chosen = pick_vision_model(models, "Bob", vision_flags=flags)
    assert chosen == "CustomLocalMM"

    # Current model is Qwen4 text-only (explicitly False) -> switches to CustomLocalMM
    assert pick_vision_model(models, "Qwen4-35B (llama.cpp)", vision_flags=flags) == "CustomLocalMM"

    # If only Paid supports vision, picks Paid
    flags_paid_only = {"Bob": False, "Qwen4-35B (llama.cpp)": False, "Paid: openai/gpt-5.4": True}
    assert pick_vision_model(
        ["Bob", "Qwen4-35B (llama.cpp)", "Paid: openai/gpt-5.4"],
        "Qwen4-35B (llama.cpp)",
        vision_flags=flags_paid_only,
    ) == "Paid: openai/gpt-5.4"


def test_human_proxy_allowlist_for_dashboard_organs_hub() -> None:
    assert is_allowed_human_subpath("v1/reflection/config") is True
    assert is_allowed_human_subpath("v1/reflection/run") is True
    assert is_allowed_human_subpath("v1/forge/skills") is True
    assert is_allowed_human_subpath("v1/forge/skills/sk-123/archive") is True
    assert is_allowed_human_subpath("v1/connectors") is True
    assert is_allowed_human_subpath("v1/connectors/github_mcp") is True

    # Security boundaries must remain strict
    assert is_allowed_human_subpath("v1/connectors/../../etc/passwd") is False
    assert is_allowed_human_subpath("v1/forge/self-mod/preflight") is False
    assert is_allowed_human_subpath("v1/turns/start") is False


if __name__ == "__main__":
    test_structured_vision_metadata_extraction()
    test_cached_paid_vision_lookup_and_preset_mmproj()
    test_pick_vision_model_prefers_structured_flags_over_hints()
    test_human_proxy_allowlist_for_dashboard_organs_hub()
    print("OK: test_vision_metadata_and_proxy passed!")
