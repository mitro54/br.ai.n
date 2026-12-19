"""Unified Desktop node status & reachability state for badges and Control Plane."""

from __future__ import annotations

import time
from typing import Any

from cortex.brainstem import vram
from cortex.prefrontal.state import state


async def get_node_status(pipeline_active: bool = False) -> dict[str, Any]:
    """Return structured live node state for Online/Busy/Offline badges and /health."""
    loaded = await vram.get_loaded_models()
    comfy_busy = await vram.is_comfy_active()

    if pipeline_active:
        status = "building"
    elif comfy_busy:
        status = "generating_image"
    elif state.gpu_lock.locked():
        status = state.active_activity if state.active_activity != "idle" else "generating"
    else:
        status = "online_idle"

    return {
        "node": "desktop",
        "status": status,
        "busy": status != "online_idle",
        "active_model": state.active_model,
        "loaded_models": loaded,
        "expert_warm": time.time() < state.expert_warm_until,
        "expert_mode": state.expert_mode,
        "vram_locked": state.vram_locked,
        "gpu_lock_held": state.gpu_lock.locked(),
        "timestamp": int(time.time()),
    }
