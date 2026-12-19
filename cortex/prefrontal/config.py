"""Unified configuration schema and loader (`brain.toml` + `.env` secret isolation).

Desktop is the single source of truth for `brain.toml`. Existing `models.json`
presets are automatically merged when present so live dropdown tuning continues
to work seamlessly during migration.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from cortex.prefrontal.secrets import (
    assert_no_inline_secrets,
    is_secret_configured,
    load_env_once,
)

logger = logging.getLogger("Bob-Config")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = Path(os.getenv("BRAIN_CONFIG_PATH", str(REPO_ROOT / "brain.toml")))
DEFAULT_MODELS_JSON_PATH = Path(os.getenv("MODELS_CONFIG_PATH", str(REPO_ROOT / "models.json")))

_DEFAULT_QWEN4_MODEL = "~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"

LLAMACPP_DEFAULT_ARGS: list[str] = [
    "--cache-type-k", "q8_0",
    "--cache-type-v", "q8_0",
    "--flash-attn", "on",
    "--no-mmproj",
    "--load-mode", "mmap",
    "--lazy-mode", "on",
    "-ot", "per_layer_token_embd=CPU",
    "--spec-type", "draft-mtp",
    "--spec-draft-n-max", "2",
    "--temp", "1.0",
    "--top-p", "0.95",
    "--top-k", "20",
    "--min-p", "0.0",
    "--repeat-penalty", "1.0",
    "--presence-penalty", "0.0",
    "--reasoning-budget", "16384",
    "--reasoning-budget-message", "I have planned enough. Now I will stop thinking and write the complete, working solution.",
    "--no-reasoning-preserve",
    "--alias", "Qwen4-35B-A3B",
]

RoutingTier = Literal["local_only", "auto_escalate", "paid_only"]
ProviderKind = Literal["openai_compat", "anthropic", "gemini", "openrouter"]


def detect_llamacpp_binary() -> str:
    """Resolve the llama-server executable path."""
    local_bin = os.path.expanduser("~/llama.cpp/build/bin/llama-server")
    return (
        os.getenv("LLAMACPP_BINARY")
        or (local_bin if os.path.isfile(local_bin) else None)
        or shutil.which("llama-server")
        or "/usr/local/bin/llama-server"
    )


class NodeConfig(BaseModel):
    """Node identity and source-of-truth topology."""

    role: Literal["desktop", "standalone", "pi"] = "desktop"
    source_of_truth: Literal["desktop"] = "desktop"
    host: str = "0.0.0.0"
    port: int = 8000
    pi_router_port: int = 8001


class PathsConfig(BaseModel):
    """Standardized workspace directories (configurable via brain.toml / Dashboard)."""

    projects_dir: str = "./projects"
    conversations_dir: str = "./conversations"
    models_dir: str = "~/models"
    kb_dir: str = "./kb"
    export_dir: str = "~/projects"
    models_json_path: str = "./models.json"


class HardwareConfig(BaseModel):
    """GPU, VRAM, and local service endpoints."""

    ollama_url: str = Field(default_factory=lambda: os.getenv("OLLAMA_URL", "http://localhost:11434"))
    llamacpp_url: str = Field(default_factory=lambda: os.getenv("LLAMACPP_URL", "http://localhost:8080"))
    comfyui_url: str = Field(default_factory=lambda: os.getenv("COMFYUI_URL", "http://localhost:8188"))
    llamacpp_binary: str = ""
    expert_ctx: int = 102400
    distill_ctx: int = 65536
    cline_ctx: int = 65536
    vram_safety_margin_mb: int = 400
    gui_vram_overhead_mb: int = 1600


class ModelPresetConfig(BaseModel):
    """A named model preset exposed in dropdowns and routing."""

    model: str
    provider: str = "llamacpp"
    base_url: str = "http://localhost:8080"
    ctx_size: int = 102400
    vision: bool = False
    args: list[str] = Field(default_factory=list)


class ModelsConfig(BaseModel):
    """Local model discovery and preset definitions."""

    default_expert: str = "Qwen4-35B (llama.cpp)"
    router_model: str = Field(default_factory=lambda: os.getenv("ROUTER_MODEL", "qwen2.5:1.5b"))
    auto_discover_ollama: bool = True
    auto_discover_gguf_dir: str = "~/models"
    presets: dict[str, ModelPresetConfig] = Field(default_factory=dict)


class PaidProviderConfig(BaseModel):
    """External paid/cloud provider definition (secrets referenced ONLY by env var name)."""

    kind: ProviderKind = "openai_compat"
    base_url: str
    api_key_env: str
    default_model: str = ""
    available_models: list[str] = Field(default_factory=list)
    enabled: bool = False
    daily_budget_usd: float = 5.0


class SubsystemModelConfig(BaseModel):
    """Optional per-subsystem model overrides for local and paid execution."""

    local_model: str = ""      # Empty = use default local expert/router
    paid_provider: str = ""    # Empty = use routing.default_paid_provider
    paid_model: str = ""       # Empty = use provider's default_model


class RoutingPolicyConfig(BaseModel):
    """Per-subsystem routing tier: local_only | auto_escalate | paid_only."""

    chat_general: RoutingTier = "local_only"
    chat_coding: RoutingTier = "auto_escalate"
    chat_vision: RoutingTier = "local_only"
    triage: RoutingTier = "local_only"
    builder_architect: RoutingTier = "auto_escalate"
    builder_engineer: RoutingTier = "local_only"
    builder_coder: RoutingTier = "local_only"
    builder_test_engineer: RoutingTier = "local_only"
    builder_safety: RoutingTier = "auto_escalate"
    builder_unblocker: RoutingTier = "auto_escalate"
    kb_ingestion: RoutingTier = "local_only"


class RoutingConfig(BaseModel):
    """Triage thresholds, escalation rules, and subsystem routing policies."""

    complexity_threshold: int = 6
    max_local_retries_before_escalate: int = 2
    default_paid_provider: str = "openrouter"
    policies: RoutingPolicyConfig = Field(default_factory=RoutingPolicyConfig)
    subsystem_models: dict[str, SubsystemModelConfig] = Field(default_factory=dict)


class BuilderConfig(BaseModel):
    """Build pipeline, checkpointing, and swarm execution settings."""

    prefer_uv: bool = True
    require_plan_approval: bool = True
    max_build_iterations: int = 5
    cline_max_retries: int = 6
    max_project_size_mb: int = 4096
    swarm_local_concurrency: int = 1
    swarm_cloud_concurrency: int = 4


class BrainConfig(BaseModel):
    """Root schema for `brain.toml`."""

    schema_version: int = 2
    node: NodeConfig = Field(default_factory=NodeConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    hardware: HardwareConfig = Field(default_factory=HardwareConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    paid_providers: dict[str, PaidProviderConfig] = Field(default_factory=lambda: _default_paid_providers())
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    builder: BuilderConfig = Field(default_factory=BuilderConfig)

    def to_public_snapshot(self) -> dict[str, Any]:
        """Return a sanitized snapshot safe to sync to the Pi or expose in the Dashboard.

        Contains zero secret values — only boolean `secret_configured` flags per provider.
        """
        data = self.model_dump()
        for prov in data.get("paid_providers", {}).values():
            prov["secret_configured"] = is_secret_configured(prov.get("api_key_env"))
        return data


def _default_paid_providers() -> dict[str, PaidProviderConfig]:
    """Built-in paid provider templates with verified December 2026 catalogs (live-refreshable via API)."""
    return {
        "openrouter": PaidProviderConfig(
            kind="openrouter",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            default_model="anthropic/claude-sonnet-5.5",
            available_models=[
                "anthropic/claude-opus-5.5",
                "anthropic/claude-sonnet-5.5",
                "anthropic/claude-haiku-5.5",
                "anthropic/claude-fable-5.2",
                "openai/gpt-6.3-astra",
                "openai/gpt-6.2-sol",
                "openai/gpt-6.1-terra-pro",
                "google/gemini-4-carbon",
                "google/gemini-4-hydrogen",
                "google/gemini-4-neon",
                "google/gemini-helium",
                "deepseek/deepseek-v4.1-flash",
                "deepseek/deepseek-v4-pro-0813",
                "qwen/qwen4-max",
                "qwen/qwen3.8-flash",
                "moonshotai/kimi-k3.1-pro",
                "z-ai/glm-5.4",
                "z-ai/glm-5.3",
                "openrouter/auto",
                "openrouter/auto-code",
                "openrouter/free",
            ],
            enabled=False,
        ),
        "anthropic": PaidProviderConfig(
            kind="anthropic",
            base_url="https://api.anthropic.com/v1",
            api_key_env="ANTHROPIC_API_KEY",
            default_model="claude-sonnet-5-5",
            available_models=[
                "claude-opus-5-5",
                "claude-sonnet-5-5",
                "claude-haiku-5-5",
                "claude-fable-5-2",
            ],
            enabled=False,
        ),
        "openai": PaidProviderConfig(
            kind="openai_compat",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            default_model="gpt-6.2-sol",
            available_models=[
                "gpt-6.3-astra",
                "gpt-6.2-sol",
                "gpt-6.1-terra",
                "gpt-6-luna",
                "gpt-6.2-astra",
                "gpt-6.1-sol",
            ],
            enabled=False,
        ),
        "gemini": PaidProviderConfig(
            kind="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key_env="GEMINI_API_KEY",
            default_model="gemini-4-hydrogen",
            available_models=[
                "gemini-4-carbon",
                "gemini-4-hydrogen",
                "gemini-4-neon",
                "gemini-helium",
                "gemini-3.8-flash",
                "gemini-3.5-flash-lite",
                "gemini-3.1-pro-preview",
            ],
            enabled=False,
        ),
        "deepseek": PaidProviderConfig(
            kind="openai_compat",
            base_url="https://api.deepseek.com/v1",
            api_key_env="DEEPSEEK_API_KEY",
            default_model="deepseek-flash",
            available_models=[
                "deepseek-v4-pro",
                "deepseek-flash",
                "deepseek-v4.1-flash-1214",
            ],
            enabled=False,
        ),
        "dashscope": PaidProviderConfig(
            kind="openai_compat",
            base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            api_key_env="DASHSCOPE_API_KEY",
            default_model="qwen4-max",
            available_models=[
                "qwen4-max",
                "qwen3.8-max",
                "qwen3.8-flash",
                "qwen3.7-max",
                "qwen3.7-plus",
            ],
            enabled=False,
        ),
        "moonshot": PaidProviderConfig(
            kind="openai_compat",
            base_url="https://api.moonshot.ai/v1",
            api_key_env="MOONSHOT_API_KEY",
            default_model="kimi-k3.1-pro",
            available_models=[
                "kimi-k3.1-pro",
                "kimi-k3.1-pro-highspeed",
                "kimi-k3",
            ],
            enabled=False,
        ),
        "zhipu": PaidProviderConfig(
            kind="openai_compat",
            base_url="https://api.z.ai/api/paas/v4",
            api_key_env="ZHIPU_API_KEY",
            default_model="glm-5.4",
            available_models=[
                "glm-5.4",
                "glm-5.3",
                "glm-5.3-flash",
                "glm-5.3-flashx",
                "glm-5.2",
                "glm-5v-turbo",
                "glm-4.7",
            ],
            enabled=False,
        ),
    }


def _load_models_json_dict(path: Path) -> dict[str, Any]:
    """Read legacy models.json if present."""
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        logger.warning(f"Failed to read {path}: {e}")
        return {}


_cached_config: BrainConfig | None = None
_cached_mtimes: tuple[float, float] = (-1.0, -1.0)


def get_config(config_path: Path | None = None, models_json_path: Path | None = None) -> BrainConfig:
    """Load and cache `brain.toml` (hot-reloading when file mtimes change).

    Validates that zero inline secrets exist in `brain.toml`, and merges live presets
    from `models.json` when `brain.toml` doesn't override them.
    """
    global _cached_config, _cached_mtimes
    load_env_once()

    cfg_file = config_path or Path(os.getenv("BRAIN_CONFIG_PATH", str(DEFAULT_CONFIG_PATH)))
    mj_file = models_json_path or Path(os.getenv("MODELS_CONFIG_PATH", str(DEFAULT_MODELS_JSON_PATH)))

    cfg_mtime = cfg_file.stat().st_mtime if cfg_file.is_file() else -1.0
    mj_mtime = mj_file.stat().st_mtime if mj_file.is_file() else -1.0

    if (
        _cached_config is not None
        and config_path is None
        and models_json_path is None
        and (cfg_mtime, mj_mtime) == _cached_mtimes
    ):
        return _cached_config

    raw: dict[str, Any] = {}
    if cfg_file.is_file():
        with cfg_file.open("rb") as f:
            raw = tomllib.load(f)
        assert_no_inline_secrets(raw)

    # Merge models.json presets if brain.toml does not define presets explicitly
    mj_data = _load_models_json_dict(mj_file)
    if mj_data:
        models_section = raw.setdefault("models", {})
        if not models_section.get("presets") and isinstance(mj_data.get("presets"), dict):
            models_section["presets"] = mj_data["presets"]
        if "default_expert" not in models_section and mj_data.get("default_expert"):
            models_section["default_expert"] = mj_data["default_expert"]
        if "auto_discover_ollama" not in models_section and "auto_discover_ollama" in mj_data:
            models_section["auto_discover_ollama"] = mj_data["auto_discover_ollama"]
        if "auto_discover_gguf_dir" not in models_section and mj_data.get("auto_discover_gguf_dir"):
            models_section["auto_discover_gguf_dir"] = mj_data["auto_discover_gguf_dir"]

    config = BrainConfig.model_validate(raw)

    if config_path is None and models_json_path is None:
        _cached_config = config
        _cached_mtimes = (cfg_mtime, mj_mtime)

    return config


def invalidate_config_cache() -> None:
    """Force the next `get_config()` call to reload from disk."""
    global _cached_config, _cached_mtimes
    _cached_config = None
    _cached_mtimes = (-1.0, -1.0)


def _format_toml_value(val: Any) -> str:
    """Serialize a Python scalar or list to valid TOML."""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int | float):
        return str(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        return "[" + ", ".join(_format_toml_value(v) for v in val) + "]"
    return json.dumps(val, ensure_ascii=False)


def dump_config_toml(config: BrainConfig, *, include_presets: bool = False) -> str:
    """Serialize a `BrainConfig` cleanly to TOML after verifying zero inline secrets.

    By default `include_presets=False` omits `[models.presets]` so live `models.json`
    presets remain authoritative unless explicitly overridden in `brain.toml`.
    """
    data = config.model_dump()
    if not include_presets and isinstance(data.get("models"), dict):
        data["models"].pop("presets", None)
    assert_no_inline_secrets(data)

    lines: list[str] = [
        "# =============================================================================",
        "# br.ai.n Unified Configuration (Desktop = Source of Truth)",
        "# =============================================================================",
        "# Non-secret settings ONLY. All API keys & tokens live exclusively in `.env`.",
        "",
        f"schema_version = {data['schema_version']}",
        "",
    ]

    def _emit_table(header: str, mapping: dict[str, Any]) -> None:
        lines.append(f"[{header}]")
        nested: list[tuple[str, dict[str, Any]]] = []
        for k, v in mapping.items():
            if isinstance(v, dict):
                nested.append((k, v))
            else:
                lines.append(f"{k} = {_format_toml_value(v)}")
        lines.append("")
        for k, sub in nested:
            key_quoted = f'"{k}"' if not k.replace("_", "").isalnum() else k
            _emit_table(f"{header}.{key_quoted}", sub)

    for section in ("node", "paths", "hardware", "models", "routing", "builder", "paid_providers"):
        section_data = data.get(section)
        if isinstance(section_data, dict):
            _emit_table(section, section_data)

    return "\n".join(lines).rstrip() + "\n"


def save_config(
    config: BrainConfig,
    config_path: Path | None = None,
    *,
    include_presets: bool = False,
) -> Path:
    """Atomically validate and write `brain.toml` (refusing any inline secrets)."""
    target = config_path or Path(os.getenv("BRAIN_CONFIG_PATH", str(DEFAULT_CONFIG_PATH)))
    # Preserve inline presets if brain.toml already explicitly defined [models.presets]
    keep_presets = include_presets
    if not keep_presets and target.is_file():
        try:
            existing_raw = tomllib.loads(target.read_text(encoding="utf-8"))
            if isinstance(existing_raw.get("models"), dict) and existing_raw["models"].get("presets"):
                keep_presets = True
        except (OSError, ValueError):
            pass

    toml_text = dump_config_toml(config, include_presets=keep_presets)
    # Round-trip sanity check with stdlib tomllib before replacing target
    parsed = tomllib.loads(toml_text)
    assert_no_inline_secrets(parsed)

    tmp_path = target.with_suffix(".toml.tmp")
    tmp_path.write_text(toml_text, encoding="utf-8")
    tmp_path.replace(target)
    invalidate_config_cache()
    return target
