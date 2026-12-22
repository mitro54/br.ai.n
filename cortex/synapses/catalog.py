"""Dynamic paid-model & pricing catalog (`cortex/synapses/catalog.py`).

Eliminates hardcoded cloud model lists and static price tables using a 3-tier strategy:
1. Direct provider `GET {base_url}/models` when the provider's API key is in `.env`
   (and always live/public for OpenRouter).
2. Public `https://models.dev/api.json` registry (no API key required) for official model IDs,
   release-date ordering (newest first), and per-model USD/1M token pricing.
3. Persistent local disk cache (`.paid_models_cache.json`, 24h TTL) so startup is instant and
   offline operation degrades gracefully.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from cortex.prefrontal.config import PaidProviderConfig, get_config
from cortex.prefrontal.secrets import resolve_secret
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-Synapses-Catalog")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CATALOG_CACHE_PATH = Path(
    os.getenv("BRAIN_PAID_CATALOG_CACHE", str(REPO_ROOT / ".paid_models_cache.json"))
)
MODELS_DEV_URL = os.getenv("BRAIN_MODELS_DEV_URL", "https://models.dev/api.json")
CATALOG_TTL_SECONDS = int(os.getenv("BRAIN_CATALOG_TTL_SECONDS", "86400"))

# Maps br.ai.n provider names -> models.dev registry keys
MODELS_DEV_PROVIDER_MAP: dict[str, str] = {
    "openrouter": "openrouter",
    "anthropic": "anthropic",
    "openai": "openai",
    "gemini": "google",
    "deepseek": "deepseek",
    "dashscope": "alibaba",
    "moonshot": "moonshotai",
    "zhipu": "zai",
}

_NON_CHAT_MODEL_TOKENS = (
    "whisper",
    "tts",
    "dall-e",
    "embedding",
    "moderation",
    "realtime",
    "sora",
    "transcribe",
    "imagen",
    "veo-",
    "lyria",
    "nano-banana",
    "babbage",
    "davinci",
    "aqa",
    "ocr",
    "rerank",
    "live-translate",
    "deep-research",
)


def _cache_path() -> Path:
    return Path(os.getenv("BRAIN_PAID_CATALOG_CACHE", str(DEFAULT_CATALOG_CACHE_PATH)))


def load_catalog_cache() -> dict[str, Any]:
    """Read `.paid_models_cache.json` safely, returning an empty structure if absent."""
    p = _cache_path()
    if not p.is_file():
        return {"providers": {}, "updated_at": 0}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"providers": {}, "updated_at": 0}


def save_catalog_cache(data: dict[str, Any]) -> None:
    """Atomically persist `.paid_models_cache.json`."""
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(p)
    except OSError as e:
        logger.warning("Could not persist paid model catalog cache: %s", e)


def _is_chat_model_id(provider_name: str, kind: str, model_id: str) -> bool:
    """Return True if `model_id` is a usable text/coding/vision chat model."""
    lower = model_id.lower().strip()
    if not lower or lower.startswith("~"):
        return False
    if kind == "openrouter" and lower.endswith((":batch", ":tee")):
        return False
    if any(tok in lower for tok in _NON_CHAT_MODEL_TOKENS):
        return False
    if provider_name == "openai" and ("audio" in lower or "image" in lower):
        return False
    return not (kind == "gemini" and ("-live" in lower or "gemma" in lower))


def normalize_live_model_ids(provider_name: str, kind: str, entries: list[Any]) -> tuple[list[str], dict[str, list[float]]]:
    """Normalize provider `/models` entries into (ordered_model_ids, pricing_per_1m_map)."""
    parsed: list[tuple[int, str]] = []
    pricing: dict[str, list[float]] = {}
    seen: set[str] = set()

    for item in entries:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = str(item["id"]).strip()
        if kind == "gemini" and mid.startswith("models/"):
            mid = mid[len("models/"):]
        if not _is_chat_model_id(provider_name, kind, mid):
            continue
        if mid in seen:
            continue
        seen.add(mid)
        raw_created = item.get("created")
        created = int(raw_created) if isinstance(raw_created, (int, float)) else 0
        parsed.append((created, mid))

        # OpenRouter returns per-token USD strings under pricing.prompt / pricing.completion
        pinfo = item.get("pricing")
        if isinstance(pinfo, dict):
            try:
                in_m = round(float(pinfo.get("prompt", 0)) * 1_000_000.0, 4)
                out_m = round(float(pinfo.get("completion", 0)) * 1_000_000.0, 4)
                if in_m >= 0 and out_m >= 0:
                    pricing[mid] = [in_m, out_m]
            except (TypeError, ValueError):
                pass

    if kind == "openrouter":
        parsed.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return [mid for _, mid in parsed], pricing

    # Prefer newest created timestamps first when available, else reverse-lexicographical (newer versions first)
    if any(ts > 0 for ts, _ in parsed):
        parsed.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return [mid for _, mid in parsed], pricing
    return sorted((mid for _, mid in parsed), reverse=True), pricing


def extract_live_vision_models(kind: str, entries: list[Any]) -> set[str]:
    """Extract model IDs explicitly declaring image/vision input support from a live `/models` response."""
    vision_ids: set[str] = set()
    for item in entries:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = str(item["id"]).strip()
        if kind == "gemini" and mid.startswith("models/"):
            mid = mid[len("models/"):]
        arch = item.get("architecture")
        if isinstance(arch, dict):
            in_mods = arch.get("input_modalities")
            if isinstance(in_mods, list) and any(str(m).lower() == "image" for m in in_mods):
                vision_ids.add(mid)
                continue
        caps = item.get("capabilities")
        if isinstance(caps, dict) and caps.get("vision") is True:
            vision_ids.add(mid)
            continue
        if isinstance(caps, list) and any(str(c).lower() == "vision" for c in caps):
            vision_ids.add(mid)
    return vision_ids


def extract_models_dev_vision_models(
    provider_name: str,
    kind: str,
    models_dev_payload: dict[str, Any],
) -> set[str]:
    """Extract model IDs with `modalities.input` containing `image` from `models.dev`."""
    dev_key = MODELS_DEV_PROVIDER_MAP.get(provider_name, provider_name)
    prov_block = models_dev_payload.get(dev_key)
    if not isinstance(prov_block, dict):
        return set()
    raw_models = prov_block.get("models")
    if not isinstance(raw_models, dict):
        return set()
    vision_ids: set[str] = set()
    for mid, meta in raw_models.items():
        if not isinstance(meta, dict):
            continue
        model_id = str(meta.get("id") or mid).strip()
        if not _is_chat_model_id(provider_name, kind, model_id):
            continue
        modalities = meta.get("modalities")
        if isinstance(modalities, dict):
            in_mods = modalities.get("input")
            if isinstance(in_mods, list) and any(str(m).lower() == "image" for m in in_mods):
                vision_ids.add(model_id)
    return vision_ids


def parse_models_dev_provider(
    provider_name: str,
    kind: str,
    models_dev_payload: dict[str, Any],
) -> tuple[list[str], dict[str, list[float]]]:
    """Extract newest-first chat models and per-1M pricing for one provider from `models.dev`."""
    dev_key = MODELS_DEV_PROVIDER_MAP.get(provider_name, provider_name)
    prov_block = models_dev_payload.get(dev_key)
    if not isinstance(prov_block, dict):
        return [], {}

    raw_models = prov_block.get("models")
    if not isinstance(raw_models, dict):
        return [], {}

    ranked: list[tuple[int, str, int, int, str]] = []
    pricing: dict[str, list[float]] = {}

    for mid, meta in raw_models.items():
        if not isinstance(meta, dict):
            continue
        model_id = str(meta.get("id") or mid).strip()
        if not _is_chat_model_id(provider_name, kind, model_id):
            continue

        # Skip models that cannot output text (e.g. embeddings/image-only generators)
        modalities = meta.get("modalities")
        if isinstance(modalities, dict):
            out_mods = modalities.get("output")
            if isinstance(out_mods, list) and "text" not in out_mods:
                continue

        # DashScope international catalog on models.dev also bundles 3rd-party models; prefer native Qwen models first
        native_priority = 1
        if provider_name == "dashscope":
            native_priority = 2 if model_id.lower().startswith(("qwen", "qwq")) else 0

        # Prefer general-purpose base models over niche vertical/experimental suffixes on date ties
        is_niche = any(
            tok in model_id.lower()
            for tok in ("-healthcare", "-legal", "-exp", "-cyber", ":free")
        )
        release = str(meta.get("release_date") or meta.get("last_updated") or "0000-00-00")
        ranked.append((native_priority, release, 0 if is_niche else 1, -len(model_id), model_id))

        cost = meta.get("cost")
        if isinstance(cost, dict):
            try:
                c_in = float(cost.get("input", 0.0))
                c_out = float(cost.get("output", 0.0))
                if c_in >= 0 and c_out >= 0:
                    pricing[model_id] = [round(c_in, 4), round(c_out, 4)]
            except (TypeError, ValueError):
                pass

    # Sort by native priority, newest release_date, general-purpose before niche suffixes, shorter base ID first
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return [mid for _, _, _, _, mid in ranked], pricing


async def _fetch_models_dev_registry(client: httpx.AsyncClient) -> dict[str, Any] | None:
    """Fetch the public `models.dev/api.json` catalog."""
    if os.getenv("BRAIN_DISABLE_REMOTE_CATALOG", "").lower() in ("1", "true", "yes"):
        return None
    try:
        resp = await client.get(MODELS_DEV_URL, timeout=15.0)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                return data
    except (httpx.HTTPError, OSError, ValueError) as e:
        logger.debug("models.dev fetch unavailable: %s", e)
    return None


async def _fetch_direct_provider_models(
    provider_name: str,
    pcfg: PaidProviderConfig,
    client: httpx.AsyncClient,
) -> tuple[list[str], dict[str, list[float]], set[str], str | None]:
    """Query the provider's own `GET {base_url}/models` endpoint."""
    api_key = resolve_secret(pcfg.api_key_env)
    if not api_key and pcfg.kind != "openrouter":
        return [], {}, set(), None

    base = pcfg.base_url.rstrip("/")
    url = f"{base}/models"
    if pcfg.kind == "anthropic":
        headers = {"x-api-key": api_key or "", "anthropic-version": "2023-06-01"}
    elif api_key:
        headers = {"Authorization": f"Bearer {api_key}"}
    else:
        headers = {}

    try:
        resp = await client.get(url, headers=headers, timeout=15.0)
        if resp.status_code != 200:
            return [], {}, set(), f"Provider /models returned HTTP {resp.status_code}"
        raw = resp.json()
        entries = raw.get("data") if isinstance(raw, dict) else raw
        entries_list = list(entries or [])
        ids, pricing = normalize_live_model_ids(provider_name, pcfg.kind, entries_list)
        vision_ids = extract_live_vision_models(pcfg.kind, entries_list)
        return ids, pricing, vision_ids, None
    except (httpx.HTTPError, OSError, ValueError) as e:
        return [], {}, set(), str(e)


