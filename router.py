"""Backward-compatible entrypoint and module facade for the Pi Edge Router (`cortex.edge`).

The Raspberry Pi Edge Router now lives in the modular `cortex.edge` package:
- `cortex.edge.state`      - Configuration constants, runtime state, and disk caches
- `cortex.edge.wol`        - Desktop health monitor, Wake-on-LAN, GUI guard, and SSH startup
- `cortex.edge.triage`     - Fast classification, local Pi LLM triage, and response formatters
- `cortex.edge.forwarding` - Local Ollama stream, Pi paid-cloud dispatch, wake gating, and Desktop proxy
- `cortex.edge.routes`     - FastAPI composition root, Dashboard fallback, and control/relay routes

This shim preserves 100% compatibility with `uvicorn router:app`, `python router.py`,
and all existing tests (including live attribute mutations and `patch.object(router, ...)`).
"""

from __future__ import annotations

import asyncio
import sys
import types

from cortex.edge import forwarding as _forwarding
from cortex.edge import routes as _edge_routes
from cortex.edge import state as _state
from cortex.edge import triage as _triage
from cortex.edge import wol as _wol
from cortex.edge.routes import app, create_app, lifespan

logger = _state.logger

# Live runtime state attributes (always read/written directly on cortex.edge.state)
_LIVE_STATE_ATTRS: frozenset[str] = frozenset(
    {
        "http_client",
        "_desktop_online",
        "_last_desktop_check",
        "_desktop_check_interval",
        "_expert_warm_until",
        "_wake_lock",
    }
)

# Config constants & functions forwarded to their owning module (also bound in globals so
# unittest.mock.patch.object sees local=True and restores original values cleanly on exit).
_FORWARDED_ATTRS: dict[str, tuple[types.ModuleType, str]] = {
    "ROUTER_PORT": (_state, "ROUTER_PORT"),
    "ROUTER_MODEL": (_state, "ROUTER_MODEL"),
    "ROUTER_OLLAMA_URL": (_state, "ROUTER_OLLAMA_URL"),
    "ROUTER_CTX": (_state, "ROUTER_CTX"),
    "DESKTOP_IP": (_state, "DESKTOP_IP"),
    "DESKTOP_PORT": (_state, "DESKTOP_PORT"),
    "DESKTOP_ORCHESTRATOR_URL": (_state, "DESKTOP_ORCHESTRATOR_URL"),
    "WAKER_URL": (_state, "WAKER_URL"),
    "WAKER_TOKEN": (_state, "WAKER_TOKEN"),
    "HUMAN_BODY_URL": (_state, "HUMAN_BODY_URL"),
    "HUMAN_BUS_TOKEN": (_state, "HUMAN_BUS_TOKEN"),
    "PI_PAID_OFFLINE_FALLBACK": (_state, "PI_PAID_OFFLINE_FALLBACK"),
    "DESKTOP_SSH_USER": (_state, "DESKTOP_SSH_USER"),
    "DESKTOP_SSH_HOST": (_state, "DESKTOP_SSH_HOST"),
    "DESKTOP_WORKSPACE_DIR": (_state, "DESKTOP_WORKSPACE_DIR"),
    "WOL_BOOT_WAIT": (_state, "WOL_BOOT_WAIT"),
    "WOL_HEALTH_TIMEOUT": (_state, "WOL_HEALTH_TIMEOUT"),
    "WOL_POLL_INTERVAL": (_state, "WOL_POLL_INTERVAL"),
    "KILL_GUI_ON_WAKE": (_state, "KILL_GUI_ON_WAKE"),
    "COMPLEXITY_THRESHOLD": (_state, "COMPLEXITY_THRESHOLD"),
    "MODELS_CACHE_PATH": (_state, "MODELS_CACHE_PATH"),
    "SYNC_SNAPSHOT_PATH": (_state, "SYNC_SNAPSHOT_PATH"),
    "_get_wake_lock": (_state, "_get_wake_lock"),
    "_is_expert_warm": (_state, "_is_expert_warm"),
    "_set_expert_warm": (_state, "_set_expert_warm"),
    "_human_headers": (_state, "_human_headers"),
    "_load_cached_models": (_state, "_load_cached_models"),
    "_save_cached_models": (_state, "_save_cached_models"),
    "_load_cached_sync_snapshot": (_state, "_load_cached_sync_snapshot"),
    "_save_cached_sync_snapshot": (_state, "_save_cached_sync_snapshot"),
    "_desktop_health_monitor": (_wol, "_desktop_health_monitor"),
    "_refresh_desktop_models_cache": (_wol, "_refresh_desktop_models_cache"),
    "_refresh_desktop_sync_snapshot": (_wol, "_refresh_desktop_sync_snapshot"),
    "_check_desktop_health": (_wol, "_check_desktop_health"),
    "is_desktop_online": (_wol, "is_desktop_online"),
    "_send_wol": (_wol, "_send_wol"),
    "_kill_desktop_gui": (_wol, "_kill_desktop_gui"),
    "_start_desktop_services": (_wol, "_start_desktop_services"),
    "ensure_desktop_ready": (_wol, "ensure_desktop_ready"),
    "_extract_message_text": (_triage, "_extract_message_text"),
    "_is_bob_auto": (_triage, "_is_bob_auto"),
    "_parse_explicit_paid_model": (_triage, "_parse_explicit_paid_model"),
    "analyze_request": (_triage, "analyze_request"),
    "_classify_request": (_triage, "_classify_request"),
    "_silent_response": (_triage, "_silent_response"),
    "_command_response": (_triage, "_command_response"),
    "_error_chunk": (_triage, "_error_chunk"),
    "_proxy_stream_local": (_forwarding, "_proxy_stream_local"),
    "_proxy_stream_desktop": (_forwarding, "_proxy_stream_desktop"),
    "_handle_locally": (_forwarding, "_handle_locally"),
    "_try_paid_model_on_pi": (_forwarding, "_try_paid_model_on_pi"),
    "_evaluate_wake_desktop_policy": (_forwarding, "_evaluate_wake_desktop_policy"),
    "_forward_to_desktop": (_forwarding, "_forward_to_desktop"),
    "_is_allowed_human_subpath": (_edge_routes, "_is_allowed_human_subpath"),
    "_verify_relay_auth": (_edge_routes, "_verify_relay_auth"),
    "dashboard_desktop_fallback": (_edge_routes, "dashboard_desktop_fallback"),
    "list_models": (_edge_routes, "list_models"),
    "show_model": (_edge_routes, "show_model"),
    "health_check": (_edge_routes, "health_check"),
    "control_status": (_edge_routes, "control_status"),
    "relay_telegram_notification": (_edge_routes, "relay_telegram_notification"),
    "control_human_proxy": (_edge_routes, "control_human_proxy"),
    "control_universal_proxy": (_edge_routes, "control_universal_proxy"),
    "wake_desktop_endpoint": (_edge_routes, "wake_desktop_endpoint"),
    "route_request": (_edge_routes, "route_request"),
}

