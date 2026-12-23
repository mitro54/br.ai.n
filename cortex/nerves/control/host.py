"""Host, hardware, status SSE, config & Pi sync-snapshot routes (`/api/v1/control`)."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from cortex import __version__
from cortex.brainstem import host
from cortex.brainstem.scanner import scan_hardware_and_models
from cortex.brainstem.status import get_node_status
from cortex.cerebellum import runner
from cortex.cerebellum.pipeline import is_pipeline_active
from cortex.nerves.human_adapter import human_adapter
from cortex.prefrontal.config import get_config, save_config
from cortex.prefrontal.secrets import assert_no_inline_secrets
from cortex.synapses.registry import (
    discover_local_ggufs,
    discover_ollama_models,
    load_models_registry,
)

router = APIRouter()


@router.get("/status")
async def control_status():
    """Return structured Online/Busy/Offline status + GPU & GUI state."""
    pipeline_running = runner.build_runner.any_running() or await is_pipeline_active()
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
                pipeline_running = runner.build_runner.any_running() or await is_pipeline_active()
                payload = await get_node_status(pipeline_active=pipeline_running)
                payload["version"] = __version__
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


@router.patch("/config")
async def control_patch_config(request: Request):
    """Update non-secret `paths`, `hardware`, `builder`, or safe `models` settings in `brain.toml`."""
    try:
        updates = await request.json()
        if not isinstance(updates, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
        assert_no_inline_secrets(updates)

        cfg = get_config()
        safe_model_fields = {
            "default_expert",
            "router_model",
            "auto_discover_ollama",
            "auto_discover_gguf_dir",
            "auto_discover_gguf_dirs",
        }
        for section_name in ("paths", "hardware", "builder", "models"):
            sec_updates = updates.get(section_name)
            if not isinstance(sec_updates, dict):
                continue
            target_sec = getattr(cfg, section_name)
            allowed_fields = safe_model_fields if section_name == "models" else set(type(target_sec).model_fields.keys())
            for k, v in sec_updates.items():
                if k not in allowed_fields:
                    raise ValueError(f"Unknown or disallowed field '{section_name}.{k}'.")
                if section_name == "models" and k == "auto_discover_gguf_dirs":
                    if not isinstance(v, list) or len(v) > 16:
                        raise ValueError("models.auto_discover_gguf_dirs must be a list of at most 16 directories.")
                    cleaned_dirs: list[str] = []
                    for item in v:
                        s = str(item or "").strip()
                        if "\x00" in s or "\n" in s or "\r" in s:
                            raise ValueError("Invalid control character in GGUF directory path.")
                        if s and s not in cleaned_dirs:
                            cleaned_dirs.append(s)
                    v = cleaned_dirs
                elif section_name == "models" and k in ("auto_discover_gguf_dir", "default_expert", "router_model"):
                    s = str(v or "").strip()
                    if "\x00" in s or "\n" in s or "\r" in s:
                        raise ValueError(f"Invalid control character in models.{k}.")
                    v = s
                setattr(target_sec, k, v)

        cfg = type(cfg).model_validate(cfg.model_dump())
        save_config(cfg)
        return JSONResponse(content=cfg.to_public_snapshot())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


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
    pipeline_running = runner.build_runner.any_running() or await is_pipeline_active()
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


@router.post("/models/benchmark")
async def control_benchmark_model(request: Request):
    """Run a fast 3-check isolated readiness benchmark on any selected local or paid model."""
    from cortex.synapses.model_bench import run_model_readiness_benchmark

    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"ok": False, "error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid JSON body."})

    model = str(body.get("model") or "").strip()
    if not model:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Field 'model' is required."})
    cfg = get_config()
    local_base = f"http://127.0.0.1:{cfg.node.port}"
    res = await run_model_readiness_benchmark(model, base_url=local_base, timeout_s=90.0)
    return JSONResponse(status_code=200 if res.get("ok") else 502, content=res)


@router.post("/host/vram/free")
async def control_host_free_vram():
    """Immediately unload all active local LLM models and release ComfyUI GPU cache."""
    import contextlib

    from cortex.brainstem import status as status_mod
    from cortex.brainstem import vram
    from cortex.prefrontal.state import state

    unloaded: list[str] = []
    async with state.gpu_lock:
        loaded = await vram.get_loaded_models()
        for model_name in loaded:
            if not model_name:
                continue
            await vram.verified_unload(model_name)
            unloaded.append(model_name)
        state.active_model = None
        if state.http_client is not None:
            with contextlib.suppress(Exception):
                await state.http_client.post(
                    f"{vram.COMFYUI_URL}/free",
                    json={"unload_models": True, "free_memory": True},
                    timeout=3.0,
                )
    gpu = await status_mod.query_gpu_metrics()
    free_gb = f"{gpu['vram_free_mb'] / 1024:.1f} GB free" if gpu else "VRAM sweep complete"
    msg = (
        f"Freed VRAM: unloaded {', '.join(unloaded)} ({free_gb})."
        if unloaded
        else f"No active models were loaded ({free_gb})."
    )
    return JSONResponse(content={"ok": True, "unloaded": unloaded, "gpu": gpu, "message": msg})


@router.get("/body")
async def control_human_body_status():
    """Return `br.ai.n`'s zero-config `hu.ma.n` Body connection state (standalone vs attached)."""
    return JSONResponse(content=human_adapter.status_snapshot())