async def refresh_provider_catalog(
    provider_name: str,
    *,
    models_dev_payload: dict[str, Any] | None = None,
    force: bool = True,
) -> dict[str, Any]:
    """Dynamically refresh one provider's model list & pricing (direct API -> models.dev -> cache)."""
    cfg = get_config()
    pcfg = cfg.paid_providers.get(provider_name)
    if pcfg is None:
        raise ValueError(f"Unknown paid provider: '{provider_name}'")

    cache = load_catalog_cache()
    cached_entry = cache["providers"].get(provider_name, {})
    now = int(time.time())

    if not force and cached_entry.get("models") and (now - int(cached_entry.get("updated_at", 0))) < CATALOG_TTL_SECONDS:
        return {
            "provider": provider_name,
            "source": "cache",
            "models": list(cached_entry["models"]),
            "updated_at": cached_entry.get("updated_at", 0),
        }

    client = state.http_client
    owns = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=6.0))
        owns = True

    try:
        # Tier 1: Direct provider `/models` API (authenticated, or public for OpenRouter)
        direct_ids, direct_pricing, direct_vision, direct_err = await _fetch_direct_provider_models(
            provider_name, pcfg, client
        )

        # Tier 2: Public `models.dev` catalog (also supplies pricing & vision modalities when Tier 1 lacks them)
        dev_data = models_dev_payload
        if dev_data is None and (not direct_ids or not direct_pricing or not direct_vision):
            dev_data = await _fetch_models_dev_registry(client)

        dev_ids, dev_pricing = (
            parse_models_dev_provider(provider_name, pcfg.kind, dev_data)
            if isinstance(dev_data, dict)
            else ([], {})
        )
        dev_vision = (
            extract_models_dev_vision_models(provider_name, pcfg.kind, dev_data)
            if isinstance(dev_data, dict)
            else set()
        )

        merged_pricing = {**dev_pricing, **direct_pricing}
        merged_vision = sorted(dev_vision | direct_vision)

        if direct_ids:
            final_models = direct_ids
            source = "live_api"
            note = None
        elif dev_ids:
            final_models = dev_ids
            source = "models_dev"
            note = direct_err
        else:
            # Tier 3: Existing disk cache or any user-entered models in brain.toml
            fallback = list(cached_entry.get("models") or pcfg.available_models)
            if pcfg.default_model and pcfg.default_model not in fallback:
                fallback.insert(0, pcfg.default_model)
            return {
                "provider": provider_name,
                "source": "cache" if cached_entry.get("models") else "configured_fallback",
                "models": fallback,
                "note": direct_err or f"Offline / no live catalog available for {provider_name}.",
            }

        cache["providers"][provider_name] = {
            "models": final_models,
            "pricing": merged_pricing,
            "vision_models": merged_vision,
            "source": source,
            "updated_at": now,
        }
        cache["updated_at"] = now
        save_catalog_cache(cache)

        result: dict[str, Any] = {
            "provider": provider_name,
            "source": source,
            "models": final_models,
            "updated_at": now,
        }
        if note:
            result["note"] = note
        return result
    finally:
        if owns:
            await client.aclose()


