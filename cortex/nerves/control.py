"""Control Plane API (/api/v1/control/*) — Desktop source-of-truth, host control, scanner & SSE."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from cortex import __version__
from cortex.brainstem import host
from cortex.brainstem.status import get_node_status
from cortex.cerebellum import planner, projects, runner
from cortex.cerebellum.pipeline import is_pipeline_active
from cortex.cerebellum.state import load_project_state
from cortex.cerebellum.telemetry import activity_hub
from cortex.cerebellum.templates import run_out_of_isolation_tests
from cortex.hippocampus import kb_ingest, kb_merge, openwebui_sync
from cortex.hippocampus.kb_store import VALID_KB_KINDS, kb_store
from cortex.hippocampus.openwebui_chats import (
    extract_messages_from_chat,
    openwebui_chat_bridge,
)
from cortex.hippocampus.workspace import (
    get_project_tree,
    get_symbol_skeleton,
    resolve_confined_path,
)
from cortex.prefrontal.config import get_config, save_config
from cortex.prefrontal.scanner import scan_hardware_and_models
from cortex.prefrontal.secrets import (
    assert_no_inline_secrets,
    clear_env_secret,
    set_env_secret,
)
from cortex.prefrontal.state import state as app_state
from cortex.synapses.catalog import (
    refresh_all_provider_catalogs,
    refresh_provider_catalog,
)
from cortex.synapses.paid import PaidProviderError, fetch_provider_models, spend_tracker
from cortex.synapses.registry import (
    discover_local_ggufs,
    discover_ollama_models,
    load_models_registry,
)
from cortex.thalamus.escalation import escalate_blocker
from cortex.thalamus.policy import get_routing_matrix_snapshot, update_routing_settings

router = APIRouter(prefix="/api/v1/control", tags=["control"])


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


@router.patch("/config")
async def control_patch_config(request: Request):
    """Update non-secret `paths`, `hardware`, or `builder` settings in `brain.toml`."""
    try:
        updates = await request.json()
        if not isinstance(updates, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
        assert_no_inline_secrets(updates)

        cfg = get_config()
        for section_name in ("paths", "hardware", "builder"):
            sec_updates = updates.get(section_name)
            if not isinstance(sec_updates, dict):
                continue
            target_sec = getattr(cfg, section_name)
            allowed_fields = set(type(target_sec).model_fields.keys())
            for k, v in sec_updates.items():
                if k not in allowed_fields:
                    raise ValueError(f"Unknown field '{section_name}.{k}'.")
                setattr(target_sec, k, v)

        # Re-validate full schema before saving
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


async def _collect_local_model_names() -> list[str]:
    """Gather all selectable local models (presets, installed Ollama tags, local GGUFs)."""
    registry = load_models_registry()
    names: list[str] = []
    seen: set[str] = set()
    for pname in registry.get("presets", {}):
        if pname.lower() not in seen:
            seen.add(pname.lower())
            names.append(pname)
    for om in await discover_ollama_models(registry):
        n = om.get("name", "")
        if n and n.lower() not in seen:
            seen.add(n.lower())
            names.append(n)
    for gl in discover_local_ggufs(registry):
        if gl.lower() not in seen:
            seen.add(gl.lower())
            names.append(gl)
    return names


@router.get("/routing")
async def control_get_routing():
    """Return subsystem routing policy matrix, per-subsystem model selections, local & paid catalogs."""
    await refresh_all_provider_catalogs(force=False)
    local_models = await _collect_local_model_names()
    return JSONResponse(content=get_routing_matrix_snapshot(local_models=local_models))


@router.patch("/routing")
async def control_patch_routing(request: Request):
    """Update routing policy tiers, per-subsystem models, or paid provider settings in `brain.toml`."""
    try:
        updates = await request.json()
        if not isinstance(updates, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
        update_routing_settings(updates)
        local_models = await _collect_local_model_names()
        return JSONResponse(content=get_routing_matrix_snapshot(local_models=local_models))
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/providers/sync-all")
async def control_sync_all_providers():
    """Force-refresh live model catalogs & pricing for all paid providers."""
    sync_report = await refresh_all_provider_catalogs(force=True)
    local_models = await _collect_local_model_names()
    snapshot = get_routing_matrix_snapshot(local_models=local_models)
    return JSONResponse(content={"sync": sync_report, "routing": snapshot})


@router.get("/providers/{provider_name}/models")
async def control_provider_models(provider_name: str):
    """Fetch live model list from a paid provider API (or public models.dev registry)."""
    try:
        data = await fetch_provider_models(provider_name)
        return JSONResponse(content=data)
    except PaidProviderError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})


def _allowed_provider_secret_names() -> set[str]:
    cfg = get_config()
    names = {pcfg.api_key_env for pcfg in cfg.paid_providers.values() if pcfg.api_key_env}
    names.add("OPENWEBUI_API_KEY")
    return names


@router.put("/secrets/{env_name}")
async def control_set_secret(env_name: str, request: Request):
    """Write-only endpoint storing a paid provider API key strictly in Desktop's `.env` (chmod 600)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    value = str(body.get("value") or "")
    try:
        res = set_env_secret(env_name, value, allowed_names=_allowed_provider_secret_names())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

    cfg = get_config()
    synced: list[str] = []
    for pname, pcfg in cfg.paid_providers.items():
        if pcfg.api_key_env == env_name:
            await refresh_provider_catalog(pname, force=True)
            synced.append(pname)

    local_models = await _collect_local_model_names()
    return JSONResponse(content={
        **res,
        "synced_providers": synced,
        "routing": get_routing_matrix_snapshot(local_models=local_models),
    })


