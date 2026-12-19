"""Backward-compatible entrypoint and module facade for `cortex/`.

The Desktop orchestrator now lives in the modular neuroanatomical `cortex/` package:
- `cortex.prefrontal`  — FastAPI app, `brain.toml` config, `.env` secrets, shared state
- `cortex.brainstem`   — GPU/VRAM mutex, ComfyUI cleanup, node status
- `cortex.synapses`    — Model registry, payload adaptation, `llama-server` lifecycle
- `cortex.thalamus`    — Request triage and SSE/NDJSON stream relay
- `cortex.hippocampus` — Workspace confinement, symbol skeletons, git clone
- `cortex.cerebellum`  — Build pipeline orchestration & Docker watchdog
- `cortex.nerves`      — Chat/model endpoints, tools, doctor, and Control Plane API

This shim preserves 100% compatibility with `start_desktop.sh`, `uvicorn orchestrator:app`,
and all existing tests (including runtime state & monkeypatch forwarding).
"""

from __future__ import annotations

import sys
import types

from cortex.brainstem import vram as _vram
from cortex.cerebellum import pipeline as _pipeline
from cortex.hippocampus import workspace as _workspace
from cortex.nerves import chat as _chat
from cortex.nerves import control as _control
from cortex.nerves import doctor as _doctor
from cortex.nerves import internal as _internal
from cortex.nerves import tools as _tools
from cortex.prefrontal.app import app, create_app, lifespan
from cortex.prefrontal.state import state as _state
from cortex.synapses import llamacpp as _llamacpp
from cortex.synapses import registry as _registry
from cortex.thalamus import stream as _stream
from cortex.thalamus import triage as _triage

# Re-export constants & functions for direct imports
EXPERT_CONFIG = _registry.EXPERT_CONFIG
ROUTER_CONFIG = _registry.ROUTER_CONFIG
EXPERT_MODEL = _registry.EXPERT_MODEL
ROUTER_MODEL = _registry.ROUTER_MODEL
DEFAULT_EXPERT_MODEL = _registry.DEFAULT_EXPERT_MODEL
LLAMACPP_BINARY = _registry.LLAMACPP_BINARY
LLAMACPP_DEFAULT_ARGS = _registry.LLAMACPP_DEFAULT_ARGS
MODELS_CONFIG_PATH = _registry.MODELS_CONFIG_PATH
EXPERT_CTX = _registry.EXPERT_CTX
DISTILL_CTX = _registry.DISTILL_CTX
CLINE_CTX = _registry.CLINE_CTX
PARAMS_GENERAL = _registry.PARAMS_GENERAL
PARAMS_CODING = _registry.PARAMS_CODING
COMFYUI_URL = _vram.COMFYUI_URL

# Forwarded mutable attributes on CortexState
_STATE_ATTRS: dict[str, str] = {
    "http_client": "http_client",
    "gpu_lock": "gpu_lock",
    "vram_locked": "vram_locked",
    "expert_warm_until": "expert_warm_until",
    "expert_mode": "expert_mode",
    "last_comfy_history_count": "last_comfy_history_count",
    "_managed_processes": "managed_processes",
    "_managed_cmds": "managed_cmds",
    "_llamacpp_locks": "llamacpp_locks",
    "_llamacpp_ready_events": "llamacpp_ready_events",
    "_llamacpp_startup_errors": "llamacpp_startup_errors",
    "_last_build_trigger_time": "last_build_trigger_time",
}

