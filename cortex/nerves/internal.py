"""Internal management & health endpoints (/health, /v1/shutdown_expert, /internal/model/*)."""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.brainstem import vram
from cortex.prefrontal.state import state
from cortex.synapses.llamacpp import provider_load, stop_llamacpp_server
from cortex.synapses.registry import docker_to_host_url

logger = logging.getLogger("Bob-Orchestrator")

router = APIRouter()


@router.get("/health")
async def health_check():
    """Debug & liveness state."""
    loaded = await vram.get_loaded_models()
    return JSONResponse(content={
        "loaded_models": loaded,
        "expert_warm": time.time() < state.expert_warm_until,
        "expert_mode": state.expert_mode,
        "vram_locked": state.vram_locked,
        "gpu_lock_held": state.gpu_lock.locked(),
    })


@router.post("/v1/shutdown_expert")
async def shutdown_expert():
    """Explicitly shutdown any managed expert processes and release VRAM."""
    killed_count = await vram.shutdown_all_experts()
    return JSONResponse(content={"status": "ok", "processes_killed": killed_count})


@router.post("/internal/model/load")
async def internal_model_load(request: Request):
    """Load a model for a given provider config. Called by distill.py from inside Docker."""
    try:
        config = await request.json()
        if "base_url" in config:
            config["base_url"] = docker_to_host_url(config["base_url"])
        async with state.gpu_lock:
            await provider_load(config)
        return JSONResponse(content={"status": "ok"})
    except Exception as e:  # noqa: BLE001
        logger.error(f"Internal model load failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/internal/model/unload")
async def internal_model_unload(request: Request):
    """Unload a model for a given provider config. Called by distill.py from inside Docker."""
    try:
        config = await request.json()
        if "base_url" in config:
            config["base_url"] = docker_to_host_url(config["base_url"])
        model_name = config.get("model", "")
        provider = config.get("provider", "ollama")

        if provider == "ollama":
            base_url = config.get("base_url", "http://localhost:11434")
            try:
                if state.http_client is not None:
                    await state.http_client.post(
                        f"{base_url}/api/generate",
                        json={"model": model_name, "keep_alive": 0},
                        timeout=5.0,
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Internal Ollama unload failed: {e}")
        elif provider == "lmstudio":
            proc = await asyncio.create_subprocess_exec(
                "lms", "unload", model_name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
        elif provider == "llamacpp":
            await stop_llamacpp_server(config)

        return JSONResponse(content={"status": "ok"})
    except Exception as e:  # noqa: BLE001
        logger.error(f"Internal model unload failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})