async def refresh_all_provider_catalogs(*, force: bool = False) -> dict[str, Any]:
    """Refresh all configured paid providers, fetching `models.dev` at most once."""
    cfg = get_config()
    cache = load_catalog_cache()
    now = int(time.time())

    if (
        not force
        and cache.get("updated_at", 0) > 0
        and (now - int(cache["updated_at"])) < CATALOG_TTL_SECONDS
        and all(cache["providers"].get(p, {}).get("models") for p in cfg.paid_providers)
    ):
        return {
            "refreshed": False,
            "source": "cache",
            "providers": {
                p: {
                    "source": cache["providers"][p].get("source", "cache"),
                    "count": len(cache["providers"][p].get("models", [])),
                }
                for p in cfg.paid_providers
            },
        }

    client = state.http_client
    owns = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=6.0))
        owns = True

    try:
        dev_data = await _fetch_models_dev_registry(client)
    finally:
        if owns:
            await client.aclose()

    summary: dict[str, Any] = {}
    for pname in cfg.paid_providers:
        res = await refresh_provider_catalog(pname, models_dev_payload=dev_data, force=force)
        summary[pname] = {
            "source": res.get("source", "unknown"),
            "count": len(res.get("models", [])),
        }

    return {"refreshed": True, "providers": summary}


