"""Unified model registry, dropdown resolution, and OpenAI/Ollama payload normalization."""

from __future__ import annotations

import json
import logging
import os
import re

import httpx

from cortex.prefrontal.config import (
    LLAMACPP_DEFAULT_ARGS,
    detect_llamacpp_binary,
    get_config,
)
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-Orchestrator")

_DEFAULT_QWEN4_MODEL = os.path.expanduser(
    "~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
)

LLAMACPP_BINARY = detect_llamacpp_binary()

MODELS_CONFIG_PATH = os.getenv(
    "MODELS_CONFIG_PATH",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "models.json"),
)

_EXPERT_PROVIDER = os.getenv("EXPERT_PROVIDER", "llamacpp")
EXPERT_CONFIG: dict = {
    "model": os.getenv(
        "EXPERT_MODEL",
        _DEFAULT_QWEN4_MODEL if _EXPERT_PROVIDER == "llamacpp" else "qwen3.8opt:latest",
    ),
    "provider": _EXPERT_PROVIDER,
    "base_url": os.getenv(
        "LLAMACPP_URL" if _EXPERT_PROVIDER == "llamacpp" else "OLLAMA_URL",
        "http://localhost:8080" if _EXPERT_PROVIDER == "llamacpp" else "http://localhost:11434",
    ),
    **({"args": LLAMACPP_DEFAULT_ARGS} if _EXPERT_PROVIDER == "llamacpp" else {}),
}
ROUTER_CONFIG: dict = {
    "model": os.getenv("ROUTER_MODEL", "qwen2.5:1.5b"),
    "provider": "ollama",
    "base_url": os.getenv("OLLAMA_URL", "http://localhost:11434"),
}

EXPERT_MODEL = EXPERT_CONFIG["model"]
ROUTER_MODEL = ROUTER_CONFIG["model"]
DEFAULT_EXPERT_MODEL = "qwen3.8opt:latest"

EXPERT_CTX = 102400
DISTILL_CTX = 65536
CLINE_CTX = 65536

PARAMS_GENERAL = {
    "temperature": 1.0,
    "top_p": 0.95,
    "top_k": 20,
    "min_p": 0.0,
    "presence_penalty": 0.0,
    "repeat_penalty": 1.0,
}

PARAMS_CODING = {
    "temperature": 0.6,
    "top_p": 0.95,
    "top_k": 20,
    "min_p": 0.0,
    "presence_penalty": 0.0,
    "repeat_penalty": 1.15,
}


def expand_config_paths(cfg: dict) -> dict:
    """Return a copy of a model config with `~` expanded in model and CLI args."""
    expanded = dict(cfg)
    model = expanded.get("model", "")
    if isinstance(model, str) and model.startswith("~"):
        expanded["model"] = os.path.expanduser(model)
    if "args" in expanded and isinstance(expanded["args"], list):
        expanded["args"] = [
            os.path.expanduser(a) if isinstance(a, str) and a.startswith("~") else a
            for a in expanded["args"]
        ]
    return expanded


def load_models_registry() -> dict:
    """Load presets & discovery settings live from brain.toml + models.json."""
    cfg = get_config()
    presets = {name: p.model_dump() for name, p in cfg.models.presets.items()}
    if presets:
        return {
            "default_expert": cfg.models.default_expert,
            "presets": presets,
            "auto_discover_ollama": cfg.models.auto_discover_ollama,
            "auto_discover_gguf_dir": cfg.models.auto_discover_gguf_dir,
            "auto_discover_gguf_dirs": list(cfg.models.auto_discover_gguf_dirs),
        }

    if not os.path.isfile(MODELS_CONFIG_PATH):
        return {"presets": {}, "auto_discover_ollama": True, "auto_discover_gguf_dir": "~/models"}
    try:
        with open(MODELS_CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError) as e:
        logger.warning(f"Failed to load {MODELS_CONFIG_PATH}: {e}")
    return {"presets": {}, "auto_discover_ollama": True, "auto_discover_gguf_dir": "~/models"}


def get_default_expert_config() -> dict:
    """Return Bob's default expert config (from models.json/brain.toml or EXPERT_CONFIG)."""
    registry = load_models_registry()
    default_name = registry.get("default_expert")
    presets = registry.get("presets", {})
    if default_name and default_name in presets and not os.getenv("EXPERT_MODEL") and not os.getenv("EXPERT_PROVIDER"):
        return expand_config_paths(presets[default_name])
    return expand_config_paths(EXPERT_CONFIG)