for _name in _LIVE_STATE_ATTRS:
    globals()[_name] = getattr(_state, _name)

for _name, (_mod, _attr) in _FORWARDED_ATTRS.items():
    globals()[_name] = getattr(_mod, _attr)


class _RouterFacade(types.ModuleType):
    """Transparent facade keeping legacy `router.<attr>` reads & writes synced with `cortex.edge`."""

    def __getattribute__(self, name: str):
        if name in _LIVE_STATE_ATTRS:
            return getattr(_state, name)
        return super().__getattribute__(name)

    def __getattr__(self, name: str):
        if name in _LIVE_STATE_ATTRS:
            return getattr(_state, name)
        if name in _FORWARDED_ATTRS:
            mod, attr = _FORWARDED_ATTRS[name]
            return getattr(mod, attr)
        raise AttributeError(f"module 'router' has no attribute {name!r}")

    def __setattr__(self, name: str, value) -> None:
        if name in _LIVE_STATE_ATTRS:
            setattr(_state, name, value)
            super().__setattr__(name, value)
            return
        if name in _FORWARDED_ATTRS:
            mod, attr = _FORWARDED_ATTRS[name]
            setattr(mod, attr, value)
            super().__setattr__(name, value)
            return
        super().__setattr__(name, value)


if __name__ != "__main__":
    _self = sys.modules[__name__]
    _self.__class__ = _RouterFacade

__all__ = ["app", "asyncio", "create_app", "lifespan"]


if __name__ == "__main__":
    import uvicorn

    logger.info("Starting Router Node on port %s", _state.ROUTER_PORT)
    logger.info("Local model: %s via %s", _state.ROUTER_MODEL, _state.ROUTER_OLLAMA_URL)
    logger.info("Desktop: %s", _state.DESKTOP_ORCHESTRATOR_URL)
    logger.info("Waker service: %s", _state.WAKER_URL)
    uvicorn.run(app, host="0.0.0.0", port=_state.ROUTER_PORT, reload=False, log_level="warning")
