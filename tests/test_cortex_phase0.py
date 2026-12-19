"""Phase 0 verification tests: cortex modularization, brain.toml, .env secret guard, and Control Plane."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import orchestrator
import router
from cortex.prefrontal.config import BrainConfig, get_config, save_config
from cortex.prefrontal.secrets import (
    assert_no_inline_secrets,
    clear_env_secret,
    is_secret_configured,
    set_env_secret,
)


def test_brain_toml_loads_and_merges_models_json():
    cfg = get_config()
    assert cfg.schema_version == 2
    assert cfg.node.source_of_truth == "desktop"
    assert "Qwen4-35B (llama.cpp)" in cfg.models.presets
    assert "openrouter" in cfg.paid_providers
    assert "anthropic" in cfg.paid_providers
    assert "deepseek" in cfg.paid_providers
    assert "dashscope" in cfg.paid_providers
    assert "moonshot" in cfg.paid_providers
    assert "zhipu" in cfg.paid_providers
    print("test_brain_toml_loads_and_merges_models_json passed!")


def test_secret_isolation_rejects_raw_keys_and_values():
    # Reject forbidden raw key names
    for bad_key in ("api_key", "token", "secret", "password"):
        try:
            assert_no_inline_secrets({"paid_providers": {"openai": {bad_key: "placeholder"}}})
            raise AssertionError(f"Expected ValueError for forbidden key {bad_key}")
        except ValueError:
            pass

    # Reject raw key-shaped values even under innocent key names
    for bad_val in (
        "sk-1234567890abcdef1234567890",
        "sk-ant-api03-abcdef1234567890abcdef",
        "AIzaSyD1234567890abcdefghijklmno",
        "123456789:ABCdefGHIjklMNOpqrsTUVwxyz123456789",
    ):
        try:
            assert_no_inline_secrets({"custom": {"field": bad_val}})
            raise AssertionError(f"Expected ValueError for secret-shaped value {bad_val}")
        except ValueError:
            pass

    # Allow env-var references
    assert_no_inline_secrets({"paid_providers": {"openai": {"api_key_env": "OPENAI_API_KEY"}}})
    print("test_secret_isolation_rejects_raw_keys_and_values passed!")


def test_public_snapshot_never_exposes_env_secrets():
    sentinel = "sk-test-sentinel-value-must-never-leak-9999"
    orig = os.environ.get("OPENROUTER_API_KEY")
    os.environ["OPENROUTER_API_KEY"] = sentinel
    try:
        assert is_secret_configured("OPENROUTER_API_KEY") is True
        snap = get_config().to_public_snapshot()
        serialized = json.dumps(snap)
        assert sentinel not in serialized
        assert snap["paid_providers"]["openrouter"]["secret_configured"] is True
        assert snap["paid_providers"]["openrouter"]["api_key_env"] == "OPENROUTER_API_KEY"
    finally:
        if orig is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = orig
    print("test_public_snapshot_never_exposes_env_secrets passed!")


def test_save_and_reload_brain_toml_roundtrip():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_cfg_path = Path(tmpdir) / "brain.toml"
        cfg = BrainConfig()
        cfg.hardware.expert_ctx = 131072
        cfg.routing.policies.builder_architect = "paid_only"
        save_config(cfg, config_path=tmp_cfg_path)

        reloaded = get_config(config_path=tmp_cfg_path, models_json_path=Path(tmpdir) / "missing.json")
        assert reloaded.hardware.expert_ctx == 131072
        assert reloaded.routing.policies.builder_architect == "paid_only"
    print("test_save_and_reload_brain_toml_roundtrip passed!")


async def test_control_plane_endpoints_and_pi_status():
    mock_client = MagicMock()
    ps_resp = MagicMock(status_code=200)
    ps_resp.json.return_value = {"models": []}
    tags_resp = MagicMock(status_code=200)
    tags_resp.json.return_value = {"models": [{"name": "qwen2.5:1.5b"}]}

    async def fake_get(url, **kwargs):
        if "/api/tags" in url:
            return tags_resp
        return ps_resp

    mock_client.get = AsyncMock(side_effect=fake_get)
    orchestrator.http_client = mock_client

    status_resp = await orchestrator.control_status()
    status_data = json.loads(status_resp.body)
    assert status_data["node"] == "desktop"
    assert status_data["status"] == "online_idle"
    assert status_data["busy"] is False

    snap_resp = await orchestrator.control_sync_snapshot()
    snap_data = json.loads(snap_resp.body)
    assert snap_data["source_of_truth"] == "desktop"
    assert "Bob" in snap_data["models"]
    assert "Qwen4-35B (llama.cpp)" in snap_data["models"]
    assert snap_data["config"]["node"]["source_of_truth"] == "desktop"

    # Pi Router /api/v1/control/status offline fallback
    pi_mock = MagicMock()
    pi_mock.get = AsyncMock(side_effect=OSError("desktop asleep"))
    router.http_client = pi_mock
    pi_status_resp = await router.control_status()
    pi_status_data = json.loads(pi_status_resp.body)
    assert pi_status_data["desktop_status"] == "offline"
    assert pi_status_data["desktop_online"] is False
    print("test_control_plane_endpoints_and_pi_status passed!")


def test_write_only_env_secret_manager():
    with tempfile.TemporaryDirectory() as tmpdir:
        env_path = Path(tmpdir) / ".env"
        env_path.write_text("# Keep this comment\nWAKER_TOKEN=keep-me\n", encoding="utf-8")
        allowed = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY"}

        orig = os.environ.get("OPENAI_API_KEY")
        try:
            # Allowlisted key writes cleanly with chmod 600 and preserves existing lines
            res = set_env_secret("OPENAI_API_KEY", "sk-test-new-key-99999999", allowed_names=allowed, env_path=env_path)
            assert res == {"ok": True, "env_name": "OPENAI_API_KEY", "secret_configured": True}
            assert os.environ.get("OPENAI_API_KEY") == "sk-test-new-key-99999999"
            raw = env_path.read_text(encoding="utf-8")
            assert "# Keep this comment" in raw
            assert "WAKER_TOKEN=keep-me" in raw
            assert "OPENAI_API_KEY=sk-test-new-key-99999999" in raw
            assert (env_path.stat().st_mode & 0o777) == 0o600

            # Disallowed env var (e.g. PATH or WAKER_TOKEN) is rejected
            for bad_name in ("PATH", "LD_PRELOAD", "WAKER_TOKEN"):
                try:
                    set_env_secret(bad_name, "evil", allowed_names=allowed, env_path=env_path)
                    raise AssertionError(f"Expected {bad_name} to be blocked")
                except ValueError:
                    pass

            # Newline injection in value is rejected
            try:
                set_env_secret("OPENAI_API_KEY", "sk-abc\nWAKER_TOKEN=hacked", allowed_names=allowed, env_path=env_path)
                raise AssertionError("Expected newline injection to be blocked")
            except ValueError:
                pass

            # Clear removes only the target key
            c_res = clear_env_secret("OPENAI_API_KEY", allowed_names=allowed, env_path=env_path)
            assert c_res["secret_configured"] is False
            assert "OPENAI_API_KEY" not in os.environ
            assert "WAKER_TOKEN=keep-me" in env_path.read_text(encoding="utf-8")
        finally:
            if orig is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = orig
    print("test_write_only_env_secret_manager passed!")


async def main():
    test_brain_toml_loads_and_merges_models_json()
    test_secret_isolation_rejects_raw_keys_and_values()
    test_public_snapshot_never_exposes_env_secrets()
    test_save_and_reload_brain_toml_roundtrip()
    test_write_only_env_secret_manager()
    await test_control_plane_endpoints_and_pi_status()


if __name__ == "__main__":
    asyncio.run(main())