def discover_local_ggufs(registry: dict) -> dict[str, dict]:
    """Discover standalone local GGUF models across all configured GGUF directories."""
    raw_dirs: list[str] = []
    primary = str(registry.get("auto_discover_gguf_dir") or "~/models").strip()
    if primary:
        raw_dirs.append(primary)
    extra_dirs = registry.get("auto_discover_gguf_dirs") or []
    if isinstance(extra_dirs, list):
        for d in extra_dirs:
            s = str(d or "").strip()
            if s:
                raw_dirs.append(s)

    scan_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for d in raw_dirs:
        exp = os.path.abspath(os.path.expanduser(d))
        if exp not in seen_dirs and os.path.isdir(exp):
            seen_dirs.add(exp)
            scan_dirs.append(exp)
    if not scan_dirs:
        return {}

    preset_paths = {
        os.path.abspath(os.path.expanduser(cfg.get("model", "")))
        for cfg in registry.get("presets", {}).values()
        if isinstance(cfg, dict) and cfg.get("model")
    }

    discovered: dict[str, dict] = {}
    seen_files: set[str] = set()
    for gguf_dir in scan_dirs:
        for root, _dirs, files in os.walk(gguf_dir):
            for fname in sorted(files):
                lower = fname.lower()
                if not lower.endswith(".gguf"):
                    continue
                if any(skip in lower for skip in ("mmproj", "engram", "mtp-")):
                    continue
                if re.search(r"-0000[2-9]-of-|-000[1-9]\d-of-", lower):
                    continue
                full_path = os.path.abspath(os.path.join(root, fname))
                if full_path in preset_paths or full_path in seen_files:
                    continue
                seen_files.add(full_path)
                clean_name = re.sub(r"-00001-of-\d+", "", fname[:-5])
                label = f"GGUF: {clean_name}"
                discovered[label] = {
                    "model": full_path,
                    "provider": "llamacpp",
                    "base_url": os.getenv("LLAMACPP_URL", "http://localhost:8080"),
                    "ctx_size": EXPERT_CTX,
                    "args": [
                        "--cache-type-k", "q8_0",
                        "--cache-type-v", "q8_0",
                        "--flash-attn", "on",
                        "--no-mmproj",
                        "--load-mode", "mmap",
                    ],
                }
    return discovered


async def discover_ollama_models(registry: dict) -> list[dict]:
    """Fetch installed Ollama chat models (skipping embedding-only models)."""
    if not registry.get("auto_discover_ollama", True) or state.http_client is None:
        return []
    ollama_url = get_base_url(ROUTER_CONFIG)
    try:
        resp = await state.http_client.get(f"{ollama_url}/api/tags", timeout=3.0)
        if resp.status_code != 200:
            return []
        raw_models = resp.json().get("models", [])
        results = []
        for m in raw_models:
            name = m.get("name", "")
            if not name or any(skip in name.lower() for skip in ("embed", "bge-", "mxbai-")):
                continue
            results.append(m)
        return results
    except (httpx.HTTPError, OSError, ValueError):
        return []


def is_bob_auto(model_name: str) -> bool:
    """True when the request targets Bob's auto-routed persona rather than a specific model."""
    normalized = (model_name or "").strip().lower()
    return normalized in ("", "bob", "bob:latest")


def preset_supports_vision(preset_cfg: dict | None) -> bool:
    """Return True when a local preset explicitly enables vision or passes `--mmproj`."""
    if not isinstance(preset_cfg, dict):
        return False
    if preset_cfg.get("vision") is True:
        return True
    args = preset_cfg.get("args") or []
    return any(str(a) == "--mmproj" or str(a).startswith("--mmproj=") for a in args)


async def resolve_dropdown_model(requested_model: str) -> dict:
    """Resolve an Open WebUI dropdown selection into a provider config dict."""
    registry = load_models_registry()
    presets = registry.get("presets", {})
    cleaned = requested_model.strip()
    without_latest = cleaned[:-7] if cleaned.lower().endswith(":latest") else cleaned

    # 0. Explicit Paid dropdown entry: `Paid: <provider>/<model>`
    if cleaned.lower().startswith("paid:"):
        spec = cleaned[5:].strip()
        if "/" in spec:
            prov_name, model_id = spec.split("/", 1)
            return {
                "provider": "paid",
                "paid_provider": prov_name.strip().lower(),
                "model": model_id.strip(),
                "ctx_size": EXPERT_CTX,
            }

    # 1. Exact or :latest-stripped match against configured presets
    for candidate in (cleaned, without_latest):
        if candidate in presets:
            return expand_config_paths(presets[candidate])
    for pname, pcfg in presets.items():
        if pname.lower() in (cleaned.lower(), without_latest.lower()):
            return expand_config_paths(pcfg)

    # 2. Match against auto-discovered local GGUFs
    ggufs = discover_local_ggufs(registry)
    for candidate in (cleaned, without_latest):
        if candidate in ggufs:
            return expand_config_paths(ggufs[candidate])

    # 3. Direct filesystem path to a GGUF
    expanded_path = os.path.expanduser(cleaned)
    if expanded_path.lower().endswith(".gguf") and os.path.isfile(expanded_path):
        return {
            "model": expanded_path,
            "provider": "llamacpp",
            "base_url": os.getenv("LLAMACPP_URL", "http://localhost:8080"),
            "ctx_size": EXPERT_CTX,
            "args": LLAMACPP_DEFAULT_ARGS,
        }

    # 4. Fallback: Ollama model name
    return {
        "model": cleaned,
        "provider": "ollama",
        "base_url": get_base_url(ROUTER_CONFIG),
        "ctx_size": EXPERT_CTX,
    }


