"""Unified Desktop node status, GPU telemetry, and reachability state for badges & Control Plane."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from cortex.brainstem import host, vram
from cortex.prefrontal.state import state


async def query_gpu_metrics() -> dict[str, Any] | None:
    """Query live NVIDIA GPU VRAM, temperature, and utilization via nvidia-smi."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi",
            "--query-gpu=name,memory.total,memory.used,memory.free,temperature.gpu,utilization.gpu",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        if proc.returncode != 0 or not stdout.strip():
            return None
        first_line = stdout.decode("utf-8", errors="replace").strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) < 6:
            return None
        total_mb = int(float(parts[1]))
        used_mb = int(float(parts[2]))
        free_mb = int(float(parts[3]))
        return {
            "name": parts[0],
            "vram_total_mb": total_mb,
            "vram_used_mb": used_mb,
            "vram_free_mb": free_mb,
            "vram_used_pct": round((used_mb / total_mb) * 100, 1) if total_mb > 0 else 0.0,
            "temperature_c": int(float(parts[4])),
            "utilization_pct": int(float(parts[5])),
        }
    except (OSError, ValueError, TimeoutError):
        return None


async def get_node_status(pipeline_active: bool = False, include_hardware: bool = True) -> dict[str, Any]:
    """Return structured live node state for Online/Busy/Offline badges and Control Plane."""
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

    payload: dict[str, Any] = {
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

    if include_hardware:
        gpu_info, gui_info = await asyncio.gather(
            query_gpu_metrics(),
            host.get_gui_status(),
        )
        payload["gpu"] = gpu_info
        payload["gui"] = gui_info

    return payload