# Forwarded monkeypatchable module attributes
_MODULE_ATTRS: dict[str, tuple[types.ModuleType, str]] = {
    "subprocess": (_llamacpp, "subprocess"),
    "is_comfy_active": (_vram, "is_comfy_active"),
    "get_comfy_history_count": (_vram, "get_comfy_history_count"),
    "unload_all_llms_for_comfyui": (_vram, "unload_all_llms_for_comfyui"),
    "free_comfyui": (_vram, "free_comfyui"),
    "get_loaded_models": (_vram, "get_loaded_models"),
    "force_unload": (_vram, "force_unload"),
    "verified_unload": (_vram, "verified_unload"),
    "sweep_vram_for_expert": (_vram, "sweep_vram_for_expert"),
    "sweep_vram_for_target": (_vram, "sweep_vram_for_target"),
    "periodic_cleanup": (_vram, "periodic_cleanup"),
    "_is_comfy_reachable": (_vram, "is_comfy_reachable"),
    "_is_image_tool_call_name": (_vram, "is_image_tool_call_name"),
    "_expand_config_paths": (_registry, "expand_config_paths"),
    "_load_models_registry": (_registry, "load_models_registry"),
    "_get_default_expert_config": (_registry, "get_default_expert_config"),
    "_discover_local_ggufs": (_registry, "discover_local_ggufs"),
    "_discover_ollama_models": (_registry, "discover_ollama_models"),
    "_is_bob_auto": (_registry, "is_bob_auto"),
    "_resolve_dropdown_model": (_registry, "resolve_dropdown_model"),
    "_resolve_config": (_registry, "resolve_config"),
    "_is_ollama_provider": (_registry, "is_ollama_provider"),
    "_get_base_url": (_registry, "get_base_url"),
    "_get_chat_url": (_registry, "get_chat_url"),
    "_docker_to_host_url": (_registry, "docker_to_host_url"),
    "_normalize_messages_for_openai": (_registry, "normalize_messages_for_openai"),
    "_adapt_body": (_registry, "adapt_body"),
    "_provider_load": (_llamacpp, "provider_load"),
    "_start_llamacpp_server": (_llamacpp, "start_llamacpp_server"),
    "_poll_llamacpp_health": (_llamacpp, "poll_llamacpp_health"),
    "_stop_llamacpp_server": (_llamacpp, "stop_llamacpp_server"),
    "analyze_request": (_triage, "analyze_request"),
    "stream_proxy": (_stream, "stream_proxy"),
    "_extract_message_text": (_workspace, "extract_message_text"),
    "_resolve_confined_path": (_workspace, "resolve_confined_path"),
    "_get_bound_project_dir": (_workspace, "get_bound_project_dir"),
    "_get_project_tree": (_workspace, "get_project_tree"),
    "_get_symbol_skeleton": (_workspace, "get_symbol_skeleton"),
    "_parse_file_mentions": (_workspace, "parse_file_mentions"),
    "_is_valid_git_url": (_workspace, "is_valid_git_url"),
    "_handle_clone_command": (_workspace, "handle_clone_command"),
    "_latest_builder_container": (_pipeline, "latest_builder_container"),
    "is_pipeline_active": (_pipeline, "is_pipeline_active"),
    "_docker_safety_monitor": (_pipeline, "docker_safety_monitor"),
    "_trigger_build_pipeline": (_pipeline, "trigger_build_pipeline"),
    "_trigger_build_pipeline_safe": (_pipeline, "trigger_build_pipeline_safe"),
    "_check_build_logs": (_pipeline, "check_build_logs"),
    "_check_build_status": (_pipeline, "check_build_status"),
    "_stop_build_pipeline": (_pipeline, "stop_build_pipeline"),
    "_execute_tool": (_tools, "execute_tool"),
    "_handle_agentic_request": (_tools, "handle_agentic_request"),
    "_handle_doctor_command": (_doctor, "handle_doctor_command"),
    "list_models": (_chat, "list_models"),
    "show_model": (_chat, "show_model"),
    "proxy_ollama": (_chat, "proxy_ollama"),
    "_silent_response": (_chat, "silent_response"),
    "_command_response": (_chat, "command_response"),
    "health_check": (_internal, "health_check"),
    "shutdown_expert": (_internal, "shutdown_expert"),
    "internal_model_load": (_internal, "internal_model_load"),
    "internal_model_unload": (_internal, "internal_model_unload"),
    "control_status": (_control, "control_status"),
    "control_config": (_control, "control_config"),
    "control_sync_snapshot": (_control, "control_sync_snapshot"),
}


class _OrchestratorFacade(types.ModuleType):
    """Transparent facade keeping legacy `orchestrator.<attr>` reads & writes in sync with `cortex`."""

    def __getattr__(self, name: str):
        if name in _STATE_ATTRS:
            return getattr(_state, _STATE_ATTRS[name])
        if name in _MODULE_ATTRS:
            mod, attr = _MODULE_ATTRS[name]
            return getattr(mod, attr)
        raise AttributeError(f"module 'orchestrator' has no attribute {name!r}")

    def __setattr__(self, name: str, value) -> None:
        if name in _STATE_ATTRS:
            setattr(_state, _STATE_ATTRS[name], value)
            return
        if name in _MODULE_ATTRS:
            mod, attr = _MODULE_ATTRS[name]
            setattr(mod, attr, value)
            return
        super().__setattr__(name, value)


if __name__ != "__main__":
    _self = sys.modules[__name__]
    _self.__class__ = _OrchestratorFacade

__all__ = ["app", "create_app", "lifespan"]


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False, log_level="warning")