def get_cached_provider_models(provider_name: str) -> list[str]:
    """Return cached dynamic model IDs for `provider_name` (newest first)."""
    cache = load_catalog_cache()
    entry = cache["providers"].get(provider_name)
    if isinstance(entry, dict) and isinstance(entry.get("models"), list):
        return [str(m) for m in entry["models"] if m]
    return []


def get_cached_provider_source(provider_name: str) -> str:
    """Return the last catalog source (`live_api`, `models_dev`, `cache`, or `none`)."""
    cache = load_catalog_cache()
    entry = cache["providers"].get(provider_name)
    if isinstance(entry, dict) and entry.get("source"):
        return str(entry["source"])
    return "none"


def lookup_dynamic_pricing(model: str, provider_name: str | None = None) -> tuple[float, float] | None:
    """Look up dynamic USD/1M (input, output) token pricing from `.paid_models_cache.json`."""
    if not model:
        return None
    cache = load_catalog_cache()
    providers = cache.get("providers") or {}
    lower = model.lower()

    # Check requested provider first, then search all cached providers
    search_order: list[str] = []
    if provider_name and provider_name in providers:
        search_order.append(provider_name)
    search_order.extend(p for p in providers if p not in search_order)

    for pname in search_order:
        pmap = (providers.get(pname) or {}).get("pricing")
        if not isinstance(pmap, dict):
            continue
        exact = pmap.get(model)
        if isinstance(exact, list) and len(exact) == 2:
            return float(exact[0]), float(exact[1])
        for mid, prices in pmap.items():
            if (mid.lower() == lower or lower.endswith(f"/{mid.lower()}")) and isinstance(prices, list) and len(prices) == 2:
                return float(prices[0]), float(prices[1])
    return None


def is_paid_model_vision_capable(provider_name: str, model_id: str) -> bool | None:
    """Return True/False when vision modality metadata is cached for `provider_name`, else None."""
    if not provider_name or not model_id:
        return None
    cache = load_catalog_cache()
    entry = (cache.get("providers") or {}).get(provider_name)
    if not isinstance(entry, dict) or "vision_models" not in entry:
        return None
    vision_models = entry.get("vision_models")
    if not isinstance(vision_models, list):
        return None
    low = model_id.strip().lower()
    vision_low = {str(m).strip().lower() for m in vision_models}
    if low in vision_low or any(low.endswith(f"/{v}") for v in vision_low):
        return True
    known_models = {str(m).strip().lower() for m in entry.get("models") or []}
    if low in known_models:
        return False
    return None