def resolve_config(model_name: str) -> dict:
    """Resolve a model name to its full provider configuration."""
    if model_name == EXPERT_MODEL:
        return EXPERT_CONFIG
    if model_name == ROUTER_MODEL:
        return ROUTER_CONFIG
    return {"model": model_name, "provider": "ollama", "base_url": "http://localhost:11434"}


def is_ollama_provider(config: dict) -> bool:
    """Check if a model config uses the Ollama provider."""
    return config.get("provider", "ollama") == "ollama"


def get_base_url(config: dict) -> str:
    """Get the API base URL from a model config."""
    return config.get("base_url", "http://localhost:11434")


def get_chat_url(config: dict, prefer_native: bool = False) -> str:
    """Get the full chat endpoint URL for a provider."""
    base = get_base_url(config)
    if is_ollama_provider(config) and prefer_native:
        return f"{base}/api/chat"
    return f"{base}/v1/chat/completions"


def docker_to_host_url(url: str) -> str:
    """Convert Docker container URLs to host-accessible URLs."""
    return url.replace("host.docker.internal", "localhost")


def normalize_messages_for_openai(messages: list[dict]) -> list[dict]:
    """Convert Ollama-native chat messages into strict OpenAI / llama-server format."""
    normalized: list[dict] = []
    pending_tc_ids: list[tuple[str, str]] = []

    for msg_idx, raw in enumerate(messages):
        m = dict(raw)
        role = m.get("role", "")

        if "thinking" in m:
            thinking = m.pop("thinking")
            if thinking and "reasoning_content" not in m:
                m["reasoning_content"] = thinking

        if m.get("images"):
            raw_images = m.pop("images")
            text_part = m.get("content") or ""
            parts: list[dict] = []
            if isinstance(text_part, list):
                parts.extend(text_part)
            elif text_part:
                parts.append({"type": "text", "text": str(text_part)})
            for img in raw_images:
                if isinstance(img, str) and img:
                    if img.startswith(("data:", "http://", "https://")):
                        url = img
                    else:
                        mime = (
                            "image/png"
                            if img.startswith("iVBOR")
                            else ("image/webp" if img.startswith("UklGR") else "image/jpeg")
                        )
                        url = f"data:{mime};base64,{img}"
                    parts.append({"type": "image_url", "image_url": {"url": url}})
            m["content"] = parts

        if m.get("tool_calls"):
            fixed_tcs = []
            for tc_idx, tc in enumerate(m["tool_calls"]):
                if not isinstance(tc, dict):
                    continue
                fn = dict(tc.get("function") or {})
                fn_name = fn.get("name", "")
                args = fn.get("arguments", "{}")
                if not isinstance(args, str):
                    args = json.dumps(args, ensure_ascii=False)
                tc_id = tc.get("id") or f"call_{msg_idx}_{tc_idx}"
                fixed_tcs.append({
                    "id": tc_id,
                    "type": tc.get("type") or "function",
                    "function": {"name": fn_name, "arguments": args},
                })
                pending_tc_ids.append((tc_id, fn_name))
            m["tool_calls"] = fixed_tcs
            if m.get("content") is None:
                m["content"] = ""

        if role == "tool":
            tool_name = m.pop("tool_name", None) or m.get("name")
            if tool_name:
                m["name"] = tool_name
            if not m.get("tool_call_id"):
                matched_id = None
                for idx_p, (pid, pname) in enumerate(pending_tc_ids):
                    if not tool_name or pname == tool_name:
                        matched_id = pid
                        pending_tc_ids.pop(idx_p)
                        break
                if matched_id is None and pending_tc_ids:
                    matched_id = pending_tc_ids.pop(0)[0]
                m["tool_call_id"] = matched_id or f"call_{msg_idx}_0"
            content = m.get("content")
            if not isinstance(content, str):
                m["content"] = json.dumps(content, ensure_ascii=False) if content is not None else ""

        normalized.append(m)
    return normalized


def adapt_body(body: dict, config: dict) -> dict:
    """Adapt an Ollama-format request body for the target provider."""
    if is_ollama_provider(config):
        return body

    adapted = {
        "model": body.get("model", config.get("model", "")),
        "messages": normalize_messages_for_openai(body.get("messages", [])),
        "stream": body.get("stream", True),
    }

    options = body.get("options", {})
    for key in ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty", "repeat_penalty"):
        if key in options:
            adapted[key] = options[key]

    if body.get("format") == "json":
        adapted["response_format"] = {"type": "json_object"}

    if "tools" in body:
        adapted["tools"] = body["tools"]
    if "tool_choice" in body:
        adapted["tool_choice"] = body["tool_choice"]
    if adapted.get("stream"):
        adapted["stream_options"] = {"include_usage": True}

    return adapted