@router.delete("/secrets/{env_name}")
async def control_clear_secret(env_name: str):
    """Clear an allowlisted paid provider API key from Desktop's `.env`."""
    try:
        res = clear_env_secret(env_name, allowed_names=_allowed_provider_secret_names())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    local_models = await _collect_local_model_names()
    return JSONResponse(content={
        **res,
        "routing": get_routing_matrix_snapshot(local_models=local_models),
    })


@router.get("/swarm/activity")
async def control_swarm_activity(project: str | None = None, limit: int = 80):
    """Return an instant checkpoint snapshot of all live/recent build & swarm agents."""
    return JSONResponse(content=activity_hub.snapshot(project_name=project or None, limit=max(1, min(limit, 200))))


@router.get("/swarm/events")
async def control_swarm_events(request: Request, project: str | None = None):
    """Server-Sent Events (SSE) live activity stream for active agents & subagent swarms."""
    proj_filter = (project or "").strip() or None

    async def _stream():
        snap = activity_hub.snapshot(project_name=proj_filter)
        yield f"event: snapshot\ndata: {json.dumps(snap)}\n\n".encode()

        q = activity_hub.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=10.0)
                except TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                if proj_filter:
                    item = msg.get("agent") or msg.get("event") or {}
                    if item.get("project_name") != proj_filter:
                        continue
                ev_type = msg.get("type", "event")
                yield f"event: {ev_type}\ndata: {json.dumps(msg)}\n\n".encode()
        except asyncio.CancelledError:
            pass
        finally:
            activity_hub.unsubscribe(q)

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/spend")
async def control_spend():
    """Return today's token & estimated USD spend vs daily caps per paid provider."""
    return JSONResponse(content=spend_tracker.summary())


