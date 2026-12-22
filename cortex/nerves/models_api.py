"""OpenAI / Ollama model catalog & metadata endpoints (`/v1/models`, `/api/tags`, `/api/show`)."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.prefrontal.state import state
from cortex.synapses.catalog import is_paid_model_vision_capable
from cortex.synapses.paid import list_configured_paid_providers
from cortex.synapses.registry import (
    EXPERT_CTX,
    discover_local_ggufs,
    discover_ollama_models,
    get_base_url,
    get_default_expert_config,
    is_bob_auto,
    is_ollama_provider,
    load_models_registry,
    preset_supports_vision,
    resolve_dropdown_model,
)

router = APIRouter()


@router.get("/api/tags")
@router.get("/v1/models")
async def list_models(request: Request):
    """Return Bob plus all configured presets, Ollama chat models, local GGUFs, and ready paid models."""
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
