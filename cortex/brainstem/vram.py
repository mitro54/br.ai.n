"""GPU/VRAM orchestration, ComfyUI coordination, and periodic idle sweeps."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time

import httpx

from cortex.prefrontal.state import state
from cortex.synapses.llamacpp import stop_llamacpp_server
from cortex.synapses.registry import (
    EXPERT_CONFIG,
    ROUTER_CONFIG,
    ROUTER_MODEL,
    get_base_url,
    resolve_config,
)

logger = logging.getLogger("Bob-Orchestrator")

COMFYUI_URL = "http://localhost:8188"


async def get_loaded_models() -> list[str]:
    """Query all configured providers to identify models currently in VRAM."""
    loaded: list[str] = []
    checked_ollama_urls: set[str] = set()

    for cfg in (EXPERT_CONFIG, ROUTER_CONFIG):
        provider = cfg.get("provider", "ollama")
        base_url = get_base_url(cfg)

        if provider == "ollama" and base_url not in checked_ollama_urls:
            checked_ollama_urls.add(base_url)
            try:
                if state.http_client is not None:
                    resp = await state.http_client.get(f"{base_url}/api/ps", timeout=2.0)
                    if resp.status_code == 200:
                        models = resp.json().get("models", [])
                        loaded.extend([m.get("name", "") for m in models])
            except (httpx.HTTPError, OSError, ValueError):
                pass

        elif provider == "lmstudio":
            try:
                proc = await asyncio.create_subprocess_exec(
                    "lms", "ps",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                if cfg["model"] in stdout.decode():
                    loaded.append(cfg["model"])
            except (asyncio.SubprocessError, OSError):
                pass

    for model_name, proc in list(state.managed_processes.items()):
        if proc.poll() is None:
            loaded.append(model_name)
        else:
            del state.managed_processes[model_name]

    return loaded


async def force_unload(model_name: str) -> None:
    """Unload a model using the appropriate provider method."""
    config = resolve_config(model_name)
    provider = config.get("provider", "ollama")
    base_url = get_base_url(config)

    try:
        if provider == "ollama":
            logger.info(f"Unloading model (Ollama): {model_name}")
            if state.http_client is not None:
                await state.http_client.post(
                    f"{base_url}/api/generate",
                    json={"model": model_name, "keep_alive": 0},
                    timeout=5.0,
                )
        elif provider == "lmstudio":
            logger.info(f"Unloading model (LM Studio): {model_name}")
            proc = await asyncio.create_subprocess_exec(
                "lms", "unload", model_name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
        elif provider == "llamacpp":
            logger.info(f"Unloading model (llama.cpp): {model_name}")
            await stop_llamacpp_server(config)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Failed to unload {model_name}: {e}")


async def verified_unload(model_name: str, max_wait: float = 3.0) -> bool:
    """Attempt to unload a model and verify its removal through short polling."""
    config = resolve_config(model_name)
    provider = config.get("provider", "ollama")

    if provider == "ollama":
        base_url = get_base_url(config)
        try:
            if state.http_client is not None:
                resp = await state.http_client.get(f"{base_url}/api/ps", timeout=2.0)
                if resp.status_code == 200:
                    models = resp.json().get("models", [])
                    names = [m.get("name", "") for m in models]
                    if not any(model_name in m for m in names):
                        return True
        except (httpx.HTTPError, OSError, ValueError):
            pass

        await force_unload(model_name)

        deadline = time.time() + max_wait
        while time.time() < deadline:
            await asyncio.sleep(0.4)
            try:
                if state.http_client is not None:
                    resp = await state.http_client.get(f"{base_url}/api/ps", timeout=2.0)
                    if resp.status_code == 200:
                        models = resp.json().get("models", [])
                        names = [m.get("name", "") for m in models]
                        if not any(model_name in m for m in names):
                            return True
            except (httpx.HTTPError, OSError, ValueError):
                pass

        logger.warning(f"{model_name} persistent in VRAM after {max_wait}s; continuing.")
        return False

    await force_unload(model_name)
    await asyncio.sleep(0.5)
    return True


async def sweep_vram_for_expert() -> None:
    """Remove Router model before loading Expert model to avoid VRAM fragmentation."""
    loaded = await get_loaded_models()
    if any(ROUTER_MODEL in m for m in loaded):
        logger.info("Sweeping VRAM for Expert model load.")
        await verified_unload(ROUTER_MODEL)


async def sweep_vram_for_target(target_config: dict) -> None:
    """Unload conflicting models before loading `target_config`."""
    target_provider = target_config.get("provider", "ollama")
    target_model = target_config.get("model", "")

    if target_provider != "llamacpp":
        for m_name in list(state.managed_processes.keys()):
            logger.info(f"VRAM Swap: Stopping llama-server ({m_name}) before loading {target_model}.")
            await stop_llamacpp_server({"model": m_name})

    ollama_url = get_base_url(ROUTER_CONFIG)
    try:
        if state.http_client is not None:
            resp = await state.http_client.get(f"{ollama_url}/api/ps", timeout=3.0)
            if resp.status_code == 200:
                for item in resp.json().get("models", []):
                    loaded_name = item.get("name", "")
                    if not loaded_name:
                        continue
                    if target_provider == "ollama" and (
                        loaded_name == target_model or loaded_name.split(":")[0] == target_model.split(":")[0]
                    ):
                        continue
                    logger.info(f"VRAM Swap: Unloading Ollama model {loaded_name} before loading {target_model}.")
                    await verified_unload(loaded_name)
    except (httpx.HTTPError, OSError, ValueError):
        pass

    if await is_comfy_reachable() and not await is_comfy_active():
        await free_comfyui()


async def unload_all_llms_for_comfyui() -> None:
    """Unload all LLM experts so ComfyUI has a clean 24GB VRAM budget."""
    state.expert_warm_until = 0.0

    for m_name in list(state.managed_processes.keys()):
        logger.info(f"Image Gen VRAM Guard: Stopping llama-server ({m_name}) for ComfyUI.")
        await stop_llamacpp_server({"model": m_name})

    ollama_url = get_base_url(ROUTER_CONFIG)
    try:
        if state.http_client is not None:
            resp = await state.http_client.get(f"{ollama_url}/api/ps", timeout=3.0)
            if resp.status_code == 200:
                for item in resp.json().get("models", []):
                    loaded_name = item.get("name", "")
                    if loaded_name:
                        logger.info(f"Image Gen VRAM Guard: Unloading Ollama model {loaded_name} for ComfyUI.")
                        await verified_unload(loaded_name)
    except (httpx.HTTPError, OSError, ValueError):
        pass


def is_image_tool_call_name(name: str) -> bool:
    """Detect Open WebUI / agent image generation or editing tool calls."""
    lower = (name or "").lower()
    return any(kw in lower for kw in ("generate_image", "image_gen", "create_image", "edit_image", "comfy"))


async def free_comfyui() -> None:
    """Signal ComfyUI to clear models and release system/video memory."""
    try:
        if state.http_client is not None:
            await state.http_client.post(
                f"{COMFYUI_URL}/free",
                json={"unload_models": True, "free_memory": True},
                timeout=httpx.Timeout(2.0, connect=0.3),
            )
    except (httpx.HTTPError, OSError):
        pass


async def periodic_cleanup() -> None:
    """Background loop sweeping memory every 5 minutes when idle."""
    while True:
        try:
            await asyncio.sleep(300)
            if not await is_comfy_active() and not state.gpu_lock.locked():
                logger.info("Periodic idle cleanup triggered.")
                await free_comfyui()

                if not state.vram_locked and time.time() > state.expert_warm_until:
                    for m_name, proc in list(state.managed_processes.items()):
                        if proc.poll() is None:
                            logger.info(f"Expert warm period expired. Auto-stopping llama-server for {m_name}.")
                            await stop_llamacpp_server({"model": m_name})
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            logger.error(f"Cleanup Task Error: {e}")
            await asyncio.sleep(60)


async def is_comfy_reachable() -> bool:
    """Fast check whether ComfyUI is listening locally."""
    try:
        if state.http_client is None:
            return False
        resp = await state.http_client.get(f"{COMFYUI_URL}/queue", timeout=httpx.Timeout(0.5, connect=0.25))
        return resp.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


async def is_comfy_active() -> bool:
    """Check the ComfyUI queue for active or pending generation jobs."""
    try:
        if state.http_client is None:
            return False
        resp = await state.http_client.get(f"{COMFYUI_URL}/queue", timeout=httpx.Timeout(1.0, connect=0.25))
        if resp.status_code == 200:
            data = resp.json()
            return len(data.get("queue_running", [])) > 0 or len(data.get("queue_pending", [])) > 0
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return False


async def get_comfy_history_count() -> int:
    """Retrieve total number of completed prompts from ComfyUI history."""
    try:
        if state.http_client is None:
            return 0
        resp = await state.http_client.get(f"{COMFYUI_URL}/history", timeout=2.0)
        if resp.status_code == 200:
            return len(resp.json())
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return 0


async def shutdown_all_experts() -> int:
    """Terminate all managed expert processes and sweep stray llama-server instances."""
    state.expert_warm_until = 0.0
    state.vram_locked = False
    state.active_activity = "idle"
    state.active_model = None

    killed_count = 0
    for model_name, proc in list(state.managed_processes.items()):
        if proc.poll() is None:
            logger.info(f"Shutting down managed process for {model_name}...")
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 5)
            except (subprocess.SubprocessError, OSError):
                proc.kill()
                try:
                    await asyncio.to_thread(proc.wait, 5)
                except (subprocess.SubprocessError, OSError):
                    pass
            killed_count += 1

        state.managed_processes.pop(model_name, None)
        state.managed_cmds.pop(model_name, None)
        state.llamacpp_startup_errors.pop(model_name, None)
        if model_name in state.llamacpp_ready_events:
            state.llamacpp_ready_events[model_name].clear()

    try:
        subprocess.run(["killall", "-9", "llama-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)  # noqa: ASYNC221
        logger.info("VRAM Cleanup: Executed killall -9 llama-server sweep.")
    except (subprocess.SubprocessError, OSError):
        pass

    logger.info(f"VRAM Cleanup: Terminated {killed_count} tracked expert processes.")
    return killed_count