@router.post("/escalate")
async def control_escalate(request: Request):
    """Escalate a blocker or complex problem to a paid model for a concise fix plan."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    problem = str(body.get("problem") or "").strip()
    if not problem:
        return JSONResponse(status_code=400, content={"error": "Field 'problem' is required."})

    result = await escalate_blocker(
        problem_summary=problem,
        error_log=str(body.get("error_log") or ""),
        code_context=str(body.get("code_context") or ""),
        subsystem=str(body.get("subsystem") or "builder_unblocker"),
        retry_count=int(body.get("retry_count") or 0),
        error_repeats=int(body.get("error_repeats") or 0),
        force=bool(body.get("force", False)),
        preferred_provider=body.get("provider"),
    )
    return JSONResponse(content=result.to_dict())


# =============================================================================
# PHASE 3: PROJECTS, EDITABLE ACTION PLANS, CHECKPOINTS & PROMOTION
# =============================================================================


@router.get("/projects")
async def control_list_projects():
    """List all managed projects under `projects/` (and adopted workspaces) with progress & audit summaries."""
    return JSONResponse(content={"projects": projects.list_projects()})


@router.post("/projects/adopt")
async def control_adopt_workspace(request: Request):
    """Adopt any existing local repository/workspace into br.ai.n in-place (creates `.brain/state.json`)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    workspace_path = str(body.get("path") or "").strip()
    if not workspace_path:
        return JSONResponse(status_code=400, content={"error": "Field 'path' is required."})
    name = str(body.get("name") or "").strip() or None
    goal = str(body.get("goal") or "").strip()

    try:
        st = projects.adopt_workspace_project(workspace_path, name=name, goal=goal)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except PermissionError as e:
        return JSONResponse(status_code=403, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/owui/status")
async def control_owui_status():
    """Report whether Open WebUI Chat Bridge is configured (never exposes API key)."""
    return JSONResponse(content={
        "configured": openwebui_chat_bridge.configured,
        "openwebui_url": openwebui_chat_bridge.base_url,
    })


@router.get("/owui/chats")
async def control_owui_list_chats(limit: int = 15):
    """List recent Open WebUI sidebar chats (for Telegram & VS Code chat sync)."""
    if not openwebui_chat_bridge.configured:
        return JSONResponse(content={"configured": False, "openwebui_url": openwebui_chat_bridge.base_url, "chats": []})
    chats = await openwebui_chat_bridge.list_chats(limit=max(1, min(limit, 50)))
    return JSONResponse(content={"configured": True, "openwebui_url": openwebui_chat_bridge.base_url, "chats": chats})


@router.get("/owui/chats/{chat_id}")
async def control_owui_get_chat(chat_id: str):
    """Fetch ordered messages from a synced Open WebUI chat thread."""
    if not openwebui_chat_bridge.configured:
        return JSONResponse(status_code=400, content={"error": "Open WebUI bridge not configured."})
    doc = await openwebui_chat_bridge.get_chat(chat_id)
    if doc is None:
        return JSONResponse(status_code=404, content={"error": f"Chat '{chat_id}' not found."})
    return JSONResponse(content={
        "id": str(doc.get("id") or chat_id),
        "title": str(doc.get("title") or "Untitled Chat"),
        "messages": extract_messages_from_chat(doc),
        "openwebui_url": f"{openwebui_chat_bridge.base_url}/c/{chat_id}",
    })


@router.post("/owui/chat")
async def control_owui_send_chat(request: Request):
    """Send a project-aware chat message synced to Open WebUI (with direct local fallback if OWUI key unset)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    message = str(body.get("message") or "").strip()
    if not message:
        return JSONResponse(status_code=400, content={"error": "Field 'message' is required."})

    model = str(body.get("model") or "Bob").strip() or "Bob"
    chat_id = str(body.get("chat_id") or "").strip() or None
    title = str(body.get("title") or "").strip() or None
    workspace_path = str(body.get("workspace_path") or "").strip()
    active_file = str(body.get("active_file") or "").strip()
    prior_history = body.get("history") if isinstance(body.get("history"), list) else []

    system_context = ""
    if workspace_path:
        ws = Path(workspace_path).expanduser().resolve()
        if ws.is_dir():
            tree = get_project_tree(str(ws))[:3000]
            skeleton = get_symbol_skeleton(str(ws))[:3000]
            parts = [
                f"You are discussing local project `{ws.name}` (`{ws}`).",
                f"File tree:\n{tree}",
                f"Symbol skeleton:\n{skeleton}",
            ]
            if active_file:
                confined = resolve_confined_path(str(ws), active_file)
                if confined and Path(confined).is_file():
                    try:
                        snippet = Path(confined).read_text(encoding="utf-8", errors="replace")[:4000]
                        parts.append(f"Currently open file `{active_file}`:\n```\n{snippet}\n```")
                    except OSError:
                        pass
            system_context = "\n\n".join(parts)
            if not title:
                title = f"VS Code: {ws.name}"

    if openwebui_chat_bridge.configured:
        try:
            res = await openwebui_chat_bridge.send_message(
                message,
                model=model,
                chat_id=chat_id,
                title=title,
                system_context=system_context or None,
            )
            return JSONResponse(content={"synced_openwebui": True, **res})
        except RuntimeError as e:
            return JSONResponse(status_code=502, content={"error": str(e)})

    msgs: list[dict[str, object]] = []
    if system_context:
        msgs.append({"role": "system", "content": system_context})
    for h in prior_history[-16:]:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant"):
            msgs.append({"role": h["role"], "content": str(h.get("content") or "")})
    msgs.append({"role": "user", "content": message})

    cfg = get_config()
    local_url = f"http://127.0.0.1:{cfg.node.port}/v1/chat/completions"
    client = app_state.http_client
    owns = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
        owns = True
    try:
        resp = await client.post(local_url, json={"model": model, "messages": msgs, "stream": False}, timeout=300.0)
        if resp.status_code != 200:
            return JSONResponse(status_code=resp.status_code, content={"error": resp.text[:300]})
        data = resp.json()
        reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "") or "(empty response)"
        return JSONResponse(content={
            "synced_openwebui": False,
            "chat_id": chat_id or "",
            "title": title or "Local Chat",
            "model": model,
            "reply": reply,
            "image_urls": [],
            "openwebui_url": "",
        })
    except (httpx.HTTPError, OSError, ValueError) as e:
        return JSONResponse(status_code=502, content={"error": f"Chat request failed: {e}"})
    finally:
        if owns:
            await client.aclose()


@router.get("/projects/{name}/state")
async def control_project_state(name: str):
    """Return full `.brain/state.json` for a project (consumed by Dashboard, Telegram & VS Code)."""
    try:
        proj_dir = projects.resolve_project_dir(name)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    st = load_project_state(proj_dir)
    if st is None:
        return JSONResponse(status_code=404, content={"error": f"No state found for project '{name}'."})
    return JSONResponse(content=st.model_dump())


@router.post("/projects/{name}/plan")
async def control_generate_plan(name: str, request: Request):
    """Generate an editable Action Plan (with user options & checkpoints) before running a build."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    goal = str(body.get("goal") or "").strip()
    if not goal:
        return JSONResponse(status_code=400, content={"error": "Field 'goal' is required."})
    try:
        st = await planner.generate_action_plan(name, goal, use_llm=bool(body.get("use_llm", False)))
        return JSONResponse(content=st.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.patch("/projects/{name}/plan")
async def control_modify_plan(name: str, request: Request):
    """Modify Action Plan options, steps, checkpoint phase limit, or steering notes."""
    try:
        body = await request.json()
        st = planner.modify_action_plan(
            name,
            options=body.get("options"),
            steps=body.get("steps"),
            stop_after_phase=body.get("stop_after_phase"),
            clear_stop_after_phase=bool(body.get("clear_stop_after_phase", False)),
            steering_note=body.get("steering_note"),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/approve")
async def control_approve_plan(name: str, request: Request):
    """Approve an Action Plan and start execution (optionally stopping after a phase checkpoint)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        st = planner.approve_action_plan(
            name,
            stop_after_phase=body.get("stop_after_phase"),
            run_all=bool(body.get("run_all", False)),
        )
        if body.get("execute", True):
            if body.get("background", False):
                runner.build_runner.start_background(name)
            else:
                st = await runner.build_runner.execute_until_pause(name)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/pause")
async def control_pause_build(name: str):
    """Pause a build cleanly and return exact current state insights."""
    try:
        st = runner.request_pause(name)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})


@router.post("/projects/{name}/resume")
async def control_resume_build(name: str, request: Request):
    """Resume a paused or checkpointed project build."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        st = await runner.resume_build(
            name,
            stop_after_phase=body.get("stop_after_phase"),
            clear_phase_limit=bool(body.get("run_all", False)),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})


@router.post("/projects/{name}/redirect")
async def control_redirect_build(name: str, request: Request):
    """Steer or redirect a project's build direction at any moment."""
    try:
        body = await request.json()
        instruction = str(body.get("instruction") or "").strip()
        st = runner.redirect_build(
            name,
            instruction,
            next_stop_after_phase=body.get("next_stop_after_phase"),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/promote")
async def control_promote_project(name: str, request: Request):
    """Export/promote a managed project out of isolation onto the main PC."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        res = projects.promote_project(
            name,
            export_root=body.get("export_dir"),
            overwrite=bool(body.get("overwrite", True)),
        )
        return JSONResponse(content=res)
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except (FileExistsError, ValueError) as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/test")
async def control_test_project(name: str):
    """Run out-of-isolation tests (`uv run pytest`) inside a managed project."""
    try:
        proj_dir = projects.resolve_project_dir(name)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    if not proj_dir.is_dir():
        return JSONResponse(status_code=404, content={"error": f"Project '{name}' not found."})
    res = await run_out_of_isolation_tests(proj_dir)
    return JSONResponse(content=res)


# =============================================================================
# PHASE 4: UNIFIED KNOWLEDGE BASE (SKILLS, TOOLS, SUBAGENTS, DOCS, MERGE & SYNC)
# =============================================================================


@router.get("/kb")
async def control_kb_list_or_search(
    namespace: str | None = None,
    kind: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    limit: int = 25,
):
    """List or full-text search entries in the unified br.ai.n Knowledge Base."""
    if kind and kind not in VALID_KB_KINDS:
        return JSONResponse(status_code=400, content={"error": f"Invalid kind '{kind}'."})
    if q and q.strip():
        entries = kb_store.search(q, namespace=namespace, kind=kind, limit=limit)
    else:
        entries = kb_store.list_entries(namespace=namespace, kind=kind, tag=tag)[:limit]
    return JSONResponse(content={
        "namespaces": kb_store.list_namespaces(),
        "count": len(entries),
        "entries": [e.model_dump() for e in entries],
    })


@router.post("/kb/entries")
async def control_kb_put_entry(request: Request):
    """Save a skill, tool, subagent, prompt, or document into the unified `kb/` store."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    title = str(body.get("title") or "").strip()
    content = str(body.get("content") or "")
    kind = str(body.get("kind") or "doc").strip()
    if not title or not content:
        return JSONResponse(status_code=400, content={"error": "Fields 'title' and 'content' are required."})
    if kind not in VALID_KB_KINDS:
        return JSONResponse(status_code=400, content={"error": f"Invalid kind '{kind}'. Valid: {sorted(VALID_KB_KINDS)}"})

    try:
        entry = kb_store.put(
            title=title,
            content=content,
            kind=kind,  # type: ignore[arg-type]
            namespace=str(body.get("namespace") or "core"),
            entry_id=body.get("id"),
            summary=str(body.get("summary") or ""),
            tags=list(body.get("tags") or []),
            source=str(body.get("source") or "api"),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        )
        return JSONResponse(content=entry.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.delete("/kb/entries/{namespace}/{kind}/{entry_id}")
async def control_kb_delete_entry(namespace: str, kind: str, entry_id: str):
    """Delete a KB entry by namespace, kind, and ID."""
    try:
        deleted = kb_store.delete(namespace, kind, entry_id)
        if not deleted:
            return JSONResponse(status_code=404, content={"error": "KB entry not found."})
        return JSONResponse(content={"ok": True, "deleted": f"{namespace}/{kind}/{entry_id}"})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/ingest/url")
async def control_kb_ingest_url(request: Request):
    """Fetch a public web page (SSRF-safe) and ingest it into the Knowledge Base."""
    try:
        body = await request.json()
        url = str(body.get("url") or "").strip()
        if not url:
            return JSONResponse(status_code=400, content={"error": "Field 'url' is required."})
        entry = await kb_ingest.ingest_web_url(
            url,
            namespace=str(body.get("namespace") or "web"),
            kind=str(body.get("kind") or "doc"),  # type: ignore[arg-type]
            tags=list(body.get("tags") or []),
            title=body.get("title"),
        )
        return JSONResponse(content=entry.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=502, content={"error": str(e)})


@router.post("/kb/ingest/file")
async def control_kb_ingest_file(request: Request):
    """Ingest a local file or directory into the Knowledge Base (blocking secret files)."""
    try:
        body = await request.json()
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            return JSONResponse(status_code=400, content={"error": "Field 'path' is required."})

        from pathlib import Path
        target = Path(raw_path).expanduser().resolve()
        kb_ingest.assert_safe_ingest_path(target)

        ns = str(body.get("namespace") or "core")
        kind = str(body.get("kind") or "doc")
        tags = list(body.get("tags") or [])
        if target.is_dir():
            entries = await asyncio.to_thread(kb_ingest.ingest_local_directory, target, namespace=ns, kind=kind, tags=tags)  # type: ignore[arg-type]
            return JSONResponse(content={"count": len(entries), "entries": [e.model_dump() for e in entries]})
        entry = await asyncio.to_thread(kb_ingest.ingest_local_file, target, namespace=ns, kind=kind, tags=tags, title=body.get("title"))  # type: ignore[arg-type]
        return JSONResponse(content=entry.model_dump())
    except PermissionError as e:
        return JSONResponse(status_code=403, content={"error": str(e)})
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/merge")
async def control_kb_merge(request: Request):
    """Merge or cherry-pick entries from one KB namespace into another (supports dry_run preview)."""
    try:
        body = await request.json()
        src = str(body.get("source_namespace") or "").strip()
        dst = str(body.get("target_namespace") or "").strip()
        if not src or not dst:
            return JSONResponse(status_code=400, content={"error": "'source_namespace' and 'target_namespace' are required."})
        res = kb_merge.merge_knowledge_bases(
            src,
            dst,
            kinds=body.get("kinds"),
            tags=body.get("tags"),
            entry_ids=body.get("entry_ids"),
            conflict_policy=body.get("conflict_policy", "skip"),
            dry_run=bool(body.get("dry_run", False)),
        )
        return JSONResponse(content=res)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/openwebui/import")
async def control_kb_openwebui_import(request: Request):
    """Import Open WebUI tool/function/prompt JSON into the unified KB."""
    try:
        body = await request.json()
        payload = body.get("items", body) if isinstance(body, dict) else body
        ns = str(body.get("namespace", "openwebui")) if isinstance(body, dict) else "openwebui"
        entries = openwebui_sync.import_openwebui_payload(payload, namespace=ns)
        return JSONResponse(content={"imported": len(entries), "entries": [e.model_dump() for e in entries]})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/kb/openwebui/export")
async def control_kb_openwebui_export(namespace: str | None = None):
    """Export br.ai.n skills, tools & prompts in Open WebUI-importable JSON format."""
    return JSONResponse(content=openwebui_sync.export_to_openwebui_format(namespace=namespace))
