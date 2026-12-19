"""Managed llama-server subprocess lifecycle & provider loader."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from urllib.parse import urlparse

import httpx

from cortex.prefrontal.state import state
from cortex.synapses.registry import (
    EXPERT_CTX,
    LLAMACPP_BINARY,
    LLAMACPP_DEFAULT_ARGS,
    expand_config_paths,
)

logger = logging.getLogger("Bob-Orchestrator")


async def provider_load(config: dict) -> None:
    """Ensure a model is loaded and ready for its provider."""
    provider = config.get("provider", "ollama")
    model = config.get("model", "")

    if provider == "ollama":
        return

    if provider == "lmstudio":
        try:
            logger.info(f"LM Studio: Loading {model}...")
            proc = await asyncio.create_subprocess_exec(
                "lms", "load", model, "-y",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await proc.communicate()
            if proc.returncode == 0:
                logger.info(f"LM Studio: Loaded {model}")
            else:
                logger.warning(f"LM Studio: Load may have failed: {stderr.decode().strip()}")
        except FileNotFoundError:
            logger.error("LM Studio: 'lms' CLI not found. Install with: ~/.lmstudio/bin/lms bootstrap")
        except Exception as e:  # noqa: BLE001
            logger.error(f"LM Studio: Load error: {e}")

    elif provider == "llamacpp":
        await start_llamacpp_server(config)


async def start_llamacpp_server(config: dict) -> None:
    """Start a managed llama-server process and wait for readiness (fail-fast on crash)."""
    config = expand_config_paths(config)
    model = config.get("model", "")
    if not model:
        return

    if model not in state.llamacpp_locks:
        state.llamacpp_locks[model] = asyncio.Lock()
    if model not in state.llamacpp_ready_events:
        state.llamacpp_ready_events[model] = asyncio.Event()

    ready_event = state.llamacpp_ready_events[model]

    async with state.llamacpp_locks[model]:
        base_url = config.get("base_url", "http://localhost:8080")
        extra_args = list(config.get("args") or LLAMACPP_DEFAULT_ARGS)
        binary = config.get("binary_path", LLAMACPP_BINARY)

        parsed = urlparse(base_url)
        port = str(parsed.port or 8080)
        host = "0.0.0.0"
        ctx_size = str(config.get("ctx_size", EXPERT_CTX))

        server_args = [
            "--jinja",
            "--slot-prompt-similarity", "0.95",
            "--batch-size", "1024",
            "--ubatch-size", "1024",
        ]

        if "/" in model and not os.path.exists(model):
            cmd = [binary, "-hf", model, "--host", host, "--port", port, "-c", ctx_size, "-np", "1"] + server_args + extra_args
        else:
            cmd = [binary, "-m", model, "--host", host, "--port", port, "-c", ctx_size, "-np", "1"] + server_args + extra_args

        for other_model in list(state.managed_processes.keys()):
            if other_model != model:
                logger.info(f"llama.cpp: Stopping {other_model} to make room for {model}.")
                await stop_llamacpp_server({"model": other_model})

        if model in state.managed_processes:
            proc = state.managed_processes[model]
            same_cmd = state.managed_cmds.get(model) == cmd
            if proc.poll() is None and same_cmd:
                if ready_event.is_set() and not state.llamacpp_startup_errors.get(model):
                    logger.info(f"llama.cpp: {model} is already running and ready.")
                    return
                logger.info(f"llama.cpp: {model} is already starting. Waiting for readiness...")
            else:
                reason = "config changed" if proc.poll() is None else "previous process died"
                logger.info(f"llama.cpp: Restarting {model} ({reason})...")
                await stop_llamacpp_server({"model": model})
                ready_event.clear()

        if model not in state.managed_processes:
            logger.info(f"llama.cpp: Starting: {' '.join(cmd)}")
            state.active_activity = "loading_model"
            state.active_model = model
            ready_event.clear()
            state.llamacpp_startup_errors.pop(model, None)

            env = os.environ.copy()
            if "--flash-attn" not in cmd and "-fa" not in cmd:
                env["LLAMA_ARG_FLASH_ATTN"] = "on"

            with open("llama-server.log", "a") as log_file:  # noqa: ASYNC230
                proc = subprocess.Popen(cmd, env=env, stdout=log_file, stderr=subprocess.STDOUT)  # noqa: ASYNC220
            state.managed_processes[model] = proc
            state.managed_cmds[model] = cmd

            asyncio.create_task(poll_llamacpp_health(model, proc, base_url, ready_event))

    try:
        await asyncio.wait_for(ready_event.wait(), timeout=120.0)
    except TimeoutError:
        state.active_activity = "idle"
        logger.error(f"llama.cpp: Timeout waiting for {model} readiness.")
        raise TimeoutError(f"Model startup timed out: {model}") from None

    startup_error = state.llamacpp_startup_errors.get(model)
    if startup_error:
        state.active_activity = "idle"
        raise RuntimeError(startup_error)

    logger.info(f"llama.cpp: {model} is confirmed ready.")


async def poll_llamacpp_health(model: str, proc: subprocess.Popen, base_url: str, ready_event: asyncio.Event) -> None:
    """Background task to poll a model's health and signal readiness (or early crash)."""
    deadline = time.time() + 120
    while time.time() < deadline:
        if state.managed_processes.get(model) is not proc:
            return

        if proc.poll() is not None:
            msg = (
                f"llama-server for {model} died during startup (code {proc.returncode}). "
                "Check llama-server.log (common cause: CUDA out of memory or invalid args)."
            )
            logger.error(f"llama.cpp: {msg}")
            if state.managed_processes.get(model) is proc:
                state.managed_processes.pop(model, None)
                state.managed_cmds.pop(model, None)
                state.llamacpp_startup_errors[model] = msg
                ready_event.set()
            return

        try:
            if state.http_client is not None:
                resp = await state.http_client.get(f"{base_url}/health", timeout=2.0)
                if state.managed_processes.get(model) is not proc:
                    return
                if resp.status_code == 200:
                    logger.info(f"llama.cpp: Background health-check passed for {model}")
                    state.llamacpp_startup_errors.pop(model, None)
                    ready_event.set()
                    return
        except (httpx.HTTPError, OSError):
            pass
        await asyncio.sleep(0.5)

    logger.error(f"llama.cpp: Background health-check TIMED OUT for {model}")


async def stop_llamacpp_server(config: dict) -> None:
    """Stop a managed llama-server process and free its resources."""
    model = config.get("model", "")
    if model in state.managed_processes:
        proc = state.managed_processes[model]
        if proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 10)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 5)
            logger.info(f"llama.cpp: Stopped {model}")
        del state.managed_processes[model]
    state.managed_cmds.pop(model, None)
    state.llamacpp_startup_errors.pop(model, None)
    if model in state.llamacpp_ready_events:
        state.llamacpp_ready_events[model].clear()