@router.post("/body/invoke")
async def control_human_body_invoke(request: Request):
    """Invoke an attached `hu.ma.n` organ capability live via the Body RPC Push Bus."""
    from cortex.prefrontal.secrets import redact_secrets_in_text

    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    capability = str(body.get("capability", "")).strip()
    if not capability:
        return JSONResponse(status_code=400, content={"error": "Missing 'capability'."})
    try:
        res = await human_adapter.invoke_organ_capability(
            capability,
            payload=body.get("payload") or {},
            turn_id=body.get("turn_id"),
            timeout_s=float(body.get("timeout_s", 60.0)),
        )
        return JSONResponse(content=res)
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"error": redact_secrets_in_text(str(exc))})
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"error": redact_secrets_in_text(str(exc))})


@router.post("/notify/telegram")
async def control_notify_telegram(request: Request):
    """Send a proactive text message and/or synthesized voice note to the owner via Telegram.

    If `TELEGRAM_BOT_TOKEN` is not set locally on Desktop, automatically relays through
    `PI_ROUTER_URL/api/v1/relay/telegram` so Telegram secrets stay strictly on the always-on Pi.
    """
    import base64
    import binascii
    import os

    from cortex.nerves.human_adapter import MAX_TELEGRAM_AUDIO_B64_CHARS
    from cortex.nerves.telegram_bot import send_telegram_notification
    from cortex.prefrontal.secrets import redact_secrets_in_text, resolve_secret
    from cortex.prefrontal.state import state

    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"ok": False, "error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid JSON body."})
    text = str(body.get("text", "")).strip()
    speak = bool(body.get("speak", False))
    audio_b64 = str(body.get("audio_b64", "")).strip()
    language = str(body.get("language", "auto")).strip()
    voice_filename = str(body.get("voice_filename", "hu_ma_n.ogg"))
    if len(audio_b64) > MAX_TELEGRAM_AUDIO_B64_CHARS:
        return JSONResponse(status_code=413, content={"ok": False, "error": "audio_b64 exceeds 10 MiB limit."})
    audio_bytes: bytes | None = None
    if audio_b64:
        try:
            audio_bytes = base64.b64decode(audio_b64, validate=True)
        except (ValueError, binascii.Error):
            return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid base64 audio_b64."})

    if speak and audio_bytes is None and text:
        try:
            tts_res = await human_adapter.invoke_organ_capability(
                "audio.speak",
                payload={"text": text, "language": language},
                timeout_s=30.0,
            )
            b64_out = str((tts_res.get("output") or {}).get("audio_b64", ""))
            if b64_out:
                audio_b64 = b64_out
                audio_bytes = base64.b64decode(b64_out)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"ok": False, "error": f"vo.ic.e TTS failed: {exc}"})

    local_tok = resolve_secret("TELEGRAM_BOT_TOKEN")
    pi_relay_url = os.getenv("PI_ROUTER_URL", "").strip().rstrip("/")
    if not local_tok and pi_relay_url:
        relay_tok = resolve_secret("HUMAN_BUS_TOKEN") or resolve_secret("WAKER_TOKEN") or ""
        headers = {"X-Human-Bus-Token": relay_tok} if relay_tok else {}
        try:
            client = state.http_client
            if client is not None:
                resp = await client.post(
                    f"{pi_relay_url}/api/v1/relay/telegram",
                    json={"text": text, "audio_b64": audio_b64, "voice_filename": voice_filename},
                    headers=headers,
                    timeout=20.0,
                )
                return JSONResponse(status_code=resp.status_code, content=resp.json())
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"ok": False, "error": redact_secrets_in_text(f"Pi Telegram relay failed: {exc}")})

    res = await send_telegram_notification(
        text=text,
        audio_bytes=audio_bytes,
        voice_filename=voice_filename,
    )
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


@router.api_route("/human/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
async def control_human_proxy(subpath: str, request: Request):
    """Proxy allowlisted `hu.ma.n` Body policy/approval/status APIs for the Dashboard."""
    from cortex.nerves.human_adapter import (
        MAX_HUMAN_PROXY_BODY_BYTES,
        is_allowed_human_subpath,
    )

    if not is_allowed_human_subpath(subpath, method=request.method):
        return JSONResponse(status_code=400, content={"error": "Disallowed hu.ma.n subpath or method."})
    clean_sub = subpath.strip("/")

    client = human_adapter._build_client()
    if client is None:
        return JSONResponse(
            status_code=503,
            content={"error": "hu.ma.n Body is not running or HUMAN_BODY_URL is not configured."},
        )

    qs = f"?{request.url.query}" if request.url.query else ""
    body_json = None
    if request.method in ("POST", "PUT"):
        try:
            raw_bytes = await request.body()
            if len(raw_bytes) > MAX_HUMAN_PROXY_BODY_BYTES:
                return JSONResponse(status_code=413, content={"error": "Proxy request body exceeds 256 KiB limit."})
            body_json = json.loads(raw_bytes) if raw_bytes else {}
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    try:
        async with client:
            if body_json is not None:
                resp = await client.request(request.method, f"/{clean_sub}{qs}", json=body_json, timeout=10.0)
            else:
                resp = await client.request(request.method, f"/{clean_sub}{qs}", timeout=10.0)
            ctype = resp.headers.get("content-type", "application/json")
            if "application/json" in ctype:
                return JSONResponse(status_code=resp.status_code, content=resp.json())
            return JSONResponse(status_code=resp.status_code, content={"text": resp.text})
    except Exception as exc:  # noqa: BLE001
        from cortex.prefrontal.secrets import redact_secrets_in_text

        return JSONResponse(status_code=503, content={"error": redact_secrets_in_text(f"hu.ma.n Body unreachable: {exc}")})
