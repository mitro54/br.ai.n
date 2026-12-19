"""Routing policy matrix, dynamic paid model catalogs, write-only secrets, spend & escalation routes."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.prefrontal.config import get_config
from cortex.prefrontal.secrets import clear_env_secret, set_env_secret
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

router = APIRouter()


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


def _allowed_provider_secret_names() -> set[str]:
    cfg = get_config()
    names = {pcfg.api_key_env for pcfg in cfg.paid_providers.values() if pcfg.api_key_env}
    names.add("OPENWEBUI_API_KEY")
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
    except (TypeError, ValueError) as e:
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
