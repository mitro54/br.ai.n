"""OpenAI / Ollama compatible chat & model catalog endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

import context_compactor
import mover
from cortex.brainstem import host, vram
from cortex.brainstem.scanner import format_scan_markdown, scan_hardware_and_models
from cortex.cerebellum import pipeline, planner, projects, runner
from cortex.cerebellum.state import load_project_state, summarize_state_markdown
from cortex.hippocampus import kb_ingest, kb_merge
from cortex.hippocampus.kb_store import VALID_KB_KINDS, kb_store
from cortex.hippocampus.workspace import (
    extract_message_text,
    get_bound_project_dir,
    get_project_tree,
    get_symbol_skeleton,
    handle_clone_command,
    parse_file_mentions,
)
from cortex.nerves.doctor import handle_doctor_command
from cortex.nerves.human_adapter import human_adapter
from cortex.nerves.tools import handle_agentic_request
from cortex.prefrontal.state import state
from cortex.synapses.catalog import is_paid_model_vision_capable
from cortex.synapses.llamacpp import provider_load, stop_llamacpp_server
from cortex.synapses.paid import (
    PaidProviderError,
    call_paid_chat,
    list_configured_paid_providers,
)
from cortex.synapses.registry import (
    DEFAULT_EXPERT_MODEL,
    EXPERT_CTX,
    PARAMS_CODING,
    PARAMS_GENERAL,
    ROUTER_CONFIG,
    ROUTER_MODEL,
    adapt_body,
    discover_local_ggufs,
    discover_ollama_models,
    get_base_url,
    get_default_expert_config,
    is_bob_auto,
    is_ollama_provider,
    load_models_registry,
    preset_supports_vision,
    resolve_config,
    resolve_dropdown_model,
)
from cortex.thalamus.policy import (
    format_routing_markdown,
    get_subsystem_model_override,
    resolve_route,
)
from cortex.thalamus.stream import stream_proxy
from cortex.thalamus.triage import analyze_request

logger = logging.getLogger("Bob-Orchestrator")

router = APIRouter()


def silent_response(is_native: bool, text: str = ""):
    """Return an empty assistant response to silently terminate an interaction."""
    if is_native:
        return JSONResponse(content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True})
    return JSONResponse(content={
        "id": "chatcmpl-Bob",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "Bob",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
    })


def command_response(text: str, is_streaming: bool = False, is_native: bool = False):
    """Return a JSON response (streaming or one-shot) for internal orchestrator commands."""
    if not is_streaming:
        if is_native:
            return JSONResponse(content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True})
        return JSONResponse(content={
            "id": "chatcmpl-Bob",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "Bob",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })

    async def _generator():
        if is_native:
            yield f"{json.dumps({'model': 'Bob', 'message': {'role': 'assistant', 'content': text}, 'done': False})}\n".encode()
            yield f"{json.dumps({'model': 'Bob', 'done': True})}\n".encode()
        else:
            chunk = {
                "id": "chatcmpl-Bob",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": "Bob",
                "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    return StreamingResponse(_generator(), media_type="application/x-ndjson" if is_native else "text/event-stream")


@router.get("/api/tags")
@router.get("/v1/models")
async def list_models(request: Request):
    """Return Bob plus all configured presets, Ollama chat models, and local GGUFs."""
    is_tags = "tags" in str(request.url)
    now_ts = int(time.time())
    registry = load_models_registry()

    def _entry(
        name: str,
        family: str = "llama",
        param_size: str = "Expert",
        quant: str = "Q8_0",
        size: int = 0,
        supports_vision: bool | None = None,
    ) -> dict:
        if is_tags:
            item: dict = {
                "name": name,
                "model": name,
                "modified_at": datetime.fromtimestamp(now_ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "size": size,
                "digest": f"brain-{abs(hash(name))}",
                "details": {"family": family, "parameter_size": param_size, "quantization_level": quant},
            }
            if supports_vision is not None:
                item["supports_vision"] = supports_vision
            return item
        item = {"id": name, "object": "model", "created": now_ts, "owned_by": "br.ai.n"}
        if supports_vision is not None:
            item["supports_vision"] = supports_vision
        return item

    default_expert_cfg = get_default_expert_config()
    models_list: list[dict] = [
        _entry(
            "Bob",
            family="orchestrator",
            param_size="Auto",
            quant="Dynamic",
            supports_vision=preset_supports_vision(default_expert_cfg),
        )
    ]
    seen: set[str] = {"bob"}

    for preset_name, preset_cfg in registry.get("presets", {}).items():
        if not isinstance(preset_cfg, dict) or preset_name.lower() in seen:
            continue
        provider = preset_cfg.get("provider", "llamacpp")
        seen.add(preset_name.lower())
        models_list.append(
            _entry(
                preset_name,
                family=provider,
                param_size="Preset",
                quant="Custom",
                supports_vision=preset_supports_vision(preset_cfg),
            )
        )

    for om in await discover_ollama_models(registry):
        name = om.get("name", "")
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        caps = om.get("capabilities")
        om_vision = ("vision" in [str(c).lower() for c in caps]) if isinstance(caps, list) else None
        if is_tags:
            models_list.append(om)
        else:
            models_list.append(_entry(name, family="ollama", supports_vision=om_vision))

    for gguf_label, gguf_cfg in discover_local_ggufs(registry).items():
        if gguf_label.lower() in seen:
            continue
        seen.add(gguf_label.lower())
        models_list.append(
            _entry(
                gguf_label,
                family="llamacpp",
                param_size="GGUF",
                quant="Local",
                supports_vision=preset_supports_vision(gguf_cfg),
            )
        )

    for prov in list_configured_paid_providers():
        if not prov["ready"]:
            continue
        label = f"Paid: {prov['name']}/{prov['default_model']}"
        if label.lower() in seen:
            continue
        seen.add(label.lower())
        models_list.append(
            _entry(
                label,
                family="paid",
                param_size="Cloud",
                quant=prov["name"],
                supports_vision=is_paid_model_vision_capable(prov["name"], prov["default_model"]),
            )
        )

    if is_tags:
        return JSONResponse(content={"models": models_list})
    return JSONResponse(content={"object": "list", "data": models_list})


@router.post("/api/show")
async def show_model(request: Request):
    """Provide model metadata to Open WebUI (proxying Ollama models directly)."""
    body = await request.json()
    requested = (body.get("name") or body.get("model") or "Bob").strip()

    if is_bob_auto(requested):
        cfg = get_default_expert_config()
    else:
        cfg = await resolve_dropdown_model(requested)

    if is_ollama_provider(cfg):
        try:
            if state.http_client is not None:
                resp = await state.http_client.post(
                    f"{get_base_url(cfg)}/api/show",
                    json={"name": cfg.get("model", requested)},
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    return JSONResponse(content=resp.json())
        except (httpx.HTTPError, OSError, ValueError):
            pass

    ctx = int(cfg.get("ctx_size", EXPERT_CTX))
    caps = ["completion", "tools"]
    if preset_supports_vision(cfg) or (
        cfg.get("provider") == "paid"
        and is_paid_model_vision_capable(str(cfg.get("paid_provider") or ""), str(cfg.get("model") or ""))
    ):
        caps.append("vision")

    model_str = str(cfg.get("model") or requested)
    provider_str = str(cfg.get("provider") or "llamacpp")
    size_match = re.search(r"\b(\d+(?:\.\d+)?[BM])\b", model_str, re.IGNORECASE)
    quant_match = re.search(r"\b((?:IQ|Q)\d_[A-Z0-9_]+|FP16|BF16)\b", model_str, re.IGNORECASE)
    param_size = size_match.group(1).upper() if size_match else ("Cloud" if provider_str == "paid" else "Unknown")
    quant_level = quant_match.group(1).upper() if quant_match else ("API" if provider_str == "paid" else "Custom")
    arch_name = str(cfg.get("architecture") or cfg.get("paid_provider") or provider_str)
    return JSONResponse(
        content={
            "modelfile": f"# Managed by br.ai.n ({provider_str})",
            "parameters": f"num_ctx {ctx}",
            "details": {"family": provider_str, "parameter_size": param_size, "quantization_level": quant_level},
            "model_info": {"general.architecture": arch_name, "llama.context_length": ctx},
            "capabilities": caps,
        }
    )


@router.post("/api/chat")
@router.post("/v1/chat/completions")
async def proxy_ollama(request: Request):
    """Main entry point for AI chat requests: orchestration, triage, commands & VRAM control."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Malformed JSON request body."})
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"error": "Request body must be a JSON object."})
    requested_model = str(body.get("model") or "Bob").strip()
    is_explicit_model = not is_bob_auto(requested_model)
    is_streaming = body.get("stream", True)
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        return JSONResponse(status_code=400, content={"error": "'messages' must be a JSON array."})
    path = str(request.url.path)
    is_native = "/api/chat" in path

    is_background_task = False
    is_image_query = False
    is_search_query = False
    is_search_tool = False
    has_search_history = False

    if messages:
        last_msg = messages[-1]
        last_content = extract_message_text(last_msg.get("content")).lower()
        role = last_msg.get("role", "")

        is_busy = await vram.is_comfy_active()
        current_history_count = await vram.get_comfy_history_count()
        has_finished_gen = current_history_count > state.last_comfy_history_count
        has_gen_signal = is_busy or has_finished_gen

        system_content = "".join(
            extract_message_text(m.get("content")) for m in messages if m.get("role") == "system"
        ).lower()
        has_injected_context = "the requested image has been created" in system_content or "<context>" in system_content

        is_suggestion_ping = any(
            kw in last_content
            for kw in ["suggest 3-5", "generate a title", "generate a short title", "summarize", "short label", "tags"]
        )
        if is_suggestion_ping and any("build pipeline" in str(m.get("content", "")).lower() for m in messages[-3:]):
            logger.info("Suppressing suggestion ping due to recent build pipeline trigger.")
            is_suggestion_ping = False

        is_expansion_ping = "generate a detailed prompt" in last_content or "### task:\ngenerate a detailed prompt" in last_content

        description_keywords = [
            "describe", "analyze", "summarize", "tell me about", "what is in this", "what do you see", "explain the image",
        ]
        is_description_ping = has_injected_context or (
            any(kw in last_content for kw in description_keywords) and ("### task:" in last_content or len(last_content) < 400)
        )

        is_tool_result = role == "tool"
        is_image_tool = is_tool_result and any(kw in last_content for kw in ["![", "comfy", "image_url", "image/"])
        is_search_tool = is_tool_result and not is_image_tool

        search_triggers = [
            "google", "find on the web", "look up", "latest news", "recent news", "current weather",
            "what is the price of", "what is the status of", "current events", "today",
            "recently", "latest version of",
        ]
        is_search_query = (role == "user") and any(kw in last_content for kw in search_triggers)

        image_triggers = ["generate an image", "create an image", "create a picture", "draw a", "make an image", "flux", "comfyui"]
        is_image_query = (role == "user") and any(kw in last_content for kw in image_triggers)

        has_search_history = any(
            (m.get("role") == "tool" or "retrieved" in str(m.get("content", "")).lower() or "sources" in str(m.get("content", "")).lower())
            and not any(kw in str(m.get("content", "")).lower() for kw in ["![", "comfy", "image_url", "image/"])
            for m in messages[-2:]
        )

        if is_image_tool:
            state.last_comfy_history_count = current_history_count
            asyncio.create_task(vram.free_comfyui())
            return silent_response(is_native)

        should_kill_comment = is_description_ping and has_gen_signal
        if should_kill_comment or is_expansion_ping:
            state.last_comfy_history_count = current_history_count
            asyncio.create_task(vram.free_comfyui())
            return silent_response(is_native)

        has_user_images = bool(last_msg.get("images")) or (
            isinstance(last_msg.get("content"), list)
            and any(isinstance(i, dict) and i.get("type") == "image_url" for i in last_msg["content"])
        )
        is_background_task = (
            (is_suggestion_ping or is_description_ping or is_expansion_ping)
            and not (is_search_tool or is_search_query or has_search_history or is_image_query or has_user_images)
        )

        if (
            role == "user"
            and not (is_suggestion_ping or is_description_ping or is_expansion_ping or "### task:" in last_content)
            and current_history_count != state.last_comfy_history_count
        ):
            state.last_comfy_history_count = current_history_count
            asyncio.create_task(vram.free_comfyui())

        maintenance_commands = [
            "!status", "!stop", "!move", "!build", "!lock", "!unlock", "!doctor",
            "!screen", "!gui", "!shutdown", "!scan", "!routing", "!kb",
            "!projects", "!plan", "!approve", "!pause", "!resume", "!redirect", "!promote", "!inspect",
        ]
        is_maintenance_followup = False
        if is_background_task and len(messages) >= 3:
            prev_user_msg = (
                extract_message_text(messages[-3].get("content")).lower()
                if messages[-3].get("role") == "user"
                else ""
            )
            if any(cmd in prev_user_msg for cmd in maintenance_commands):
                is_maintenance_followup = True

        if is_maintenance_followup:
            logger.info("Maintenance follow-up detected: Silencing background task.")
            return silent_response(is_native)

        if is_background_task and await pipeline.is_pipeline_active():
            logger.info("Pipeline active: Silencing background task to save VRAM.")
            return silent_response(is_native)

    # 2. Fast Exit for Background Traffic
    if is_background_task and not is_streaming and (time.time() < state.expert_warm_until or state.vram_locked):
        return silent_response(is_native, "Analyzing...")

    # 3. Early Command Handling (Before Lock)
    prompt_lower = extract_message_text(messages[-1].get("content")).lower() if messages else ""
    if not is_background_task:
        if "!lock" in prompt_lower:
            state.vram_locked = True
            return command_response("🔒 **VRAM Locked.** Expert model is persistent.", is_streaming, is_native)
        if "!unlock" in prompt_lower:
            state.vram_locked = False
            state.expert_warm_until = 0.0
            for m_name in list(state.managed_processes.keys()):
                await stop_llamacpp_server({"model": m_name})
            for loaded_name in await vram.get_loaded_models():
                await vram.verified_unload(loaded_name)
            await vram.verified_unload(ROUTER_MODEL)
            await vram.free_comfyui()
            return command_response("🔓 **VRAM Unlocked.** Memory cleared (Expert, Router, & ComfyUI).", is_streaming, is_native)
        if "!code" in prompt_lower:
            state.expert_mode = "coding"
            logger.info("Command: Switched to Coding Mode.")
        elif "!general" in prompt_lower:
            state.expert_mode = "general"
            logger.info("Command: Switched to General Mode.")
        elif "!move" in prompt_lower:
            logger.info("Command: Move initiated.")
            success = await asyncio.to_thread(mover.handle_move, messages)
            msg = "Files moved!" if "Moved" in success else "Files failed to move!"
            return command_response(msg, is_streaming, is_native)
        elif "!build" in prompt_lower:
            logger.info("Command: Build pipeline triggered.")
            build_msg = await pipeline.trigger_build_pipeline_safe(messages)
            return command_response(build_msg, is_streaming, is_native)
        elif prompt_lower.startswith("!clone"):
            logger.info("Command: Clone triggered.")
            clone_msg = await asyncio.to_thread(handle_clone_command, messages)
            return command_response(clone_msg, is_streaming, is_native)
        elif "!stop" in prompt_lower:
            logger.info("Command: Stop pipeline triggered.")
            stop_msg = await asyncio.to_thread(pipeline.stop_build_pipeline)
            return command_response(stop_msg, is_streaming, is_native)
        elif "!status" in prompt_lower:
            logger.info("Command: Status check triggered.")
            status_msg = await asyncio.to_thread(pipeline.check_build_status)
            return command_response(status_msg, is_streaming, is_native)
        elif "!logs" in prompt_lower:
            logger.info("Command: Logs check triggered.")
            logs_msg = await asyncio.to_thread(pipeline.check_build_logs)
            return command_response(logs_msg, is_streaming, is_native)
        elif "!doctor" in prompt_lower:
            logger.info("Command: Doctor diagnostic check triggered.")
            doctor_msg = await handle_doctor_command()
            return command_response(doctor_msg, is_streaming, is_native)
        elif "!scan" in prompt_lower:
            logger.info("Command: Hardware & VRAM auto-scan triggered.")
            report = await scan_hardware_and_models()
            return command_response(format_scan_markdown(report), is_streaming, is_native)
        elif any(cmd in prompt_lower for cmd in ("!screen on", "!gui on")):
            logger.info("Command: Screen/GUI start triggered.")
            res = await host.start_gui()
            prefix = "🖥️ " if res.get("ok") else "⚠️ "
            return command_response(f"{prefix}{res.get('message', '')}", is_streaming, is_native)
        elif any(cmd in prompt_lower for cmd in ("!screen off", "!gui off")):
            logger.info("Command: Screen/GUI stop triggered.")
            force = "--force" in prompt_lower
            res = await host.stop_gui(force=force)
            prefix = "🌑 " if res.get("ok") else "⚠️ "
            return command_response(f"{prefix}{res.get('message', '')}", is_streaming, is_native)
        elif "!shutdown" in prompt_lower:
            logger.info("Command: Host shutdown triggered.")
            force = "--force" in prompt_lower
            pipeline_running = await pipeline.is_pipeline_active()
            res = await host.shutdown_host(force=force, pipeline_active=pipeline_running)
            prefix = "⏻ " if res.get("ok") else "⚠️ "
            return command_response(f"{prefix}{res.get('message', '')}", is_streaming, is_native)
        elif "!routing" in prompt_lower:
            logger.info("Command: Routing policy matrix requested.")
            return command_response(format_routing_markdown(), is_streaming, is_native)
        elif prompt_lower.startswith("!projects"):
            plist = projects.list_projects()
            if not plist:
                return command_response("📁 No managed projects yet. Start one with `!plan <project-name> <goal>`.", is_streaming, is_native)
            lines = ["📁 **Managed Projects (`projects/`):**\n"]
            for p in plist:
                lines.append(f"- `{p['name']}` - `{p['lifecycle']}` ({p.get('steps_completed', 0)}/{p.get('steps_total', 0)} steps)")
            return command_response("\n".join(lines), is_streaming, is_native)
        elif prompt_lower.startswith("!plan"):
            raw = extract_message_text(messages[-1].get("content")).strip()
            parts = raw.split(None, 2)
            if len(parts) < 3:
                return command_response("Usage: `!plan <project-name> <goal description>`", is_streaming, is_native)
            try:
                st = await planner.generate_action_plan(parts[1], parts[2])
                reply = (
                    summarize_state_markdown(st)
                    + f"\n\nNext: `!approve {st.project_name}` (runs Phase 1 checkpoint) or `!approve {st.project_name} --all`"
                )
                return command_response(reply, is_streaming, is_native)
            except ValueError as e:
                return command_response(f"⚠️ **Plan failed:** {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!approve"):
            raw = extract_message_text(messages[-1].get("content")).strip()
            parts = raw.split()
            if len(parts) < 2:
                return command_response("Usage: `!approve <project-name> [--all]`", is_streaming, is_native)
            try:
                run_all = "--all" in parts
                planner.approve_action_plan(parts[1], run_all=run_all)
                st = await runner.build_runner.execute_until_pause(parts[1])
                return command_response(summarize_state_markdown(st), is_streaming, is_native)
            except (FileNotFoundError, ValueError) as e:
                return command_response(f"⚠️ **Approve failed:** {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!pause"):
            parts = extract_message_text(messages[-1].get("content")).strip().split()
            if len(parts) < 2:
                return command_response("Usage: `!pause <project-name>`", is_streaming, is_native)
            try:
                st = runner.request_pause(parts[1])
                return command_response("⏸️ " + summarize_state_markdown(st), is_streaming, is_native)
            except FileNotFoundError as e:
                return command_response(f"⚠️ {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!resume"):
            parts = extract_message_text(messages[-1].get("content")).strip().split()
            if len(parts) < 2:
                return command_response("Usage: `!resume <project-name> [--all]`", is_streaming, is_native)
            try:
                st = await runner.resume_build(parts[1], clear_phase_limit=("--all" in parts))
                return command_response(summarize_state_markdown(st), is_streaming, is_native)
            except FileNotFoundError as e:
                return command_response(f"⚠️ {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!redirect"):
            parts = extract_message_text(messages[-1].get("content")).strip().split(None, 2)
            if len(parts) < 3:
                return command_response("Usage: `!redirect <project-name> <new steering instruction>`", is_streaming, is_native)
            try:
                st = runner.redirect_build(parts[1], parts[2])
                return command_response("🧭 **Redirect recorded.**\n\n" + summarize_state_markdown(st), is_streaming, is_native)
            except (FileNotFoundError, ValueError) as e:
                return command_response(f"⚠️ {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!promote"):
            parts = extract_message_text(messages[-1].get("content")).strip().split()
            if len(parts) < 2:
                return command_response("Usage: `!promote <project-name>`", is_streaming, is_native)
            try:
                res = projects.promote_project(parts[1])
                return command_response(
                    f"🚀 **Promoted `{res['project_name']}` to main PC:** `{res['exported_path']}`\n"
                    f"Test directly: `{res['run_tests_cmd']}`",
                    is_streaming,
                    is_native,
                )
            except (FileNotFoundError, FileExistsError, ValueError) as e:
                return command_response(f"⚠️ **Promote failed:** {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!inspect"):
            parts = extract_message_text(messages[-1].get("content")).strip().split()
            if len(parts) < 2:
                return command_response("Usage: `!inspect <project-name>`", is_streaming, is_native)
            try:
                proj_dir = projects.resolve_project_dir(parts[1])
                st = load_project_state(proj_dir)
                if st is None:
                    return command_response(f"⚠️ No state found for `{parts[1]}`.", is_streaming, is_native)
                return command_response(summarize_state_markdown(st), is_streaming, is_native)
            except ValueError as e:
                return command_response(f"⚠️ {e}", is_streaming, is_native)
        elif prompt_lower.startswith("!kb"):
            raw = extract_message_text(messages[-1].get("content")).strip()
            tokens = raw.split(None, 2)
            sub = tokens[1].lower() if len(tokens) > 1 else "list"
            rest = tokens[2].strip() if len(tokens) > 2 else ""

            if sub == "list":
                ns = rest or None
                entries = kb_store.list_entries(namespace=ns)
                namespaces = kb_store.list_namespaces()
                if not entries:
                    return command_response(
                        f"📚 **Knowledge Base is empty** (namespaces: `{namespaces or ['none']}`).\n"
                        "Try `!kb save skill MySkill :: instructions...` or `!kb ingest https://...`.",
                        is_streaming,
                        is_native,
                    )
                lines = [f"📚 **Knowledge Base (`{len(entries)}` entries, namespaces: {', '.join(namespaces)}):**\n"]
                for e in entries[:25]:
                    lines.append(f"- `{e.namespace}/{e.kind}/{e.id}` - **{e.title}**")
                return command_response("\n".join(lines), is_streaming, is_native)

            if sub == "search" and rest:
                hits = kb_store.search(rest, limit=10)
                if not hits:
                    return command_response(f"🔎 No KB matches for `{rest}`.", is_streaming, is_native)
                lines = [f"🔎 **KB Search (`{rest}`):**\n"]
                for e in hits:
                    lines.append(f"- `{e.namespace}/{e.kind}/{e.id}` - **{e.title}**: {e.summary[:120]}")
                return command_response("\n".join(lines), is_streaming, is_native)

            if sub == "save" and "::" in rest:
                head, body_txt = rest.split("::", 1)
                head_parts = head.strip().split(None, 1)
                if len(head_parts) < 2 or head_parts[0].lower() not in VALID_KB_KINDS:
                    return command_response(
                        f"Usage: `!kb save <{'|'.join(sorted(VALID_KB_KINDS))}> <title> :: <content>`",
                        is_streaming,
                        is_native,
                    )
                saved = kb_store.put(
                    title=head_parts[1].strip(),
                    content=body_txt.strip(),
                    kind=head_parts[0].lower(),  # type: ignore[arg-type]
                    source="chat",
                )
                return command_response(
                    f"✅ Saved to KB: `{saved.namespace}/{saved.kind}/{saved.id}` (**{saved.title}**).",
                    is_streaming,
                    is_native,
                )

            if sub == "ingest" and rest.startswith(("http://", "https://")):
                try:
                    entry = await kb_ingest.ingest_web_url(rest.split()[0])
                    return command_response(
                        f"🌐 Ingested into KB: `{entry.namespace}/{entry.kind}/{entry.id}` (**{entry.title}**).",
                        is_streaming,
                        is_native,
                    )
                except (ValueError, RuntimeError) as e:
                    return command_response(f"⚠️ **KB Ingest failed:** {e}", is_streaming, is_native)

            if sub == "merge":
                m_parts = rest.split()
                if len(m_parts) < 2:
                    return command_response("Usage: `!kb merge <source_ns> <target_ns> [--apply]`", is_streaming, is_native)
                dry_run = "--apply" not in m_parts
                try:
                    m_res = kb_merge.merge_knowledge_bases(m_parts[0], m_parts[1], dry_run=dry_run)
                    mode_lbl = "DRY-RUN Preview" if dry_run else "Applied"
                    return command_response(
                        f"🔀 **KB Merge ({mode_lbl}):** `{m_res['source_namespace']}` → `{m_res['target_namespace']}`\n"
                        f"- Added: `{len(m_res['added'])}` | Skipped: `{len(m_res['skipped'])}` | Unchanged: `{len(m_res['unchanged'])}`",
                        is_streaming,
                        is_native,
                    )
                except ValueError as e:
                    return command_response(f"⚠️ **KB Merge failed:** {e}", is_streaming, is_native)

            return command_response(
                "📚 **KB Commands:** `!kb list [ns]` | `!kb search <query>` | `!kb save <kind> <title> :: <content>` | "
                "`!kb ingest <url>` | `!kb merge <src> <dst> [--apply]`",
                is_streaming,
                is_native,
            )

    # 3.5 Direct Paid Provider Fast Path (no GPU lock or local VRAM unload needed!)
    has_vision_input = bool(messages) and (
        bool(messages[-1].get("images"))
        or (
            isinstance(messages[-1].get("content"), list)
            and any(isinstance(i, dict) and i.get("type") == "image_url" for i in messages[-1]["content"])
        )
    )
    active_chat_subsystem = (
        "chat_vision"
        if has_vision_input
        else ("chat_coding" if (state.expert_mode == "coding" or "!code" in prompt_lower or get_bound_project_dir(messages)) else "chat_general")
    )
    active_resource_profile = human_adapter.current_resource_profile()
    explicit_paid_cfg = await resolve_dropdown_model(requested_model) if (is_explicit_model and not is_background_task) else None
    is_paid_bang = (not is_background_task) and any(kw in prompt_lower for kw in ("!paid", "!escalate"))
    auto_paid_decision = (
        resolve_route(active_chat_subsystem, resource_profile=active_resource_profile)
        if (not is_explicit_model and not is_background_task and not is_paid_bang)
        else None
    )
    use_auto_paid = auto_paid_decision is not None and auto_paid_decision.target == "paid"

    # Inject compact `[hu.ma.n SELF-STATE]` block when attached to an active `hu.ma.n` Body (no-op standalone)
    # and auto-recall top-3 trusted semantic memories into the leading system message (never mid-conversation,
    # preserving strict llama.cpp Jinja chat template & Anthropic Messages API compatibility!)
    if not is_background_task:
        messages = human_adapter.inject_proprioception(messages)
        if messages:
            from cortex.hippocampus.memory import memory_store

            last_q = extract_message_text(messages[-1].get("content")).strip()
            if len(last_q) >= 4 and not last_q.startswith("!"):
                mem_block = memory_store.build_recall_prompt_block(last_q, limit=3, max_chars=720)
                if mem_block:
                    if messages[0].get("role") == "system":
                        base_sys = str(messages[0].get("content", ""))
                        if "[br.ai.n MEMORY]" not in base_sys:
                            messages = [
                                {**messages[0], "content": f"{base_sys}\n\n{mem_block}".strip()},
                                *messages[1:],
                            ]
                    else:
                        messages = [{"role": "system", "content": mem_block}, *messages]
        body["messages"] = messages

    if (explicit_paid_cfg and explicit_paid_cfg.get("provider") == "paid") or is_paid_bang or use_auto_paid:
        paid_provider_name: str | None = None
        paid_model_id: str | None = None
        if explicit_paid_cfg and explicit_paid_cfg.get("provider") == "paid":
            paid_provider_name = explicit_paid_cfg.get("paid_provider")
            paid_model_id = explicit_paid_cfg.get("model")
        elif use_auto_paid and auto_paid_decision is not None:
            paid_provider_name = auto_paid_decision.provider_name
            paid_model_id = auto_paid_decision.model
        else:
            decision = resolve_route("chat_coding", force_paid=True)
            if decision.target != "paid" or not decision.provider_name:
                return command_response(
                    f"⚠️ **Paid model unavailable:** `{decision.reason}`. "
                    "Enable a paid provider in `brain.toml` and set its API key in `.env`.",
                    is_streaming,
                    is_native,
                )
            paid_provider_name = decision.provider_name
            paid_model_id = decision.model

        # Strip `!paid` / `!escalate` command prefix cleanly before forwarding
        paid_messages = list(messages)
        if is_paid_bang and paid_messages and isinstance(paid_messages[-1].get("content"), str):
            last_copy = dict(paid_messages[-1])
            for prefix_tok in ("!paid", "!escalate"):
                if last_copy["content"].lower().startswith(prefix_tok):
                    last_copy["content"] = last_copy["content"][len(prefix_tok):].strip()
                    break
            paid_messages[-1] = last_copy

        try:
            paid_resp = await call_paid_chat(
                paid_provider_name or "",
                paid_messages,
                model=paid_model_id,
                tools=body.get("tools"),
            )
            reply_text = (
                (paid_resp.get("choices") or [{}])[0]
                .get("message", {})
                .get("content", "")
            )
            return command_response(reply_text, is_streaming, is_native)
        except PaidProviderError as e:
            return command_response(f"⚠️ **Paid provider error:** {e}", is_streaming, is_native)

    # 4. Request Orchestration
    try:
        await asyncio.wait_for(state.gpu_lock.acquire(), timeout=300.0)
    except TimeoutError:
        return JSONResponse(status_code=503, content={"error": "The orchestrator is busy."})

    lock_held = True
    try:
        current_time = time.time()
        is_expert_warm = current_time < state.expert_warm_until

        default_expert_cfg = get_default_expert_config()
        sub_override = get_subsystem_model_override(active_chat_subsystem)
        if sub_override.local_model and not is_explicit_model:
            resolved_sub = await resolve_dropdown_model(sub_override.local_model)
            if resolved_sub.get("provider") != "paid":
                default_expert_cfg = resolved_sub
        default_expert_model = default_expert_cfg["model"]
        target_model = ROUTER_MODEL
        target_config: dict | None = None
        keep_alive: int | str = 0
        is_cold_expert = False

        is_router_forwarded = request.headers.get("X-Forwarded-By-Router", "").lower() == "true"

        if is_explicit_model and not is_background_task:
            target_config = await resolve_dropdown_model(requested_model)
            target_model = target_config["model"]
            keep_alive = "10m" if not state.vram_locked else -1
            if not state.vram_locked:
                state.expert_warm_until = current_time + 600
            is_cold_expert = True
            logger.info(
                f"Dropdown selection '{requested_model}' -> {target_model} ({target_config.get('provider', 'ollama')})"
            )

        elif (
            active_resource_profile == "shared_work"
            and auto_paid_decision is not None
            and auto_paid_decision.target == "local"
            and auto_paid_decision.model == ROUTER_MODEL
            and not is_explicit_model
        ):
            target_model = ROUTER_MODEL
            target_config = ROUTER_CONFIG
            logger.info("hu.ma.n shared_work profile active: Routing to lightweight Router model to preserve user VRAM.")
        elif is_router_forwarded:
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not state.vram_locked else -1
            is_cold_expert = not is_expert_warm
            if not state.vram_locked:
                state.expert_warm_until = current_time + 600
            logger.info(f"Router-forwarded request: Skipping triage, routing directly to Expert model (cold={is_cold_expert}).")

        elif get_bound_project_dir(messages) or "@" in prompt_lower:
            project_dir = get_bound_project_dir(messages)
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not state.vram_locked else -1
            is_cold_expert = not is_expert_warm
            if not state.vram_locked:
                state.expert_warm_until = current_time + 600
            state.expert_mode = "coding"
            logger.info(f"Project context detected ({'bound' if project_dir else '@mention'}): Routing to Expert model.")
        elif is_background_task or is_image_query or is_search_query or is_search_tool or has_search_history:
            target_model = ROUTER_MODEL
            target_config = ROUTER_CONFIG
            if is_image_query:
                logger.info("Image generation intent detected: Routing to Router model.")
            elif is_search_query or is_search_tool or has_search_history:
                source = "intent" if is_search_query else "result" if is_search_tool else "history"
                logger.info(f"Search {source} detected: Routing to Router model.")
            else:
                logger.info("Routing background task to Router model.")
        elif any(kw in prompt_lower for kw in ["!bob", "hey bob"]):
            target_model = ROUTER_MODEL
            target_config = ROUTER_CONFIG
            state.expert_warm_until = 0.0
            logger.info("Direct request for Router model.")
        elif any(kw in prompt_lower for kw in ["!expert", "hey expert", "!code", "!general"]):
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m"
            state.expert_warm_until = current_time + 600
            is_cold_expert = not is_expert_warm
            logger.info(f"Direct request for Expert model ({state.expert_mode}).")
        elif is_expert_warm or state.vram_locked:
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not state.vram_locked else -1
            if not state.vram_locked:
                state.expert_warm_until = current_time + 600
        else:
            await vram.sweep_vram_for_expert()
            analysis = await analyze_request(messages)
            await vram.verified_unload(ROUTER_MODEL)

            if analysis.get("complexity", 1) > 6 or analysis.get("requires_tool", False):
                target_config = default_expert_cfg
                target_model = default_expert_model
                keep_alive = "3m" if analysis.get("followups") else 0
                if analysis.get("followups"):
                    state.expert_warm_until = current_time + 300
                is_cold_expert = True
                state.expert_mode = "coding" if analysis.get("is_coding") else "general"
                logger.info(f"Triage: Escalating to Expert ({target_model}).")
            else:
                target_config = ROUTER_CONFIG
                logger.info("Triage: Router model sufficient.")

        is_agent_request = False
        for m in messages:
            if m.get("role") == "system":
                content = str(m.get("content", "")).lower()
                if "you are cline" in content or "distillation" in content or "architect" in content or "engineer" in content:
                    is_agent_request = True
                    break

        project_dir = get_bound_project_dir(messages)
        is_expert_target = target_model != ROUTER_MODEL

        if project_dir and is_expert_target and not is_agent_request:
            logger.info(f"Injecting project context from {project_dir}")
            tree = get_project_tree(project_dir)
            skeleton = get_symbol_skeleton(project_dir)
            mentions = parse_file_mentions(messages[-1].get("content", ""), project_dir)

            project_context = (
                f"\n\n<PROJECT_CONTEXT>\n"
                f"You are working on a bound project: `{os.path.basename(project_dir)}`\n"
                f"File Tree:\n{tree}\n"
                f"Symbol Skeleton:\n{skeleton}\n"
            )
            if mentions:
                project_context += mentions
            project_context += "\n</PROJECT_CONTEXT>\n"

            injected = False
            for m in messages:
                if m.get("role") == "system":
                    m["content"] = str(m.get("content", "")) + project_context
                    injected = True
                    break
            if not injected:
                messages.insert(0, {"role": "system", "content": f"Project Awareness Active.{project_context}"})

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "orchestrator_read_file",
                    "description": "Reads the entire content of a file from the project directory. Use this when the Symbol Skeleton is insufficient.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Relative path to the file"}
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "orchestrator_expand_dir",
                    "description": "Lists all files and symbols in a specific directory. Use this for recursive exploration of large codebases.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Relative path to the directory"}
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "orchestrator_build_logs",
                    "description": "Fetches the latest terminal logs from the active background build pipeline (cline-builder Docker container). Use this when the user asks for the build status, errors, or insights into the build process.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                    },
                },
            },
        ] if project_dir and is_expert_target and not is_agent_request else None

        if target_config is None:
            target_config = resolve_config(target_model)
        target_is_ollama = is_ollama_provider(target_config)

        if is_expert_target:
            await vram.sweep_vram_for_target(target_config)

        if not target_is_ollama:
            await provider_load(target_config)

        active_ctx = 2048 if is_background_task else target_config.get("ctx_size", EXPERT_CTX)
        messages = await context_compactor.compact_messages(
            messages,
            ctx_size=active_ctx,
            target_config=target_config,
            http_client=state.http_client,
            use_llm_summary=not is_background_task,
            tools=tools or body.get("tools"),
        )
        body["messages"] = messages

        options = body.get("options", {})
        if is_background_task:
            options.update({"temperature": 0.0, "num_ctx": 2048})
            if state.expert_warm_until > time.time() or state.vram_locked:
                keep_alive = 0
                logger.info("Background task detected in build context: Forcing immediate Router unload.")
        elif is_expert_target:
            if target_model == DEFAULT_EXPERT_MODEL:
                params = PARAMS_CODING if state.expert_mode == "coding" else PARAMS_GENERAL
                options.update(params)
                logger.debug(f"Applied expert parameters for {target_model}")
            else:
                logger.info(f"Model {target_model} detected; using native default settings.")

            options["num_ctx"] = int(target_config.get("ctx_size", EXPERT_CTX))
        else:
            options.update({"temperature": options.get("temperature", 0.7), "num_ctx": EXPERT_CTX})

        body.update({"model": target_model, "keep_alive": keep_alive, "options": options})
        if tools:
            body["tools"] = tools
        logger.info(
            f"Executing {target_model} (ctx: {options['num_ctx']}, warm: {not is_cold_expert}, "
            f"tools: {bool(tools)}, client_tools: {bool(body.get('tools'))}, provider: {target_config.get('provider', 'ollama')})"
        )

        if target_is_ollama:
            target_url = f"{get_base_url(target_config)}{'/api/chat' if is_native else '/v1/chat/completions'}"
        else:
            target_url = f"{get_base_url(target_config)}/v1/chat/completions"

        dispatch_body = adapt_body(body, target_config)

        if tools:
            try:
                return await handle_agentic_request(dispatch_body, project_dir, target_url, is_native, state.gpu_lock, target_is_ollama)
            finally:
                if lock_held:
                    state.gpu_lock.release()
                    lock_held = False

        if not is_streaming:
            try:
                state.active_activity = "generating"
                state.active_model = requested_model if is_explicit_model else "Bob"
                resp = await state.http_client.post(target_url, json=dispatch_body, timeout=600.0)
                if resp.status_code != 200:
                    error_text = ""
                    try:
                        error_text = resp.text[:300]
                    except (httpx.HTTPError, UnicodeDecodeError):
                        pass
                    logger.error(f"Inference failed ({resp.status_code}): {error_text}")
                    return JSONResponse(status_code=resp.status_code, content={"error": f"Inference failed: {error_text or 'unknown error'}"})
                data = resp.json()

                resp_model_name = requested_model if is_explicit_model else "Bob"
                if not target_is_ollama and is_native:
                    choice = data.get("choices", [{}])[0]
                    raw_msg = choice.get("message") or {}
                    native_msg = {
                        "role": raw_msg.get("role", "assistant"),
                        "content": raw_msg.get("content") or "",
                    }
                    reasoning_text = raw_msg.get("reasoning_content") or raw_msg.get("reasoning") or ""
                    if reasoning_text:
                        native_msg["thinking"] = reasoning_text
                    data = {
                        "model": resp_model_name,
                        "message": native_msg,
                        "done": True,
                    }
                else:
                    data["model"] = resp_model_name
                    if "id" in data:
                        data["id"] = "chatcmpl-Bob"
                return JSONResponse(content=data)
            finally:
                state.active_activity = "idle"
                if lock_held:
                    state.gpu_lock.release()
                    lock_held = False

        lock_held = False
        resp_model_name = requested_model if is_explicit_model else "Bob"
        return StreamingResponse(
            stream_proxy(
                target_url,
                dispatch_body,
                state.gpu_lock,
                is_native=is_native,
                backend_is_ollama=target_is_ollama,
                request_headers=dict(request.headers),
                response_model=resp_model_name,
                enable_scrubber=is_agent_request,
            ),
            media_type="application/x-ndjson" if is_native else "text/event-stream",
        )
    except Exception as e:  # noqa: BLE001
        logger.error(f"Orchestration Error: {e}")
        return JSONResponse(status_code=500, content={"error": "Internal orchestration error."})
    finally:
        if lock_held:
            state.active_activity = "idle"
            state.gpu_lock.release()
