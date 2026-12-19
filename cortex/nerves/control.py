"""Control Plane API (/api/v1/control/*) — Desktop source-of-truth, host control, scanner & SSE."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from cortex import __version__
from cortex.brainstem import host
from cortex.brainstem.status import get_node_status
from cortex.cerebellum.pipeline import is_pipeline_active
from cortex.prefrontal.config import get_config
from cortex.prefrontal.scanner import scan_hardware_and_models
from cortex.synapses.registry import (
    discover_local_ggufs,
    discover_ollama_models,
    load_models_registry,
)

router = APIRouter(prefix="/api/v1/control", tags=["control"])


@router.get("/status")
async def control_status():
    """Return structured Online/Busy/Offline status + GPU & GUI state."""
    pipeline_running = await is_pipeline_active()
    payload = await get_node_status(pipeline_active=pipeline_running)
    payload["version"] = __version__
    return JSONResponse(content=payload)


@router.get("/events")
async def control_events(request: Request):
    """SSE stream pushing live status snapshots for Dashboard & VS Code badges."""
    async def _event_stream():
        last_fingerprint = ""
        try:
            while True:
                if await request.is_disconnected():
                    break
                pipeline_running = await is_pipeline_active()
                payload = await get_node_status(pipeline_active=pipeline_running)
                payload["version"] = __version__
                # Emit immediately on change or heartbeat every cycle
                fingerprint = json.dumps({k: v for k, v in payload.items() if k != "timestamp"}, sort_keys=True)
                event_name = "status" if fingerprint != last_fingerprint else "heartbeat"
                last_fingerprint = fingerprint
                yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n".encode()
                await asyncio.sleep(3.0)
        except asyncio.CancelledError:
            return

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


@router.get("/config")
async def control_config():
    """Return sanitized `brain.toml` configuration (zero secrets exposed)."""
    cfg = get_config()
    return JSONResponse(content=cfg.to_public_snapshot())


@router.get("/sync-snapshot")
async def control_sync_snapshot():
    """Return a read-only Desktop snapshot for the Pi Router to cache locally."""
    cfg = get_config()
    registry = load_models_registry()
    pipeline_running = await is_pipeline_active()
    node_status = await get_node_status(pipeline_active=pipeline_running)

    model_names: list[str] = ["Bob"]
    seen = {"bob"}
    for preset_name in registry.get("presets", {}):
        if preset_name.lower() not in seen:
            seen.add(preset_name.lower())
            model_names.append(preset_name)
    for om in await discover_ollama_models(registry):
        name = om.get("name", "")
        if name and name.lower() not in seen:
            seen.add(name.lower())
            model_names.append(name)
    for gguf_label in discover_local_ggufs(registry):
        if gguf_label.lower() not in seen:
            seen.add(gguf_label.lower())
            model_names.append(gguf_label)

    return JSONResponse(content={
        "version": __version__,
        "synced_at": int(time.time()),
        "source_of_truth": "desktop",
        "status": node_status,
        "models": model_names,
        "config": cfg.to_public_snapshot(),
    })


@router.get("/host/gui")
async def control_host_gui_status():
    """Inspect whether the Ubuntu desktop display manager (gdm3) is active."""
    return JSONResponse(content=await host.get_gui_status())


@router.post("/host/gui/start")
async def control_host_gui_start():
    """Start gdm3 to turn the desktop screen back on."""
    result = await host.start_gui()
    status_code = 200 if result.get("ok") else 500
    return JSONResponse(status_code=status_code, content=result)


@router.post("/host/gui/stop")
async def control_host_gui_stop(request: Request):
    """Stop gdm3 to free VRAM (guarded against killing active logged-in desktop sessions)."""
    force = False
    try:
        body = await request.json()
        if isinstance(body, dict):
            force = bool(body.get("force", False))
    except (ValueError, UnicodeDecodeError):
        pass
    result = await host.stop_gui(force=force)
    if result.get("blocked_by_user_session"):
        return JSONResponse(status_code=409, content=result)
    status_code = 200 if result.get("ok") else 500
    return JSONResponse(status_code=status_code, content=result)


@router.post("/host/shutdown")
async def control_host_shutdown(request: Request):
    """Cleanly unload models and power off the Desktop PC (guarded when busy/building)."""
    force = False
    try:
        body = await request.json()
        if isinstance(body, dict):
            force = bool(body.get("force", False))
    except (ValueError, UnicodeDecodeError):
        pass
    pipeline_running = await is_pipeline_active()
    result = await host.shutdown_host(force=force, pipeline_active=pipeline_running)
    if result.get("blocked"):
        return JSONResponse(status_code=409, content=result)
    status_code = 200 if result.get("ok") else 500
    return JSONResponse(status_code=status_code, content=result)


@router.get("/hardware/scan")
async def control_hardware_scan():
    """Scan GPU VRAM, RAM, and GGUF models to recommend safe ctx_size & KV settings."""
    report = await scan_hardware_and_models()
    return JSONResponse(content=report)
