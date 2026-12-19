import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

import context_compactor
import mover

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("Bob-Orchestrator")

# --- STRICT MODEL CONFIG ---
# Each model role is a dict: model name, provider type, and API base URL.
# Supported providers: "ollama", "lmstudio", "llamacpp"
_DEFAULT_QWEN4_MODEL = os.path.expanduser(
    "~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
)

# llama.cpp managed process settings (only used when provider is "llamacpp")
_LOCAL_LLAMA_SERVER = os.path.expanduser("~/llama.cpp/build/bin/llama-server")
LLAMACPP_BINARY = (
    os.getenv("LLAMACPP_BINARY")
    or (_LOCAL_LLAMA_SERVER if os.path.isfile(_LOCAL_LLAMA_SERVER) else None)
    or shutil.which("llama-server")
    or "/usr/local/bin/llama-server"
)
LLAMACPP_DEFAULT_ARGS = [
    "--cache-type-k", "q8_0",
    "--cache-type-v", "q8_0",
    "--flash-attn", "on",
    "--no-mmproj",
    "--load-mode", "mmap",
    "--lazy-mode", "on",
    "-ot", "per_layer_token_embd=CPU",
    "--spec-type", "draft-mtp",
    "--spec-draft-n-max", "2",
    "--temp", "1.0",
    "--top-p", "0.95",
    "--top-k", "20",
    "--min-p", "0.0",
    "--repeat-penalty", "1.0",
    "--presence-penalty", "0.0",
    "--reasoning-budget", "16384",
    "--reasoning-budget-message", "I have planned enough. Now I will stop thinking and write the complete, working solution.",
    "--no-reasoning-preserve",
    "--alias", "Qwen4-35B-A3B",
]

MODELS_CONFIG_PATH = os.getenv(
    "MODELS_CONFIG_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "models.json"),
)

_EXPERT_PROVIDER = os.getenv("EXPERT_PROVIDER", "llamacpp")
EXPERT_CONFIG = {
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
ROUTER_CONFIG = {
    "model": os.getenv("ROUTER_MODEL", "qwen2.5:1.5b"),
    "provider": "ollama",
    "base_url": os.getenv("OLLAMA_URL", "http://localhost:11434"),
}

# Shorthand names (derived from config, used in routing logic throughout)
EXPERT_MODEL = EXPERT_CONFIG["model"]
ROUTER_MODEL = ROUTER_CONFIG["model"]
DEFAULT_EXPERT_MODEL = "qwen3.8opt:latest"  # Legacy Qwen 3.8 custom sampling profile; Qwen 4 uses native defaults

COMFYUI_URL = "http://localhost:8188"
EXPERT_CTX = 102400   # Context for the expert model (100k @ q8_0 KV fits cleanly in 24GB VRAM)
DISTILL_CTX = 65536   # Context for the distillation engine (65k)
CLINE_CTX = 65536     # Context for the Cline agent (65k)

# --- STATE MANAGEMENT ---
gpu_lock = asyncio.Lock()
http_client: httpx.AsyncClient = None
vram_locked = False
expert_warm_until = 0
expert_mode = "general"  # "general" or "coding"
last_comfy_history_count = 0  # Track ComfyUI history count for automated pings

# --- EXPERT PARAMETERS (Thinking Modes) ---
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

# =============================================================================
# PROVIDER MANAGEMENT
# =============================================================================
# Tracks managed llama-server subprocesses and launch commands keyed by model name.
_managed_processes: dict[str, subprocess.Popen] = {}
_managed_cmds: dict[str, list[str]] = {}
# Locks to prevent multiple concurrent startups of the same llama-server.
_llamacpp_locks: dict[str, asyncio.Lock] = {}
# Events to signal when a llama-server is healthy and ready for requests (or failed).
_llamacpp_ready_events: dict[str, asyncio.Event] = {}
# Startup failure messages keyed by model name so waiters fail fast instead of timing out.
_llamacpp_startup_errors: dict[str, str] = {}
# Debounce timer for !build commands to prevent duplicate triggers from client retries.
_last_build_trigger_time = 0.0


def _expand_config_paths(cfg: dict) -> dict:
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


def _load_models_registry() -> dict:
    """Load models.json live so dropdown presets can be updated without restarting."""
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


def _get_default_expert_config() -> dict:
    """Return Bob's default expert config (from models.json default_expert or EXPERT_CONFIG)."""
    registry = _load_models_registry()
    default_name = registry.get("default_expert")
    presets = registry.get("presets", {})
    if default_name and default_name in presets and not os.getenv("EXPERT_MODEL") and not os.getenv("EXPERT_PROVIDER"):
        return _expand_config_paths(presets[default_name])
    return _expand_config_paths(EXPERT_CONFIG)


def _discover_local_ggufs(registry: dict) -> dict[str, dict]:
    """Discover standalone local GGUF models not already covered by a preset."""
    gguf_dir = os.path.expanduser(registry.get("auto_discover_gguf_dir", "~/models"))
    if not os.path.isdir(gguf_dir):
        return {}

    preset_paths = {
        os.path.abspath(os.path.expanduser(cfg.get("model", "")))
        for cfg in registry.get("presets", {}).values()
        if isinstance(cfg, dict) and cfg.get("model")
    }

    discovered: dict[str, dict] = {}
    for root, _dirs, files in os.walk(gguf_dir):
        for fname in sorted(files):
            lower = fname.lower()
            if not lower.endswith(".gguf"):
                continue
            if any(skip in lower for skip in ("mmproj", "engram", "mtp-")):
                continue
            # Skip split shards after 00001
            if re.search(r"-0000[2-9]-of-|-000[1-9]\d-of-", lower):
                continue
            full_path = os.path.abspath(os.path.join(root, fname))
            if full_path in preset_paths:
                continue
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


async def _discover_ollama_models(registry: dict) -> list[dict]:
    """Fetch installed Ollama chat models (skipping embedding-only models)."""
    if not registry.get("auto_discover_ollama", True) or http_client is None:
        return []
    ollama_url = _get_base_url(ROUTER_CONFIG)
    try:
        resp = await http_client.get(f"{ollama_url}/api/tags", timeout=3.0)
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


def _is_bob_auto(model_name: str) -> bool:
    """True when the request targets Bob's auto-routed persona rather than a specific model."""
    normalized = (model_name or "").strip().lower()
    return normalized in ("", "bob", "bob:latest")


async def _resolve_dropdown_model(requested_model: str) -> dict:
    """Resolve an Open WebUI dropdown selection into a provider config dict."""
    registry = _load_models_registry()
    presets = registry.get("presets", {})
    cleaned = requested_model.strip()
    without_latest = cleaned[:-7] if cleaned.lower().endswith(":latest") else cleaned

    # 1. Exact or :latest-stripped match against configured presets
    for candidate in (cleaned, without_latest):
        if candidate in presets:
            return _expand_config_paths(presets[candidate])
    # Case-insensitive preset match
    for pname, pcfg in presets.items():
        if pname.lower() in (cleaned.lower(), without_latest.lower()):
            return _expand_config_paths(pcfg)

    # 2. Match against auto-discovered local GGUFs
    ggufs = _discover_local_ggufs(registry)
    for candidate in (cleaned, without_latest):
        if candidate in ggufs:
            return _expand_config_paths(ggufs[candidate])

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

    # 4. Fallback: Ollama model name (matches any installed Ollama model tag)
    return {
        "model": cleaned,
        "provider": "ollama",
        "base_url": _get_base_url(ROUTER_CONFIG),
        "ctx_size": EXPERT_CTX,
    }


def _resolve_config(model_name: str) -> dict:
    """Resolve a model name to its full provider configuration."""
    if model_name == EXPERT_MODEL:
        return EXPERT_CONFIG
    elif model_name == ROUTER_MODEL:
        return ROUTER_CONFIG
    # Fallback: assume Ollama on default port
    return {"model": model_name, "provider": "ollama", "base_url": "http://localhost:11434"}


def _is_ollama_provider(config: dict) -> bool:
    """Check if a model config uses the Ollama provider."""
    return config.get("provider", "ollama") == "ollama"


def _get_base_url(config: dict) -> str:
    """Get the API base URL from a model config."""
    return config.get("base_url", "http://localhost:11434")


def _get_chat_url(config: dict, prefer_native: bool = False) -> str:
    """
    Get the full chat endpoint URL for a provider.
    Ollama supports both /api/chat (native) and /v1/chat/completions.
    All other providers use /v1/chat/completions exclusively.
    """
    base = _get_base_url(config)
    if _is_ollama_provider(config) and prefer_native:
        return f"{base}/api/chat"
    return f"{base}/v1/chat/completions"


def _normalize_messages_for_openai(messages: list[dict]) -> list[dict]:
    """
    Convert Ollama-native chat messages into strict OpenAI / llama-server format:
    - Adds required `type: "function"`, `id`, and JSON-stringified `arguments` on `tool_calls`
    - Attaches `tool_call_id` and string `content` on `role: "tool"` replies
    - Maps Ollama `thinking` -> `reasoning_content` and `images` -> OpenAI `image_url` parts
    """
    normalized: list[dict] = []
    pending_tc_ids: list[tuple[str, str]] = []

    for msg_idx, raw in enumerate(messages):
        m = dict(raw)
        role = m.get("role", "")

        # Map Ollama `thinking` -> OpenAI `reasoning_content`
        if "thinking" in m:
            thinking = m.pop("thinking")
            if thinking and "reasoning_content" not in m:
                m["reasoning_content"] = thinking

        # Map Ollama `images` (list of base64 strings) -> OpenAI multimodal content list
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
                    url = img if img.startswith(("data:", "http://", "https://")) else f"data:image/jpeg;base64,{img}"
                    parts.append({"type": "image_url", "image_url": {"url": url}})
            m["content"] = parts

        # Normalize assistant `tool_calls`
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

        # Normalize `tool` response messages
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


def _adapt_body(body: dict, config: dict) -> dict:
    """
    Adapt an Ollama-format request body for the target provider.
    Ollama uses an 'options' dict; OpenAI-compatible providers use top-level params.
    Returns the body unchanged for Ollama, or a translated copy for others.
    """
    if _is_ollama_provider(config):
        return body

    adapted = {
        "model": body.get("model", config.get("model", "")),
        "messages": _normalize_messages_for_openai(body.get("messages", [])),
        "stream": body.get("stream", True),
    }

    # Map Ollama `options` to top-level OpenAI parameters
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


def _docker_to_host_url(url: str) -> str:
    """Convert Docker container URLs to host-accessible URLs."""
    return url.replace("host.docker.internal", "localhost")


async def _provider_load(config: dict):
    """Ensure a model is loaded and ready for its provider."""
    provider = config.get("provider", "ollama")
    model = config.get("model", "")

    if provider == "ollama":
        return  # Ollama auto-loads on first request

    elif provider == "lmstudio":
        try:
            logger.info(f"LM Studio: Loading {model}...")
            proc = await asyncio.create_subprocess_exec(
                "lms", "load", model, "-y",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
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
        await _start_llamacpp_server(config)


async def _start_llamacpp_server(config: dict):
    """Start a managed llama-server process and wait for readiness."""
    config = _expand_config_paths(config)
    model = config.get("model", "")
    if not model:
        return

    # Ensure state exists for this model
    if model not in _llamacpp_locks:
        _llamacpp_locks[model] = asyncio.Lock()
    if model not in _llamacpp_ready_events:
        _llamacpp_ready_events[model] = asyncio.Event()

    # Get the ready event early
    ready_event = _llamacpp_ready_events[model]

    async with _llamacpp_locks[model]:
        # Parse config for startup first so we can detect flag/preset changes
        base_url = config.get("base_url", "http://localhost:8080")
        extra_args = list(config.get("args") or LLAMACPP_DEFAULT_ARGS)
        binary = config.get("binary_path", LLAMACPP_BINARY)

        # Parse host/port from base_url
        parsed = urlparse(base_url)
        port = str(parsed.port or 8080)
        # Force bind to 0.0.0.0 so Docker containers (like cline-builder) can connect
        # via host.docker.internal, otherwise 127.0.0.1 blocks them.
        host = "0.0.0.0"

        # Context window: use config override, or fall back to EXPERT_CTX
        ctx_size = str(config.get("ctx_size", EXPERT_CTX))

        # Upstream llama-server flags: keep prompt cache similarity high and Jinja enabled.
        # Context overflow & rolling summarization are handled upstream by context_compactor.py.
        server_args = [
            "--jinja",
            "--slot-prompt-similarity", "0.95",
            "--batch-size", "1024",
            "--ubatch-size", "1024",
        ]

        # Build command: detect HuggingFace repo vs local path
        if "/" in model and not os.path.exists(model):
            cmd = [binary, "-hf", model, "--host", host, "--port", port, "-c", ctx_size, "-np", "1"] + server_args + extra_args
        else:
            cmd = [binary, "-m", model, "--host", host, "--port", port, "-c", ctx_size, "-np", "1"] + server_args + extra_args

        # Stop any OTHER running llama-server (or restart this one if its CLI flags changed)
        for other_model in list(_managed_processes.keys()):
            if other_model != model:
                logger.info(f"llama.cpp: Stopping {other_model} to make room for {model}.")
                await _stop_llamacpp_server({"model": other_model})

        # Check if already running or starting with the SAME command
        if model in _managed_processes:
            proc = _managed_processes[model]
            same_cmd = _managed_cmds.get(model) == cmd
            if proc.poll() is None and same_cmd:
                if ready_event.is_set() and not _llamacpp_startup_errors.get(model):
                    logger.info(f"llama.cpp: {model} is already running and ready.")
                    return
                logger.info(f"llama.cpp: {model} is already starting. Waiting for readiness...")
            else:
                reason = "config changed" if proc.poll() is None else "previous process died"
                logger.info(f"llama.cpp: Restarting {model} ({reason})...")
                await _stop_llamacpp_server({"model": model})
                ready_event.clear()

        if model not in _managed_processes:
            logger.info(f"llama.cpp: Starting: {' '.join(cmd)}")
            ready_event.clear()
            _llamacpp_startup_errors.pop(model, None)

            env = os.environ.copy()
            if "--flash-attn" not in cmd and "-fa" not in cmd:
                env["LLAMA_ARG_FLASH_ATTN"] = "on"

            with open("llama-server.log", "a") as log_file:  # noqa: ASYNC230
                proc = subprocess.Popen(cmd, env=env, stdout=log_file, stderr=subprocess.STDOUT)  # noqa: ASYNC220
            _managed_processes[model] = proc
            _managed_cmds[model] = cmd

            # Start background health-check task bound to this process instance
            asyncio.create_task(_poll_llamacpp_health(model, proc, base_url, ready_event))

    # Wait for the background task to signal readiness (or early startup failure)
    # This happens OUTSIDE the lock, so other requests can enter and 'wait' for the same event
    try:
        await asyncio.wait_for(ready_event.wait(), timeout=120.0)
    except TimeoutError:
        logger.error(f"llama.cpp: Timeout waiting for {model} readiness.")
        raise TimeoutError(f"Model startup timed out: {model}") from None

    startup_error = _llamacpp_startup_errors.get(model)
    if startup_error:
        raise RuntimeError(startup_error)

    logger.info(f"llama.cpp: {model} is confirmed ready.")


async def _poll_llamacpp_health(model: str, proc: subprocess.Popen, base_url: str, ready_event: asyncio.Event):
    """Background task to poll a model's health and signal readiness (or early crash)."""
    deadline = time.time() + 120
    while time.time() < deadline:
        # Abort if this process was superseded or stopped
        if _managed_processes.get(model) is not proc:
            return

        # Fail fast if the subprocess exited during startup (e.g. CUDA OOM or bad CLI flags)
        if proc.poll() is not None:
            msg = (
                f"llama-server for {model} died during startup (code {proc.returncode}). "
                "Check llama-server.log (common cause: CUDA out of memory or invalid args)."
            )
            logger.error(f"llama.cpp: {msg}")
            if _managed_processes.get(model) is proc:
                _managed_processes.pop(model, None)
                _managed_cmds.pop(model, None)
                _llamacpp_startup_errors[model] = msg
                ready_event.set()
            return

        try:
            resp = await http_client.get(f"{base_url}/health", timeout=2.0)
            if _managed_processes.get(model) is not proc:
                return
            if resp.status_code == 200:
                logger.info(f"llama.cpp: Background health-check passed for {model}")
                _llamacpp_startup_errors.pop(model, None)
                ready_event.set()
                return
        except (httpx.HTTPError, OSError):
            pass
        await asyncio.sleep(0.5)

    logger.error(f"llama.cpp: Background health-check TIMED OUT for {model}")


async def _stop_llamacpp_server(config: dict):
    """Stop a managed llama-server process and free its resources."""
    model = config.get("model", "")
    if model in _managed_processes:
        proc = _managed_processes[model]
        if proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 10)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 5)
            logger.info(f"llama.cpp: Stopped {model}")
        del _managed_processes[model]
    _managed_cmds.pop(model, None)
    _llamacpp_startup_errors.pop(model, None)
    if model in _llamacpp_ready_events:
        _llamacpp_ready_events[model].clear()


# --- LIFESPAN ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manages the application lifecycle, initializing and closing the HTTP client."""
    global http_client, last_comfy_history_count
    http_client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
    logger.info("HTTP client initialized.")

    # Synchronize initial ComfyUI history state
    last_comfy_history_count = await get_comfy_history_count()

    # Start periodic background cleanup
    cleanup_task = asyncio.create_task(periodic_cleanup())

    yield
    cleanup_task.cancel()
    await http_client.aclose()
    logger.info("HTTP client closed.")


app = FastAPI(title="Bob: AI Workspace Orchestrator", lifespan=lifespan)

# =============================================================================
# VRAM MANAGEMENT
# =============================================================================

async def get_loaded_models() -> list[str]:
    """Queries all configured providers to identify models currently in VRAM."""
    loaded = []
    checked_ollama_urls = set()

    for cfg in [EXPERT_CONFIG, ROUTER_CONFIG]:
        provider = cfg.get("provider", "ollama")
        base_url = _get_base_url(cfg)

        if provider == "ollama" and base_url not in checked_ollama_urls:
            checked_ollama_urls.add(base_url)
            try:
                resp = await http_client.get(f"{base_url}/api/ps", timeout=2.0)
                if resp.status_code == 200:
                    models = resp.json().get("models", [])
                    loaded.extend([m.get("name", "") for m in models])
            except (httpx.HTTPError, OSError, ValueError):
                pass

        elif provider == "lmstudio":
            try:
                proc = await asyncio.create_subprocess_exec(
                    "lms", "ps",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )
                stdout, _ = await proc.communicate()
                if cfg["model"] in stdout.decode():
                    loaded.append(cfg["model"])
            except (asyncio.SubprocessError, OSError):
                pass

    # Check managed llama.cpp processes
    for model_name, proc in list(_managed_processes.items()):
        if proc.poll() is None:
            loaded.append(model_name)
        else:
            del _managed_processes[model_name]

    return loaded

async def force_unload(model_name: str):
    """
    Unloads a model using the appropriate provider method.
    Resolves the provider from the model name automatically.
    """
    config = _resolve_config(model_name)
    provider = config.get("provider", "ollama")
    base_url = _get_base_url(config)

    try:
        if provider == "ollama":
            logger.info(f"Unloading model (Ollama): {model_name}")
            await http_client.post(
                f"{base_url}/api/generate",
                json={"model": model_name, "keep_alive": 0},
                timeout=5.0
            )
        elif provider == "lmstudio":
            logger.info(f"Unloading model (LM Studio): {model_name}")
            proc = await asyncio.create_subprocess_exec(
                "lms", "unload", model_name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            await proc.communicate()
        elif provider == "llamacpp":
            logger.info(f"Unloading model (llama.cpp): {model_name}")
            await _stop_llamacpp_server(config)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Failed to unload {model_name}: {e}")

async def verified_unload(model_name: str, max_wait: float = 3.0):
    """
    Attempts to unload a model and verifies its removal through short polling.
    For non-Ollama providers, unloads directly without polling.
    """
    config = _resolve_config(model_name)
    provider = config.get("provider", "ollama")

    if provider == "ollama":
        base_url = _get_base_url(config)
        # Check if currently loaded
        try:
            resp = await http_client.get(f"{base_url}/api/ps", timeout=2.0)
            if resp.status_code == 200:
                models = resp.json().get("models", [])
                names = [m.get("name", "") for m in models]
                if not any(model_name in m for m in names):
                    return True
        except (httpx.HTTPError, OSError, ValueError):
            pass

        await force_unload(model_name)

        # Poll for removal
        deadline = time.time() + max_wait
        while time.time() < deadline:
            await asyncio.sleep(0.4)
            try:
                resp = await http_client.get(f"{base_url}/api/ps", timeout=2.0)
                if resp.status_code == 200:
                    models = resp.json().get("models", [])
                    names = [m.get("name", "") for m in models]
                    if not any(model_name in m for m in names):
                        return True
            except (httpx.HTTPError, OSError, ValueError):
                pass

        logger.warning(f"{model_name} persistent in VRAM after {max_wait}s; continuing.")
        return False
    else:
        # Non-Ollama: unload and trust it worked
        await force_unload(model_name)
        await asyncio.sleep(0.5)
        return True


async def sweep_vram_for_expert():
    """
    Ensures the Router model is removed before loading the Expert model.
    This prevents VRAM fragmentation and avoids offloading to slower system RAM.
    """
    loaded = await get_loaded_models()
    if any(ROUTER_MODEL in m for m in loaded):
        logger.info("Sweeping VRAM for Expert model load.")
        await verified_unload(ROUTER_MODEL)


async def sweep_vram_for_target(target_config: dict):
    """
    Ensure conflicting models from other providers or previous dropdown selections
    are unloaded before loading `target_config`, preventing 24GB VRAM overflow.
    """
    target_provider = target_config.get("provider", "ollama")
    target_model = target_config.get("model", "")

    # 1. If switching away from llama.cpp, stop all managed llama-server processes
    if target_provider != "llamacpp":
        for m_name in list(_managed_processes.keys()):
            logger.info(f"VRAM Swap: Stopping llama-server ({m_name}) before loading {target_model}.")
            await _stop_llamacpp_server({"model": m_name})

    # 2. Unload any loaded Ollama models that don't match the target
    ollama_url = _get_base_url(ROUTER_CONFIG)
    try:
        resp = await http_client.get(f"{ollama_url}/api/ps", timeout=3.0)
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

    # 3. Free idle ComfyUI VRAM (fast fail if ComfyUI isn't running)
    if await _is_comfy_reachable() and not await is_comfy_active():
        await free_comfyui()

async def unload_all_llms_for_comfyui():
    """
    Immediately unload all LLM experts (both managed llama-server and Ollama models)
    so ComfyUI / Flux.2 has a clean 24GB VRAM budget before image generation starts.
    """
    global expert_warm_until
    expert_warm_until = 0

    for m_name in list(_managed_processes.keys()):
        logger.info(f"Image Gen VRAM Guard: Stopping llama-server ({m_name}) for ComfyUI.")
        await _stop_llamacpp_server({"model": m_name})

    ollama_url = _get_base_url(ROUTER_CONFIG)
    try:
        resp = await http_client.get(f"{ollama_url}/api/ps", timeout=3.0)
        if resp.status_code == 200:
            for item in resp.json().get("models", []):
                loaded_name = item.get("name", "")
                if loaded_name:
                    logger.info(f"Image Gen VRAM Guard: Unloading Ollama model {loaded_name} for ComfyUI.")
                    await verified_unload(loaded_name)
    except (httpx.HTTPError, OSError, ValueError):
        pass


def _is_image_tool_call_name(name: str) -> bool:
    """Detect Open WebUI / agent image generation or editing tool calls."""
    lower = (name or "").lower()
    return any(kw in lower for kw in ("generate_image", "image_gen", "create_image", "edit_image", "comfy"))


async def free_comfyui():
    """Immediately signals ComfyUI to clear models and release system/video memory."""
    try:
        await http_client.post(
            f"{COMFYUI_URL}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=httpx.Timeout(2.0, connect=0.3),
        )
    except (httpx.HTTPError, OSError):
        pass


async def periodic_cleanup():
    """
    Background loop that periodically sweeps memory if the system is idle.
    Runs every 5 minutes. Also auto-unloads llama-server when the expert
    warm timer expires (mirrors Ollama's native keep_alive behavior).
    """
    while True:
        try:
            await asyncio.sleep(300)  # 5 minute interval
            if not await is_comfy_active() and not gpu_lock.locked():
                logger.info("Periodic idle cleanup triggered.")
                await free_comfyui()

                # Auto-unload any idle llama-server when expert warm period expires
                if not vram_locked and time.time() > expert_warm_until:
                    for m_name, proc in list(_managed_processes.items()):
                        if proc.poll() is None:
                            logger.info(f"Expert warm period expired. Auto-stopping llama-server for {m_name}.")
                            await _stop_llamacpp_server({"model": m_name})
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            logger.error(f"Cleanup Task Error: {e}")
            await asyncio.sleep(60)  # Wait before retry on error


async def _is_comfy_reachable() -> bool:
    """Fast check whether ComfyUI is listening locally so we never block 5s when it's stopped."""
    try:
        resp = await http_client.get(f"{COMFYUI_URL}/queue", timeout=httpx.Timeout(0.5, connect=0.25))
        return resp.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


async def is_comfy_active() -> bool:
    """Checks the ComfyUI queue for active or pending generation jobs."""
    try:
        resp = await http_client.get(f"{COMFYUI_URL}/queue", timeout=httpx.Timeout(1.0, connect=0.25))
        if resp.status_code == 200:
            data = resp.json()
            return len(data.get("queue_running", [])) > 0 or len(data.get("queue_pending", [])) > 0
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return False

async def get_comfy_history_count() -> int:
    """Retrieves the total number of completed prompts from the ComfyUI history."""
    try:
        resp = await http_client.get(f"{COMFYUI_URL}/history", timeout=2.0)
        if resp.status_code == 200:
            return len(resp.json())
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return 0

# =============================================================================
# TRIAGE
# =============================================================================

async def analyze_request(messages: list) -> dict:
    """
    Performs request triage using the Router model to determine task complexity.
    Routes complex logic or coding tasks to the Expert model.
    """
    recent_msgs = [m for m in messages if m.get("role") == "user"][-2:]
    context_text = "\n".join([m.get("content", "") for m in recent_msgs])

    system_msg = (
        "You are the Triage AI for a workspace. Read the user's prompt and evaluate it. "
        "The 'Expert' AI is incredibly busy and expensive. You must only call the Expert if "
        "the complexity is above 6 (e.g., coding, deep logic, advanced math). "
        "Complexity 1-4: Small talk, greetings, simple facts. "
        "Complexity 5-10: Deep logic, advanced math, structural coding. "
        "Guess if the user will need follow-up questions to solve this task (true/false). "
        "Also determine if this is a 'coding' task (True if involves writing code, debugging, or technical WebDev logic). "
        "and if it requires a tool (True if it needs web search). "
        "Respond ONLY in pure JSON format: {\"complexity\": <int>, \"expect_followups\": <bool>, \"requires_tool\": <bool>, \"is_coding\": <bool>}"
    )

    router_config = _resolve_config(ROUTER_MODEL)

    if _is_ollama_provider(router_config):
        payload = {
            "model": ROUTER_MODEL,
            "format": "json",
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": context_text[:1000]}
            ],
            "stream": False,
            "keep_alive": 0,
            "options": {"temperature": 0.0, "num_ctx": 2048}
        }
        url = f"{_get_base_url(router_config)}/api/chat"
    else:
        payload = {
            "model": ROUTER_MODEL,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": context_text[:1000]}
            ],
            "stream": False,
            "temperature": 0.0,
        }
        url = f"{_get_base_url(router_config)}/v1/chat/completions"

    try:
        await _provider_load(router_config)
        resp = await http_client.post(url, json=payload, timeout=10.0)
        if resp.status_code == 200:
            resp_data = resp.json()
            if _is_ollama_provider(router_config):
                content = resp_data.get("message", {}).get("content", "{}")
            else:
                content = resp_data.get("choices", [{}])[0].get("message", {}).get("content", "{}")
            data = json.loads(content)
            return {
                "complexity": int(data.get("complexity", 1)),
                "followups": bool(data.get("expect_followups", False)),
                "requires_tool": bool(data.get("requires_tool", False)),
                "is_coding": bool(data.get("is_coding", False))
            }
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Router network/parsing error: {e}")

    return {"complexity": 1, "followups": False, "requires_tool": False, "is_coding": False}

# =============================================================================
# STREAMING
# =============================================================================

async def stream_proxy(url: str, body: dict, lock: asyncio.Lock,
                       is_native: bool = False, backend_is_ollama: bool = True,
                       request_headers: dict | None = None,
                       response_model: str = "Bob",
                       enable_scrubber: bool = False):
    """
    Proxies a streaming response from the backend AI model while managing VRAM locks.
    Handles format translation between Ollama and OpenAI-compatible backends/clients.
    
    Args:
        is_native: True if the CLIENT expects Ollama-native format (/api/chat).
        backend_is_ollama: True if the BACKEND sends Ollama-native format.
        request_headers: Headers from the initial request (for X-No-Scrub).
        response_model: Model name stamped onto outgoing stream chunks.
        enable_scrubber: Enable Cline XML tool-tag scrubber (off for normal chat so
                         code blocks, generics, and HTML stream verbatim).
    """
    if request_headers is None:
        request_headers = {}
    lock_released = False
    turn_throughput = 0  # Character counter to detect infinite reasoning loops
    sent_done = False
    has_client_tools = bool(body.get("tools"))

    # Native /api/chat translation state (buffered until [DONE] so timings & tool_calls are complete)
    accumulated_tool_calls: dict[int, dict] = {}
    captured_timings: dict = {}
    captured_usage: dict = {}
    pending_finish_reason: str | None = None
    total_content_chars = 0
    total_reasoning_chars = 0

    def _release():
        nonlocal lock_released
        if not lock_released:
            lock_released = True
            try:
                lock.release()
            except RuntimeError:
                pass

    def _build_native_done_chunk(content_text: str = "") -> dict:
        chunk: dict = {
            "model": response_model,
            "message": {"role": "assistant", "content": content_text},
            "done": True,
            "done_reason": pending_finish_reason or "stop",
        }
        prompt_n = captured_timings.get("prompt_n")
        if prompt_n is None:
            prompt_n = captured_usage.get("prompt_tokens")
        pred_n = captured_timings.get("predicted_n")
        if pred_n is None:
            pred_n = captured_usage.get("completion_tokens")
        prompt_ms = captured_timings.get("prompt_ms")
        pred_ms = captured_timings.get("predicted_ms")

        if prompt_n is not None:
            chunk["prompt_eval_count"] = int(prompt_n)
        if prompt_ms is not None:
            chunk["prompt_eval_duration"] = max(1, int(float(prompt_ms) * 1_000_000))
        if pred_n is not None:
            chunk["eval_count"] = int(pred_n)
        if pred_ms is not None:
            chunk["eval_duration"] = max(1, int(float(pred_ms) * 1_000_000))
        if prompt_ms is not None or pred_ms is not None:
            total_ms = float(prompt_ms or 0.0) + float(pred_ms or 0.0)
            chunk["total_duration"] = max(1, int(total_ms * 1_000_000))
        return chunk

    def _build_native_tool_call_chunks() -> list[dict]:
        """Translate accumulated OpenAI streamed tool_calls for Ollama native clients."""
        if not accumulated_tool_calls:
            return []
        if has_client_tools:
            ollama_tcs = []
            for idx in sorted(accumulated_tool_calls):
                tc = accumulated_tool_calls[idx]
                raw_args = tc.get("arguments", "")
                try:
                    parsed_args = json.loads(raw_args) if raw_args else {}
                except json.JSONDecodeError:
                    parsed_args = {"raw": raw_args}
                ollama_tcs.append({
                    "id": tc.get("id") or f"call_{idx}",
                    "type": "function",
                    "index": idx,
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": parsed_args,
                    },
                })
            return [{
                "model": response_model,
                "message": {"role": "assistant", "content": "", "tool_calls": ollama_tcs},
                "done": False,
            }]
        # Fallback if model emitted tool_calls even though no tools were requested:
        # surface the payload cleanly as visible content so generated code never vanishes!
        rendered_parts = []
        for idx in sorted(accumulated_tool_calls):
            tc = accumulated_tool_calls[idx]
            name = tc.get("name", "output")
            raw_args = tc.get("arguments", "")
            try:
                parsed = json.loads(raw_args) if raw_args else {}
                if isinstance(parsed, dict):
                    code_val = parsed.get("content") or parsed.get("code") or parsed.get("html") or parsed.get("source")
                    if isinstance(code_val, str) and code_val.strip():
                        lang = parsed.get("language") or ("html" if "<html" in code_val.lower() or "<!doctype" in code_val.lower() else "")
                        rendered_parts.append(f"```{lang}\n{code_val}\n```")
                        continue
            except json.JSONDecodeError:
                pass
            if raw_args:
                rendered_parts.append(f"```json\n// {name}\n{raw_args}\n```")
        if rendered_parts:
            return [{
                "model": response_model,
                "message": {"role": "assistant", "content": "\n\n" + "\n\n".join(rendered_parts)},
                "done": False,
            }]
        return []

    # Backend sends native Ollama line-JSON only when both backend is Ollama AND
    # the URL targets /api/chat (indicated by the client requesting native format).
    backend_sends_native = backend_is_ollama and is_native

    try:
        async with http_client.stream("POST", url, json=body, timeout=600.0) as resp:
            if resp.status_code != 200:
                error_body = ""
                async for chunk in resp.aiter_bytes():
                    error_body += chunk.decode("utf-8", errors="ignore")
                error_msg = error_body[:200].strip() or "Backend unavailable"
                logger.error(f"Backend error ({resp.status_code}): {error_body[:500]}")
                if is_native:
                    yield f'{json.dumps({"model": response_model, "message": {"role": "assistant", "content": f"⚠️ {error_msg}"}, "done": True})}\n'.encode()
                else:
                    err_chunk = {"id": "chatcmpl-Bob", "object": "chat.completion.chunk", "model": response_model,
                                  "choices": [{"index": 0, "delta": {"content": f"⚠️ {error_msg}"}, "finish_reason": "stop"}]}
                    yield f"data: {json.dumps(err_chunk)}\n\n".encode()
                    yield b"data: [DONE]\n\n"
                return

            line_iter = resp.aiter_lines().__aiter__()

            # Only run the Cline XML scrubber when explicitly enabled AND not disabled by header
            scrub_disabled = (not enable_scrubber) or (request_headers.get("X-No-Scrub", "false").lower() == "true")

            # Non-destructive heartbeat logic
            next_line_task = asyncio.create_task(line_iter.__anext__())

            # Syntax Scrubber state (only active when enable_scrubber=True)
            content_buffer = ""
            lookahead_buffer = ""  # For split-chunk tag reconstruction
            in_tool_tag = False
            in_progress_block = False
            active_tag_name = ""
            seen_openers = set()

            while True:
                try:
                    # Wait for next line or heartbeat timeout (60s)
                    done, _ = await asyncio.wait(
                        [next_line_task],
                        timeout=60.0,
                        return_when=asyncio.FIRST_COMPLETED
                    )

                    if next_line_task not in done:
                        # Timeout! Send keeping-alive pulse (only valid in SSE mode; NDJSON ignores comments poorly)
                        if not is_native:
                            yield b": heartbeat\n\n"
                        continue

                    # Task is done, get the line
                    try:
                        line = next_line_task.result()
                        # Prepare the next line task immediately
                        next_line_task = asyncio.create_task(line_iter.__anext__())
                    except StopAsyncIteration:
                        break

                    if not line:
                        continue
                except Exception as e:  # noqa: BLE001
                    logger.error(f"Iterator error: {e}")
                    break

                if backend_sends_native:
                    # Path 1: Ollama backend -> Native client (direct proxy)
                    try:
                        data = json.loads(line)
                        data["model"] = response_model
                        msg_tcs = (data.get("message") or {}).get("tool_calls") or []
                        if any(_is_image_tool_call_name((tc.get("function") or {}).get("name", "")) for tc in msg_tcs if isinstance(tc, dict)):
                            await unload_all_llms_for_comfyui()
                        if data.get("done"):
                            sent_done = True
                        yield f"{json.dumps(data)}\n".encode()
                    except (json.JSONDecodeError, TypeError, KeyError):
                        yield f"{line}\n".encode()
                else:
                    # Backend sends OpenAI SSE format (data: {json})
                    if not line.startswith("data: "):
                        continue
                    if line == "data: [DONE]":
                        # Flush any remaining buffered scrubber text BEFORE terminating the stream
                        final_fix = lookahead_buffer
                        lookahead_buffer = ""
                        if in_tool_tag and active_tag_name:
                            if content_buffer:
                                final_fix += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                content_buffer = ""
                            final_fix += f"</{active_tag_name}>"
                            in_tool_tag = False
                            active_tag_name = ""

                        # If the model invoked an image-generation tool, evict Expert from VRAM
                        # BEFORE Open WebUI forwards the job to ComfyUI.
                        if any(_is_image_tool_call_name(tc.get("name", "")) for tc in accumulated_tool_calls.values()):
                            await unload_all_llms_for_comfyui()

                        if is_native:
                            if not sent_done:
                                tc_count = len(accumulated_tool_calls)
                                for tc_chunk in _build_native_tool_call_chunks():
                                    yield f"{json.dumps(tc_chunk)}\n".encode()
                                accumulated_tool_calls.clear()
                                sent_done = True
                                logger.info(
                                    f"[Stream] done: model={response_model} finish={pending_finish_reason} "
                                    f"content={total_content_chars}c reasoning={total_reasoning_chars}c tool_calls={tc_count}"
                                )
                                yield f"{json.dumps(_build_native_done_chunk(final_fix))}\n".encode()
                        else:
                            if final_fix:
                                flush_chunk = {
                                    "id": "chatcmpl-Bob",
                                    "object": "chat.completion.chunk",
                                    "model": response_model,
                                    "choices": [{"index": 0, "delta": {"content": final_fix}, "finish_reason": None}],
                                }
                                yield f"data: {json.dumps(flush_chunk)}\n\n".encode()
                            yield b"data: [DONE]\n\n"
                            sent_done = True
                        continue

                    try:
                        data = json.loads(line[6:])
                    except (json.JSONDecodeError, TypeError):
                        continue

                    # Always capture timings & usage even on trailing `choices: []` chunks
                    if isinstance(data.get("timings"), dict):
                        captured_timings.update(data["timings"])
                    if isinstance(data.get("usage"), dict):
                        captured_usage.update(data["usage"])

                    choices = data.get("choices") or []
                    if not choices:
                        # Forward usage/timings chunk cleanly for OpenAI SSE clients; native clients get it on [DONE]
                        if not is_native and (data.get("usage") or data.get("timings")):
                            data["model"] = response_model
                            yield f"data: {json.dumps(data)}\n\n".encode()
                        continue

                    data["model"] = response_model
                    if "id" in data:
                        data["id"] = "chatcmpl-Bob"

                    choice0 = choices[0]
                    delta = choice0.get("delta") or {}
                    finish_reason = choice0.get("finish_reason")
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    delta_tool_calls = delta.get("tool_calls") or []
                    total_content_chars += len(content)
                    total_reasoning_chars += len(reasoning)

                    # Accumulate streamed tool_calls (for Ollama native translation & image-gen VRAM guard)
                    if delta_tool_calls:
                        for tc in delta_tool_calls:
                            idx = tc.get("index", 0)
                            entry = accumulated_tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["arguments"] += fn["arguments"]

                    # Safety Monitor: 100k capacity for runaway generation loops
                    if content and not in_tool_tag:
                        turn_throughput += len(content)
                        if turn_throughput > 100000:
                            logger.error(f"[Safety Monitor] Analytical capacity exceeded ({turn_throughput} chars). Triggering stability protocol.")
                            closure = ""
                            if in_tool_tag and active_tag_name:
                                closure = f"</{active_tag_name}>\n\n[STABILITY MONITOR: Analytical capacity reached.]\n\n"
                            capped = content + closure + "\n\n[STABILITY PROTOCOL: Analytical reasoning capacity exceeded (100k).]"
                            if is_native:
                                sent_done = True
                                yield f"{json.dumps(_build_native_done_chunk(capped))}\n".encode()
                            else:
                                delta["content"] = capped
                                choice0["finish_reason"] = "length"
                                yield f"data: {json.dumps(data)}\n\n".encode()
                                yield b"data: [DONE]\n\n"
                                sent_done = True
                            return

                    if content and not scrub_disabled:
                        # Look-Ahead Reconstruction: Handle Cline XML tags split across chunks
                        raw_content = lookahead_buffer + content
                        lookahead_buffer = ""

                        if "<" in raw_content and ">" not in raw_content[raw_content.rfind("<"):]:
                            split_idx = raw_content.rfind("<")
                            if len(raw_content) - split_idx < 100:
                                lookahead_buffer = raw_content[split_idx:]
                                content = raw_content[:split_idx]
                                delta["content"] = content
                            else:
                                content = raw_content
                        else:
                            content = raw_content

                        scrub_targets = ["thinking", "thought", "thought_process", "read_file", "write_to_file", "execute_command"]
                        for key, value in list(delta.items()):
                            if isinstance(value, str) and value:
                                for opener in re.findall(r'<\s*([a-zA-Z0-9_]+)\s*>', value):
                                    seen_openers.add(opener.lower())
                                closures = re.findall(r'</\s*([a-zA-Z0-9_]+)\s*>', value, re.IGNORECASE)
                                for closure in closures:
                                    if closure.lower() not in seen_openers and closure.lower() in scrub_targets:
                                        logger.warning(f"[Scrubber] Stripped dangling tag from delta['{key}']: </{closure}>")
                                        value = re.sub(f'</\\s*{re.escape(closure)}\\s*>', "", value, flags=re.IGNORECASE)
                                delta[key] = value

                        content = delta.get("content") or ""

                        if in_tool_tag:
                            if "<task_progress>" in content:
                                in_progress_block = True
                                content_buffer += content
                                content = " "
                            elif "</task_progress>" in content:
                                in_progress_block = False
                                content_buffer += content
                                content = " "
                            elif active_tag_name and f"</{active_tag_name}>" in content:
                                if content_buffer:
                                    clean_progress = content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                    content = content + "\n\n" + clean_progress
                                    content_buffer = ""
                                in_tool_tag = False
                                active_tag_name = ""
                            elif in_progress_block:
                                content_buffer += content
                                content = " "
                        else:
                            tag_match = re.search(r'<([a-z0-9_]+)>', content)
                            if tag_match:
                                tag_name = tag_match.group(1)
                                if tag_name in ["read_file", "write_to_file", "search_files", "execute_command",
                                                "list_files", "list_dir", "grep_search", "read_browser_page",
                                                "replace_in_file", "insert_content", "ask_followup_question", "attempt_completion"]:
                                    in_tool_tag = True
                                    active_tag_name = tag_name
                                    logger.info(f"[Scrubber] Detected tool call across window: <{tag_name}>.")
                        delta["content"] = content

                    # Flush any held lookahead buffer BEFORE emitting the final finish_reason chunk
                    if finish_reason is not None and (lookahead_buffer or (in_tool_tag and active_tag_name)):
                        tail_flush = lookahead_buffer
                        lookahead_buffer = ""
                        if in_tool_tag and active_tag_name:
                            if content_buffer:
                                tail_flush += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                content_buffer = ""
                            tail_flush += f"</{active_tag_name}>"
                            in_tool_tag = False
                            active_tag_name = ""
                        content = content + tail_flush
                        delta["content"] = content

                    if is_native:
                        # Path 2: OpenAI SSE backend -> Ollama native /api/chat NDJSON
                        # Defer `done: True` until `data: [DONE]` so we capture trailing `timings` & `tool_calls`.
                        if finish_reason is not None:
                            pending_finish_reason = finish_reason
                        if not content and not reasoning:
                            continue
                        msg_obj: dict = {"role": "assistant", "content": content}
                        if reasoning:
                            msg_obj["thinking"] = reasoning
                        ollama_chunk: dict = {
                            "model": response_model,
                            "message": msg_obj,
                            "done": False,
                        }
                        yield f"{json.dumps(ollama_chunk)}\n".encode()
                    else:
                        # Path 3: OpenAI SSE backend -> OpenAI SSE client (direct proxy)
                        yield f"data: {json.dumps(data)}\n\n".encode()

            # FINAL FLUSH: Only if the stream ended without sending a done marker
            if not sent_done:
                final_fix = lookahead_buffer
                if in_tool_tag and active_tag_name:
                    if content_buffer:
                        final_fix += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                    final_fix += f"</{active_tag_name}>"
                if is_native:
                    for tc_chunk in _build_native_tool_call_chunks():
                        yield f"{json.dumps(tc_chunk)}\n".encode()
                    yield f"{json.dumps(_build_native_done_chunk(final_fix))}\n".encode()
                else:
                    if final_fix:
                        final_chunk = {"id": "chatcmpl-Bob", "object": "chat.completion.chunk", "model": response_model,
                                       "choices": [{"index": 0, "delta": {"content": final_fix}, "finish_reason": "stop"}]}
                        yield f"data: {json.dumps(final_chunk)}\n\n".encode()
                    yield b"data: [DONE]\n\n"

    except (GeneratorExit, asyncio.CancelledError):
        pass
    except Exception as e:  # noqa: BLE001
        logger.error(f"Stream proxy error: {e}")
        if is_native:
            yield f'{json.dumps({"model": response_model, "message": {"role": "assistant", "content": f"⚠️ Error: {e!s}"}, "done": True})}\n'.encode()
        else:
            err_chunk = {"id": "chatcmpl-Bob", "object": "chat.completion.chunk", "model": response_model,
                          "choices": [{"index": 0, "delta": {"content": f"\n\n⚠️ **Error:** {e!s}"}, "finish_reason": "error"}]}
            yield f"data: {json.dumps(err_chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"
    finally:
        _release()

# =============================================================================
# API ENDPOINTS
# =============================================================================

@app.get("/api/tags")
@app.get("/v1/models")
async def list_models(request: Request):
    """
    Returns Bob (auto-routed persona) plus all configured presets from models.json,
    installed Ollama chat models, and discovered local GGUFs for Open WebUI's dropdown.
    """
    is_tags = "tags" in str(request.url)
    now_ts = int(time.time())
    registry = _load_models_registry()

    def _entry(name: str, family: str = "llama", param_size: str = "Expert", quant: str = "Q8_0", size: int = 0) -> dict:
        if is_tags:
            return {
                "name": name,
                "model": name,
                "modified_at": "2026-12-18T00:00:00Z",
                "size": size,
                "digest": f"brain-{abs(hash(name))}",
                "details": {"family": family, "parameter_size": param_size, "quantization_level": quant},
            }
        return {"id": name, "object": "model", "created": now_ts, "owned_by": "br.ai.n"}

    models_list: list[dict] = [_entry("Bob", family="orchestrator", param_size="Auto", quant="Dynamic")]
    seen: set[str] = {"bob"}

    # 1. Presets from models.json (e.g. Qwen4-35B (llama.cpp), Qwen4-35B Vision (llama.cpp))
    for preset_name, preset_cfg in registry.get("presets", {}).items():
        if not isinstance(preset_cfg, dict) or preset_name.lower() in seen:
            continue
        provider = preset_cfg.get("provider", "llamacpp")
        seen.add(preset_name.lower())
        models_list.append(_entry(preset_name, family=provider, param_size="Preset", quant="Custom"))

    # 2. Auto-discovered Ollama models
    for om in await _discover_ollama_models(registry):
        name = om.get("name", "")
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        if is_tags:
            models_list.append(om)
        else:
            models_list.append(_entry(name, family="ollama"))

    # 3. Extra standalone local GGUFs under auto_discover_gguf_dir
    for gguf_label in _discover_local_ggufs(registry):
        if gguf_label.lower() in seen:
            continue
        seen.add(gguf_label.lower())
        models_list.append(_entry(gguf_label, family="llamacpp", param_size="GGUF", quant="Local"))

    if is_tags:
        return JSONResponse(content={"models": models_list})
    return JSONResponse(content={"object": "list", "data": models_list})


@app.post("/api/show")
async def show_model(request: Request):
    """Provide model metadata to Open WebUI (proxying Ollama models directly)."""
    body = await request.json()
    requested = (body.get("name") or body.get("model") or "Bob").strip()

    if _is_bob_auto(requested):
        cfg = _get_default_expert_config()
    else:
        cfg = await _resolve_dropdown_model(requested)

    if _is_ollama_provider(cfg):
        try:
            resp = await http_client.post(
                f"{_get_base_url(cfg)}/api/show",
                json={"name": cfg.get("model", requested)},
                timeout=5.0,
            )
            if resp.status_code == 200:
                return JSONResponse(content=resp.json())
        except (httpx.HTTPError, OSError, ValueError):
            pass

    ctx = int(cfg.get("ctx_size", EXPERT_CTX))
    caps = ["completion", "tools"]
    if cfg.get("vision") or any(str(a) == "--mmproj" for a in cfg.get("args", [])):
        caps.append("vision")
    return JSONResponse(
        content={
            "modelfile": f"# Managed by br.ai.n ({cfg.get('provider', 'llamacpp')})",
            "parameters": f"num_ctx {ctx}",
            "details": {"family": cfg.get("provider", "llamacpp"), "parameter_size": "35B", "quantization_level": "IQ4_XS"},
            "model_info": {"general.architecture": "qwen4_moe", "llama.context_length": ctx},
            "capabilities": caps,
        }
    )

@app.get("/health")
async def health_check():
    """Debug state."""
    loaded = await get_loaded_models()
    return JSONResponse(content={
        "loaded_models": loaded,
        "expert_warm": time.time() < expert_warm_until,
        "expert_mode": expert_mode,
        "vram_locked": vram_locked,
        "gpu_lock_held": gpu_lock.locked()
    })

@app.post("/v1/shutdown_expert")
async def shutdown_expert():
    """Explicitly shutdown any managed expert processes and release VRAM."""
    global expert_warm_until, vram_locked
    expert_warm_until = 0
    vram_locked = False

    killed_count = 0
    for model_name, proc in list(_managed_processes.items()):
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

        # Cleanup state
        _managed_processes.pop(model_name, None)
        if model_name in _llamacpp_ready_events:
            _llamacpp_ready_events[model_name].clear()

    try:
        # Use killall as a universal sweep for any binary name match
        subprocess.run(["killall", "-9", "llama-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)  # noqa: ASYNC221
        logger.info("VRAM Cleanup: Executed killall -9 llama-server sweep.")
    except (subprocess.SubprocessError, OSError):
        pass

    logger.info(f"VRAM Cleanup: Terminated {killed_count} tracked expert processes.")
    return JSONResponse(content={"status": "ok", "processes_killed": killed_count})

def _extract_message_text(content) -> str:
    """Safely extract plain text from str, None, or OpenAI multimodal content lists."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _resolve_confined_path(root_dir: str, rel_path: str) -> str | None:
    """Resolve rel_path inside root_dir and ensure symlinks/traversal cannot escape root_dir."""
    if not root_dir or rel_path is None:
        return None
    real_root = os.path.realpath(root_dir)
    candidate = os.path.join(real_root, rel_path) if rel_path else real_root
    real_target = os.path.realpath(candidate)
    try:
        if os.path.commonpath([real_root, real_target]) != real_root:
            return None
    except ValueError:
        return None
    return real_target


def _latest_builder_container() -> str:
    """Return the most recent cline-builder container name without invoking a shell."""
    result = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=cline-builder", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return ""
    for line in result.stdout.splitlines():
        name = line.strip()
        if name:
            return name
    return ""


@app.post("/api/chat")
@app.post("/v1/chat/completions")
async def proxy_ollama(request: Request):
    """
    Main entry point for AI chat requests.
    Handles orchestration, triage, interception, and VRAM management.
    """
    global vram_locked, expert_warm_until, expert_mode, last_comfy_history_count

    body = await request.json()
    requested_model = (body.get("model") or "Bob").strip()
    is_explicit_model = not _is_bob_auto(requested_model)
    is_streaming = body.get("stream", True)
    messages = body.get("messages", [])
    path = str(request.url.path)
    is_native = "/api/chat" in path

    is_background_task = False
    if messages:
        last_msg = messages[-1]
        last_content = _extract_message_text(last_msg.get("content")).lower()
        role = last_msg.get("role", "")

        # 1. Generation State Tracking
        is_busy = await is_comfy_active()
        current_history_count = await get_comfy_history_count()
        has_finished_gen = current_history_count > last_comfy_history_count
        has_gen_signal = is_busy or has_finished_gen

        # 2. Categorization
        # Detect UI-injected context tags
        system_content = "".join(
            _extract_message_text(m.get("content")) for m in messages if m.get("role") == "system"
        ).lower()
        has_injected_context = "the requested image has been created" in system_content or "<context>" in system_content

        # Background tasks (Follow-ups, titles, etc.)
        is_suggestion_ping = any(kw in last_content for kw in ["suggest 3-5", "generate a title", "generate a short title", "summarize", "short label", "tags"])

        # Suppress suggestions immediately after a build launch to conserve VRAM for the 35B Expert
        if is_suggestion_ping and any("build pipeline" in str(m.get("content", "")).lower() for m in messages[-3:]):
            logger.info("Suppressing suggestion ping due to recent build pipeline trigger.")
            is_suggestion_ping = False

        # Prompt Expansion (Inhibited by policy)
        is_expansion_ping = "generate a detailed prompt" in last_content or "### task:\ngenerate a detailed prompt" in last_content

        # Image Descriptions
        description_keywords = ["describe", "analyze", "summarize", "tell me about", "what is in this", "what do you see", "explain the image"]
        is_description_ping = has_injected_context or (
            any(kw in last_content for kw in description_keywords) and ("### task:" in last_content or len(last_content) < 400)
        )

        # Tool results
        is_tool_result = (role == "tool")
        is_image_tool = is_tool_result and any(kw in last_content for kw in ["![", "comfy", "image_url", "image/"])
        is_search_tool = is_tool_result and not is_image_tool

        # Search Intent (In user prompt)
        search_triggers = [
            "google", "find on the web", "look up", "latest news", "recent news", "current weather",
            "what is the price of", "what is the status of", "current events", "today",
            "recently", "latest version of"
        ]
        is_search_query = (role == "user") and any(kw in last_content for kw in search_triggers)

        # Image Intent (In user prompt)
        image_triggers = ["generate an image", "create an image", "create a picture", "draw a", "make an image", "flux", "comfyui"]
        is_image_query = (role == "user") and any(kw in last_content for kw in image_triggers)

        # History-based Search Detection (Check only last 2 messages)
        has_search_history = any(
            (m.get("role") == "tool" or "retrieved" in str(m.get("content", "")).lower() or "sources" in str(m.get("content", "")).lower())
            and not any(kw in str(m.get("content", "")).lower() for kw in ["![", "comfy", "image_url", "image/"])
            for m in messages[-2:]
        )

        # 3. Interception Rules
        # Rule A: Silence image tool outputs
        if is_image_tool:
            last_comfy_history_count = current_history_count
            asyncio.create_task(free_comfyui())
            return _silent_response(is_native)

        # Rule B: Silence expansions and fresh-image descriptions
        should_kill_comment = (is_description_ping and has_gen_signal)
        if should_kill_comment or is_expansion_ping:
            last_comfy_history_count = current_history_count
            asyncio.create_task(free_comfyui())
            return _silent_response(is_native)

        # Rule C: Route background pings to small model (never hijack explicit user image uploads)
        has_user_images = bool(last_msg.get("images")) or (
            isinstance(last_msg.get("content"), list)
            and any(isinstance(i, dict) and i.get("type") == "image_url" for i in last_msg["content"])
        )
        is_background_task = (
            (is_suggestion_ping or is_description_ping or is_expansion_ping)
            and not (is_search_tool or is_search_query or has_search_history or is_image_query or has_user_images)
        )

        # Rule D: Signal Reset (Manual user turns clear the state)
        if (role == "user" and
            not (is_suggestion_ping or is_description_ping or is_expansion_ping or "### task:" in last_content) and
            current_history_count != last_comfy_history_count):
            last_comfy_history_count = current_history_count
            asyncio.create_task(free_comfyui())

        # Rule E: Suppress background tasks following maintenance commands
        maintenance_commands = ["!status", "!stop", "!move", "!build", "!lock", "!unlock", "!doctor"]
        is_maintenance_followup = False
        if is_background_task and len(messages) >= 3:
            prev_user_msg = (
                _extract_message_text(messages[-3].get("content")).lower()
                if messages[-3].get("role") == "user"
                else ""
            )
            if any(cmd in prev_user_msg for cmd in maintenance_commands):
                is_maintenance_followup = True

        if is_maintenance_followup:
            logger.info("Maintenance follow-up detected: Silencing background task.")
            return _silent_response(is_native)

        # Rule F: Suppress background tasks during active build pipelines
        if is_background_task and await is_pipeline_active():
            logger.info("Pipeline active: Silencing background task to save VRAM.")
            return _silent_response(is_native)

    # =============================================================================

    # 2. Fast Exit for Background Traffic (never hijack legitimate non-streaming user requests)
    if is_background_task and not is_streaming and (time.time() < expert_warm_until or vram_locked):
        return _silent_response(is_native, "Analyzing...")

    # 3. Early Command Handling (Before Lock)
    prompt_lower = _extract_message_text(messages[-1].get("content")).lower() if messages else ""
    if not is_background_task:
        if "!lock" in prompt_lower:
            vram_locked = True
            return _command_response("🔒 **VRAM Locked.** Expert model is persistent.", is_streaming, is_native)
        elif "!unlock" in prompt_lower:
            vram_locked = False
            expert_warm_until = 0
            for m_name in list(_managed_processes.keys()):
                await _stop_llamacpp_server({"model": m_name})
            for loaded_name in await get_loaded_models():
                await verified_unload(loaded_name)
            await verified_unload(ROUTER_MODEL)
            await free_comfyui()
            return _command_response("🔓 **VRAM Unlocked.** Memory cleared (Expert, Router, & ComfyUI).", is_streaming, is_native)
        elif "!code" in prompt_lower:
            expert_mode = "coding"
            logger.info("Command: Switched to Coding Mode.")
        elif "!general" in prompt_lower:
            expert_mode = "general"
            logger.info("Command: Switched to General Mode.")
        elif "!move" in prompt_lower:
            logger.info("Command: Move initiated.")
            success = await asyncio.to_thread(mover.handle_move, messages)
            msg = "Files moved!" if "Moved" in success else "Files failed to move!"
            return _command_response(msg, is_streaming, is_native)
        elif "!build" in prompt_lower:
            logger.info("Command: Build pipeline triggered.")
            build_msg = await _trigger_build_pipeline_safe(messages)
            return _command_response(build_msg, is_streaming, is_native)
        elif prompt_lower.startswith("!clone"):
            logger.info("Command: Clone triggered.")
            clone_msg = await asyncio.to_thread(_handle_clone_command, messages)
            return _command_response(clone_msg, is_streaming, is_native)
        elif "!stop" in prompt_lower:
            logger.info("Command: Stop pipeline triggered.")
            stop_msg = await asyncio.to_thread(_stop_build_pipeline)
            return _command_response(stop_msg, is_streaming, is_native)
        elif "!status" in prompt_lower:
            logger.info("Command: Status check triggered.")
            status_msg = await asyncio.to_thread(_check_build_status)
            return _command_response(status_msg, is_streaming, is_native)
        elif "!logs" in prompt_lower:
            logger.info("Command: Logs check triggered.")
            logs_msg = await asyncio.to_thread(_check_build_logs)
            return _command_response(logs_msg, is_streaming, is_native)
        elif "!doctor" in prompt_lower:
            logger.info("Command: Doctor diagnostic check triggered.")
            doctor_msg = await _handle_doctor_command()
            return _command_response(doctor_msg, is_streaming, is_native)

    # 4. Request Orchestration
    try:
        # Increase timeout to 5 minutes to accommodate 35B model context processing
        await asyncio.wait_for(gpu_lock.acquire(), timeout=300.0)
    except TimeoutError:
        return JSONResponse(status_code=503, content={"error": "The orchestrator is busy."})

    lock_held = True
    try:
        current_time = time.time()
        is_expert_warm = current_time < expert_warm_until

        # Determine target model, config, and load strategy
        default_expert_cfg = _get_default_expert_config()
        default_expert_model = default_expert_cfg["model"]
        target_model = ROUTER_MODEL
        target_config: dict | None = None
        keep_alive = 0
        is_cold_expert = False

        # --- Router-Forwarded Request (from Raspberry Pi) ---
        # If the Pi router already triaged this request and decided it needs
        # the Expert, skip all local triage and go straight to the Expert model.
        is_router_forwarded = request.headers.get("X-Forwarded-By-Router", "").lower() == "true"

        if is_explicit_model and not is_background_task:
            # Explicit model picked from Open WebUI's dropdown: bypass Router triage
            target_config = await _resolve_dropdown_model(requested_model)
            target_model = target_config["model"]
            keep_alive = "10m" if not vram_locked else -1
            if not vram_locked:
                expert_warm_until = current_time + 600
            is_cold_expert = True
            logger.info(
                f"Dropdown selection '{requested_model}' -> {target_model} ({target_config.get('provider', 'ollama')})"
            )

        elif is_router_forwarded:
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not vram_locked else -1
            # Only treat as cold if the expert isn't already warm and running
            is_cold_expert = not is_expert_warm
            if not vram_locked:
                expert_warm_until = current_time + 600
            logger.info(f"Router-forwarded request: Skipping triage, routing directly to Expert model (cold={is_cold_expert}).")

        # --- Context-Aware Triage Override ---
        elif _get_bound_project_dir(messages) or "@" in prompt_lower:
            project_dir = _get_bound_project_dir(messages)
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not vram_locked else -1
            is_cold_expert = not is_expert_warm
            if not vram_locked:
                expert_warm_until = current_time + 600
            expert_mode = "coding"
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
            expert_warm_until = 0
            logger.info("Direct request for Router model.")
        elif any(kw in prompt_lower for kw in ["!expert", "hey expert", "!code", "!general"]):
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m"
            expert_warm_until = current_time + 600
            is_cold_expert = not is_expert_warm
            logger.info(f"Direct request for Expert model ({expert_mode}).")
        elif is_expert_warm or vram_locked:
            target_config = default_expert_cfg
            target_model = default_expert_model
            keep_alive = "10m" if not vram_locked else -1
            if not vram_locked:
                expert_warm_until = current_time + 600
        else:
            # Complexity Triage
            await sweep_vram_for_expert()
            analysis = await analyze_request(messages)
            await verified_unload(ROUTER_MODEL)

            if analysis.get("complexity", 1) > 6 or analysis.get("requires_tool", False):
                target_config = default_expert_cfg
                target_model = default_expert_model
                keep_alive = "3m" if analysis.get("followups") else 0
                if analysis.get("followups"):
                    expert_warm_until = current_time + 300
                is_cold_expert = True
                expert_mode = "coding" if analysis.get("is_coding") else "general"
                logger.info(f"Triage: Escalating to Expert ({target_model}).")
            else:
                target_config = ROUTER_CONFIG
                logger.info("Triage: Router model sufficient.")

        # --- Agent Detection ---
        # Detect if this is an automated agent (Cline or Distillation pass)
        is_agent_request = False
        for m in messages:
            if m.get("role") == "system":
                content = str(m.get("content", "")).lower()
                if "you are cline" in content or "distillation" in content or "architect" in content or "engineer" in content:
                    is_agent_request = True
                    break

        # --- Context Binding & Tool Injection ---
        project_dir = _get_bound_project_dir(messages)
        project_context = ""

        is_expert_target = target_model != ROUTER_MODEL

        # Only inject if it's a bound project AND it's a direct user interaction (not an agent)
        if project_dir and is_expert_target and not is_agent_request:
            logger.info(f"Injecting project context from {project_dir}")
            tree = _get_project_tree(project_dir)
            skeleton = _get_symbol_skeleton(project_dir)
            mentions = _parse_file_mentions(messages[-1].get("content", ""), project_dir)

            project_context = (
                f"\n\n<PROJECT_CONTEXT>\n"
                f"You are working on a bound project: `{os.path.basename(project_dir)}`\n"
                f"File Tree:\n{tree}\n"
                f"Symbol Skeleton:\n{skeleton}\n"
            )
            if mentions:
                project_context += mentions
            project_context += "\n</PROJECT_CONTEXT>\n"

            # Inject into the system message (or first available message)
            injected = False
            for m in messages:
                if m.get("role") == "system":
                    m["content"] = str(m.get("content", "")) + project_context
                    injected = True
                    break
            if not injected:
                messages.insert(0, {"role": "system", "content": f"Project Awareness Active.{project_context}"})

        # Define native tools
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
                        "required": ["path"]
                    }
                }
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
                        "required": ["path"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "orchestrator_build_logs",
                    "description": "Fetches the latest terminal logs from the active background build pipeline (cline-builder Docker container). Use this when the user asks for the build status, errors, or insights into the build process.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            }
        ] if project_dir and is_expert_target and not is_agent_request else None

        # --- Resolve Provider Config ---
        if target_config is None:
            target_config = _resolve_config(target_model)
        target_is_ollama = _is_ollama_provider(target_config)

        # Sweep any conflicting model out of VRAM before loading an Expert / dropdown model
        if is_expert_target:
            await sweep_vram_for_target(target_config)

        # Ensure non-Ollama providers (e.g. llama-server) are running before compaction/inference
        if not target_is_ollama:
            await _provider_load(target_config)

        # --- KV-Cache-Preserving Rolling Context Compaction ---
        active_ctx = 2048 if is_background_task else target_config.get("ctx_size", EXPERT_CTX)
        messages = await context_compactor.compact_messages(
            messages,
            ctx_size=active_ctx,
            target_config=target_config,
            http_client=http_client,
            use_llm_summary=not is_background_task,
            tools=tools or body.get("tools"),
        )
        body["messages"] = messages

        # --- Payload Config ---
        options = body.get("options", {})
        if is_background_task:
            options.update({"temperature": 0.0, "num_ctx": 2048})
            # If the expert is warm or a build is active, force the Router to unload immediately
            if expert_warm_until > time.time() or vram_locked:
                keep_alive = 0
                logger.info("Background task detected in build context: Forcing immediate Router unload.")
        elif is_expert_target:
            # Apply Thinking Mode parameters for Expert only if using the legacy Qwen 3.8 profile
            if target_model == DEFAULT_EXPERT_MODEL:
                params = PARAMS_CODING if expert_mode == "coding" else PARAMS_GENERAL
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

        # --- Compute Target URL ---
        if target_is_ollama:
            target_url = f"{_get_base_url(target_config)}{'/api/chat' if is_native else '/v1/chat/completions'}"
        else:
            target_url = f"{_get_base_url(target_config)}/v1/chat/completions"

        # --- Adapt body for provider ---
        dispatch_body = _adapt_body(body, target_config)

        if tools:
            # Shift to the Agentic Loop handler
            # This will release the lock internally when finished
            try:
                return await _handle_agentic_request(dispatch_body, project_dir, target_url, is_native, gpu_lock, target_is_ollama)
            finally:
                if lock_held:
                    gpu_lock.release()
                    lock_held = False

        if not is_streaming:
            try:
                resp = await http_client.post(target_url, json=dispatch_body, timeout=600.0)
                if resp.status_code != 200:
                    error_text = ""
                    try:
                        error_text = resp.text[:300]
                    except (httpx.HTTPError, UnicodeDecodeError):
                        pass
                    logger.error(f"Inference failed ({resp.status_code}): {error_text}")
                    return JSONResponse(status_code=resp.status_code, content={"error": f"Inference failed: {error_text or 'unknown error'}"})
                data = resp.json()

                # Translate response format if needed
                resp_model_name = requested_model if is_explicit_model else "Bob"
                if not target_is_ollama and is_native:
                    # OpenAI response → Ollama native format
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
                if lock_held:
                    gpu_lock.release()
                    lock_held = False

        lock_held = False
        resp_model_name = requested_model if is_explicit_model else "Bob"
        return StreamingResponse(
            stream_proxy(target_url, dispatch_body, gpu_lock,
                         is_native=is_native, backend_is_ollama=target_is_ollama,
                         request_headers=dict(request.headers),
                         response_model=resp_model_name,
                         enable_scrubber=is_agent_request),
            media_type="application/x-ndjson" if is_native else "text/event-stream"
        )
    except Exception as e:  # noqa: BLE001
        logger.error(f"Orchestration Error: {e}")
        return JSONResponse(status_code=500, content={"error": "Internal orchestration error."})
    finally:
        if lock_held:
            gpu_lock.release()


def _silent_response(is_native: bool, text: str = ""):
    """Returns an empty assistant response to silently terminate an interaction."""
    if is_native:
        return JSONResponse(content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True})
    return JSONResponse(content={
        "id": "chatcmpl-Bob", "object": "chat.completion", "created": int(time.time()), "model": "Bob",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]
    })


def _command_response(text: str, is_streaming: bool = False, is_native: bool = False):
    """Returns a JSON response (streaming or one-shot) for internal orchestrator commands."""
    if not is_streaming:
        if is_native:
            return JSONResponse(content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True})
        return JSONResponse(content={
            "id": "chatcmpl-Bob", "object": "chat.completion", "created": int(time.time()), "model": "Bob",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        })

    async def _generator():
        if is_native:
            yield f"{json.dumps({'model': 'Bob', 'message': {'role': 'assistant', 'content': text}, 'done': False})}\n".encode()
            yield f"{json.dumps({'model': 'Bob', 'done': True})}\n".encode()
        else:
            chunk = {
                "id": "chatcmpl-Bob", "object": "chat.completion.chunk", "created": int(time.time()), "model": "Bob",
                "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    return StreamingResponse(_generator(), media_type="application/x-ndjson" if is_native else "text/event-stream")


def _execute_tool(name: str, args: dict, project_dir: str) -> str:
    """Executes a native orchestrator tool."""
    if name == "orchestrator_build_logs":
        try:
            container_name = _latest_builder_container()
            if not container_name:
                return "Error: No build pipelines found."

            logs_cmd = ["docker", "logs", "--tail", "200", container_name]
            result = subprocess.run(logs_cmd, capture_output=True, text=True, check=False)
            logs_output = (result.stdout + "\n" + result.stderr).strip()

            if not logs_output:
                return f"Logs for {container_name} are currently empty."

            if len(logs_output) > 5000:
                logs_output = "... [Logs Truncated]\n" + logs_output[-5000:]
            return f"Logs for {container_name}:\n{logs_output}"
        except (subprocess.SubprocessError, OSError) as e:
            return f"Error fetching logs: {e}"

    path = args.get("path", "")
    if not path or not project_dir:
        return "Error: Missing path or project directory."

    # Sanitize and strictly confine path (including symlink resolution) inside project_dir
    safe_rel_path = mover.sanitize_path(path)
    abs_path = _resolve_confined_path(project_dir, safe_rel_path)
    if not abs_path:
        return f"Error: Path `{path}` escapes project directory."

    if name == "orchestrator_read_file":
        try:
            if not safe_rel_path or not os.path.isfile(abs_path):
                return f"Error: File `{safe_rel_path or path}` not found."
            with open(abs_path, encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            return f"Error reading file: {e}"

    elif name == "orchestrator_expand_dir":
        try:
            if not os.path.exists(abs_path) or not os.path.isdir(abs_path):
                return f"Error: Directory `{safe_rel_path}` not found."

            # List files and symbols for this dir
            skeleton = [f"[EXPANDED DIR: {safe_rel_path}]"]
            signature_re = re.compile(r"^\s*(?:class|def|function|interface|type|async\s+function)\s+([a-zA-Z0-9_]+)", re.MULTILINE)

            for item in os.listdir(abs_path):
                item_path = _resolve_confined_path(project_dir, os.path.join(safe_rel_path, item))
                if not item_path:
                    continue
                if os.path.isdir(item_path):
                    if item not in ["node_modules", ".git", "venv", ".venv", "__pycache__", "dist", "build"]:
                        skeleton.append(f"{item}/ (directory)")
                elif item.endswith((".py", ".ts", ".js", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cpp")):
                    try:
                        with open(item_path, encoding="utf-8") as f:
                            content = f.read()
                            matches = signature_re.findall(content)
                            skeleton.append(f"{item}")
                            for m in matches:
                                skeleton.append(f"  - {m}")
                    except (OSError, UnicodeDecodeError):
                        skeleton.append(f"{item}")
            return "\n".join(skeleton)
        except OSError as e:
            return f"Error expanding directory: {e}"

    return f"Error: Unknown tool `{name}`"


async def _handle_agentic_request(body: dict, project_dir: str, target_url: str,
                                  is_native: bool, lock: asyncio.Lock, backend_is_ollama: bool = True):
    """
    Handles a tool-enabled request by recursively executing tools and re-running the LLM.
    Returns the final response (one-shot or stream).
    """
    MAX_HOPS = 4
    current_hops = 0

    original_messages = body.get("messages", [])
    # For response parsing: native Ollama format only when backend is Ollama AND client is native
    response_is_native = backend_is_ollama and is_native

    while current_hops < MAX_HOPS:
        current_hops += 1
        logger.info(f"Agentic Loop: Hop {current_hops}/{MAX_HOPS}")

        # We always do a NON-STREAMING call for tools
        temp_body = body.copy()
        temp_body["stream"] = False

        try:
            resp = await http_client.post(target_url, json=temp_body, timeout=600.0)
            if resp.status_code != 200:
                return JSONResponse(status_code=resp.status_code, content={"error": "Agentic inference failed."})

            data = resp.json()
            message = data.get("message", {}) if response_is_native else data.get("choices", [{}])[0].get("message", {})

            tool_calls = message.get("tool_calls", [])
            if not tool_calls:
                # No more tools, this is the final answer
                if not backend_is_ollama and is_native:
                    # Translate OpenAI response to Ollama native
                    choice = data.get("choices", [{}])[0]
                    data = {
                        "model": "Bob",
                        "message": choice.get("message", {"role": "assistant", "content": ""}),
                        "done": True
                    }
                else:
                    data["model"] = "Bob"
                    if "id" in data:
                        data["id"] = "chatcmpl-Bob"
                return JSONResponse(content=data)

            # Execute tools and append results
            original_messages.append(message)

            for tc in tool_calls:
                func = tc.get("function", {})
                name = func.get("name")
                args = func.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (json.JSONDecodeError, TypeError):
                        args = {}

                logger.info(f"Executing Tool: {name}({args})")
                result = _execute_tool(name, args, project_dir)

                tool_msg = {
                    "role": "tool",
                    "name": name,
                    "content": result,
                    "tool_call_id": tc.get("id", f"call_{int(time.time())}")
                } if response_is_native else {
                    "role": "tool",
                    "content": result
                }
                original_messages.append(tool_msg)

            body["messages"] = original_messages

        except Exception as e:  # noqa: BLE001
            logger.error(f"Agentic Loop Error: {e}")
            break

    return JSONResponse(status_code=500, content={"error": "Agentic loop exceeded max hops or failed."})


# =============================================================================
# INTERNAL MANAGEMENT API (used by distill.py inside Docker containers)
# =============================================================================

@app.post("/internal/model/load")
async def internal_model_load(request: Request):
    """Load a model for a given provider config. Called by distill.py from inside Docker."""
    try:
        config = await request.json()
        # Translate Docker URLs to host URLs
        if "base_url" in config:
            config["base_url"] = _docker_to_host_url(config["base_url"])
        async with gpu_lock:
            await _provider_load(config)
        return JSONResponse(content={"status": "ok"})
    except Exception as e:  # noqa: BLE001
        logger.error(f"Internal model load failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/internal/model/unload")
async def internal_model_unload(request: Request):
    """Unload a model for a given provider config. Called by distill.py from inside Docker."""
    try:
        config = await request.json()
        if "base_url" in config:
            config["base_url"] = _docker_to_host_url(config["base_url"])
        model_name = config.get("model", "")
        provider = config.get("provider", "ollama")

        if provider == "ollama":
            base_url = config.get("base_url", "http://localhost:11434")
            try:
                await http_client.post(
                    f"{base_url}/api/generate",
                    json={"model": model_name, "keep_alive": 0},
                    timeout=5.0
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Internal Ollama unload failed: {e}")
        elif provider == "lmstudio":
            proc = await asyncio.create_subprocess_exec(
                "lms", "unload", model_name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            await proc.communicate()
        elif provider == "llamacpp":
            await _stop_llamacpp_server(config)

        return JSONResponse(content={"status": "ok"})
    except Exception as e:  # noqa: BLE001
        logger.error(f"Internal model unload failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


def _get_bound_project_dir(messages: list) -> str | None:
    """Finds the project directory bound to the current conversation ID."""
    conv_id = mover.get_conversation_id(messages)
    conv_dir = "conversations"
    if not os.path.exists(conv_dir):
        return None

    for item in os.listdir(conv_dir):
        if item.endswith(f"_{conv_id}"):
            return os.path.join(conv_dir, item)
    return None


def _get_project_tree(project_dir: str) -> str:
    """Generates a pruned directory tree for the project."""
    try:
        # Full tree but pruned of noise
        cmd = ["tree", project_dir, "-I", "node_modules|.git|venv|.venv|__pycache__|dist|build|public|.knowledge_base|.cline_context|.cline_logs"]
        output = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL)

        # Scale guard: truncate if too large
        if len(output) > 5000:
            # Fallback to depth 1 if still too large? Or just truncate.
            return output[:5000] + "\n... [Tree truncated for context safety]"
        return output
    except (subprocess.SubprocessError, OSError):
        return ""


def _get_symbol_skeleton(project_dir: str) -> str:
    """Matches class and function signatures to create a project skeleton."""
    skeleton = ["[PROJECT SYMBOL SKELETON]"]

    # Simple regex-based extraction for Python, JS/TS, etc.
    # class\s+(\w+)|function\s+(\w+)|(\w+)\s*=\s*(async\s*)?\([^)]*\)\s*=>|def\s+(\w+)
    signature_re = re.compile(r"^\s*(?:class|def|function|interface|type|async\s+function)\s+([a-zA-Z0-9_]+)", re.MULTILINE)

    total_chars = 0
    MAX_SKELETON_CHARS = 10000

    for root, dirs, files in os.walk(project_dir):
        # Prune dirs
        dirs[:] = [d for d in dirs if d not in ["node_modules", ".git", "venv", ".venv", "__pycache__", "dist", "build", "public", ".knowledge_base", ".cline_context", ".cline_logs"]]

        for file in files:
            if file.endswith((".py", ".ts", ".js", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cpp")):
                rel_path = os.path.relpath(os.path.join(root, file), project_dir)
                try:
                    with open(os.path.join(root, file), "r", encoding="utf-8") as f:
                        content = f.read()
                        matches = signature_re.findall(content)
                        if matches:
                            file_block = [f"\n{rel_path}"]
                            for m in matches:
                                file_block.append(f"  - {m}")

                            block_str = "\n".join(file_block)
                            if total_chars + len(block_str) > MAX_SKELETON_CHARS:
                                skeleton.append("\n... [Skeleton truncated: Use <expand_dir> or @filename for more detail]")
                                return "\n".join(skeleton)

                            skeleton.append(block_str)
                            total_chars += len(block_str)
                except (OSError, UnicodeDecodeError):
                    continue

    return "\n".join(skeleton)


def _parse_file_mentions(text: str, project_dir: str) -> str:
    """Detects @filename mentions and reads their content."""
    mentions = re.findall(r"@([a-zA-Z0-9_\-\./\\]+\.[a-zA-Z0-9]+)", text)
    if not mentions:
        return ""

    context_blocks = ["\n[REQUESTED FILE CONTENT]"]
    for filename in mentions:
        # Search for file in project_dir
        found_path = None
        for root, _, files in os.walk(project_dir):
            if filename in files:
                found_path = os.path.join(root, filename)
                break
            # Check for partial path matches (e.g. @src/main.py)
            normalized_target = filename.replace('\\', '/')
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), project_dir).replace('\\', '/')
                if rel == normalized_target or rel.endswith("/" + normalized_target):
                    found_path = os.path.join(root, f)
                    break
            if found_path:
                break

        if found_path:
            try:
                with open(found_path, "r", encoding="utf-8") as f:
                    content = f.read()
                    # No truncation for explicit @mentions as per plan
                    context_blocks.append(f'\n<file name="{os.path.relpath(found_path, project_dir)}">\n{content}\n</file>')
            except OSError as e:
                context_blocks.append(f"\n[Error reading {filename}: {e}]")

    return "\n".join(context_blocks) if len(context_blocks) > 1 else ""


def _is_valid_git_url(url: str) -> bool:
    """Reject option-like values and require a standard git URL format."""
    if not url or url.startswith("-"):
        return False
    return url.startswith(("https://", "http://", "ssh://", "git://", "git@"))


def _handle_clone_command(messages: list) -> str:
    """Handles !clone command by cloning the repo into the conversation project directory."""
    try:
        last_msg = _extract_message_text(messages[-1].get("content")).strip()
        parts = last_msg.split()
        repo_url = None
        kb_url = None

        for i, part in enumerate(parts):
            if part.startswith(("http", "git@", "ssh://", "git://")):
                if i > 0 and parts[i-1] == "--kb":
                    kb_url = part
                elif repo_url is None:
                    repo_url = part
            elif part == "--repo" and i + 1 < len(parts):
                repo_url = parts[i+1]

        if repo_url is not None and not _is_valid_git_url(repo_url):
            return "❌ **Clone Failed:** Invalid repository URL."
        if kb_url is not None and not _is_valid_git_url(kb_url):
            return "❌ **Clone Failed:** Invalid knowledge base URL."

        # Resolve target_dir
        repo_url_provided = repo_url is not None
        bound_dir = _get_bound_project_dir(messages)

        target_dir = None
        repo_name = "project"

        if repo_url_provided:
            raw_name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")
            repo_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw_name).strip("._") or "project"
            prefix = repo_name[:60]
            conv_id = mover.get_conversation_id(messages)
            target_dir = os.path.join("conversations", f"{prefix}_{conv_id}")
        elif bound_dir:
            target_dir = bound_dir
            repo_name = os.path.basename(bound_dir).split("_")[0]
        else:
            return "❌ **Clone Failed:** No repository URL provided and no existing project is bound."

        if os.path.exists(target_dir):
            if not kb_url:
                return f"✅ **Project Bound:** `{repo_name}` is already linked to this conversation."

            # If KB is provided, check if we need to clone it
            kb_dir = os.path.join(target_dir, ".knowledge_base")
            if os.path.exists(kb_dir):
                return f"✅ **Project & KB Bound:** `{repo_name}` is already linked with its knowledge base."

            logger.info(f"Existing project found, but KB is missing. Cloning KB from {kb_url}...")
            subprocess.run(["git", "clone", "--", kb_url, kb_dir], check=True, capture_output=True)
            return f"✅ **Linked Knowledge Base:** Added `.knowledge_base/` to existing project `{repo_name}`."

        subprocess.run(["git", "clone", "--", repo_url, target_dir], check=True, capture_output=True)

        msg = f"✅ **Cloned Repository:** `{repo_name}` into bound conversation folder.\n"

        if kb_url:
            kb_dir = os.path.join(target_dir, ".knowledge_base")
            subprocess.run(["git", "clone", "--", kb_url, kb_dir], check=True, capture_output=True)
            msg += "✅ **Linked Knowledge Base:** Cloned into `.knowledge_base/`.\n"

        # Get pruned directory tree
        tree_cmd = ["tree", target_dir, "-L", "3", "-I", "node_modules|.git|venv|.venv|__pycache__|dist|build|public|.knowledge_base"]
        try:
            tree_output = subprocess.check_output(tree_cmd, text=True, stderr=subprocess.DEVNULL)
            msg += f"\n**Directory Structure:**\n```\n{tree_output}\n```"
        except (subprocess.SubprocessError, OSError):
            pass

        return msg

    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to clone: {e.stderr.decode('utf-8', errors='ignore') if e.stderr else e}")
        return "❌ **Clone Failed:** Process error occurred."
    except Exception as e:  # noqa: BLE001
        return f"❌ **Error during clone:** {e}"


async def _trigger_build_pipeline(messages: list) -> str:
    """
    Orchestrates the build pipeline:
    1. Extracts conversation files to a unique project folder.
    2. Serializes the conversation for distillation.
    3. Launches the cline-builder Docker container.
    """
    try:
        # 1. Handle direct cloning if repo info is provided in the build command
        last_msg = _extract_message_text(messages[-1].get("content")).strip()
        if "--repo" in last_msg or "http" in last_msg or "git@" in last_msg:
            logger.info("Direct repo/kb info detected in !build command. Triggering clone sync...")
            clone_status = await asyncio.to_thread(_handle_clone_command, messages)
            if "❌" in clone_status:
                return clone_status

        # 2. Extract files via mover
        # This creates the project folder in ./conversations/
        status_msg = await asyncio.to_thread(mover.handle_move, messages)
        target_dir = None
        if "No code snippets" in status_msg:
            # Check if we already have a bound project
            bound_dir = _get_bound_project_dir(messages)
            if bound_dir:
                logger.info(f"No snippets found, but project is bound to {bound_dir}. Proceeding with build.")
                target_dir = bound_dir
            else:
                # No code snippets and no bound project — create a conversation-only folder
                # The user may be discussing requirements without code yet
                conv_id = mover.get_conversation_id(messages)
                target_dir = os.path.join("conversations", f"project_{conv_id}")
                os.makedirs(target_dir, exist_ok=True)
                logger.info(f"No snippets or bound project. Created conversation-only folder: {target_dir}")
        else:
            # Extract target_dir from the mover's response
            match = re.search(r"to `([^`]+)`", status_msg)
            if not match:
                # Check if mover returned an explicit error
                if "Error" in status_msg:
                    return f"❌ **Build Aborted.** {status_msg}"
                return f"❌ **Critical Error:** Failed to determine workspace path. {status_msg}"
            target_dir = match.group(1)

        # We already have target_dir from above
        abs_target_dir = os.path.abspath(target_dir)

        # Create context directory
        context_dir = os.path.join(abs_target_dir, ".cline_context")
        os.makedirs(context_dir, exist_ok=True)
        conv_file_path = os.path.join(context_dir, "conversation.json")

        # 2. Save conversation for the container
        with open(conv_file_path, "w", encoding="utf-8") as f:  # noqa: ASYNC230
            json.dump(messages, f, indent=2)

        # 3. Launch Docker Container (Non-blocking)
        # We mount the SPECIFIC conversation folder as /workspace
        container_name = f"cline-builder-{int(time.time())}"
        project_name = os.path.basename(abs_target_dir)
        host_uid = os.getuid() if hasattr(os, "getuid") else 1000
        host_gid = os.getgid() if hasattr(os, "getgid") else 1000

        cmd = [
            "docker", "compose", "--profile", "build", "run", "-d", "--rm",
            "--name", container_name,
            "-v", f"{abs_target_dir}:/workspace",
            "-e", "CONVERSATION_FILE=/workspace/.cline_context/conversation.json",
            "-e", f"PROJECT_NAME={project_name}",
            "-e", f"EXPERT_CTX={DISTILL_CTX}",
            "-e", f"CLINE_CTX={CLINE_CTX}",
            "-e", f"HOST_UID={host_uid}",
            "-e", f"HOST_GID={host_gid}",
            "-e", "ORCHESTRATOR_URL=http://host.docker.internal:8000",
            "cline-builder"
        ]

        logger.info(f"Launching pipeline command: {' '.join(cmd)}")
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: ASYNC220

        # Launch the Safety Monitor to ensure VRAM is released when container stops/deleted
        asyncio.create_task(_docker_safety_monitor(container_name))

        return (
            f"🔨 **Build pipeline triggered.**\n\n"
            f"- **Workspace:** `conversations/{os.path.basename(target_dir)}`\n"
            f"- **Container:** `{container_name}`\n"
            f"- **Mode:** `Autonomous`\n"
            f"- **Status:** *Distillation started... Cline will follow.*\n\n"
            f"Check logs with: `docker logs -f {container_name}`\n"
            f"Tip: You can also type `!logs` to view them in chat, or ask me for build insights!"
        )

    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to trigger build: {e}")
        return f"❌ **Build Trigger Failed:** {e}"


def _check_build_logs() -> str:
    """Fetches the latest logs from the active or most recent build pipeline."""
    try:
        container_name = _latest_builder_container()

        if not container_name:
            return "📭 **No build pipelines found.**"

        logs_cmd = ["docker", "logs", "--tail", "50", container_name]
        result = subprocess.run(logs_cmd, capture_output=True, text=True, check=False)

        logs_output = (result.stdout + "\n" + result.stderr).strip()

        if not logs_output:
            logs_output = "[No logs generated yet or container is empty]"

        # Strip ANSI escape sequences, color codes, and carriage returns
        logs_output = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]|\x1b\([A-Za-z0-9]|\x1b[=>]|\r", "", logs_output)

        if len(logs_output) > 3000:
            logs_output = "... [truncated]\n" + logs_output[-3000:]

        return f"📜 **Latest logs for `{container_name}`:**\n```text\n{logs_output}\n```"
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Failed to fetch logs:** {e}"


def _check_build_status() -> str:
    """Checks for active or recently completed cline-builder containers."""
    try:
        cmd = ["docker", "ps", "-a", "--filter", "name=cline-builder", "--format", "{{.Names}}\t{{.Status}}\t{{.RunningFor}}"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)

        if not result.stdout.strip():
            return "📭 **No active or recent build pipelines found.**"

        lines = result.stdout.strip().split("\n")
        report = ["🔍 **Build Pipeline Status:**", ""]
        for line in lines:
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            name, status, age = parts[0], parts[1], parts[2]
            icon = "🟢" if "Up" in status else "⚪"
            report.append(f"{icon} `{name}`: {status} (Started {age} ago)")

        return "\n".join(report)
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Status Check Failed:** {e}"


async def is_pipeline_active() -> bool:
    """Checks if any cline-builder container is currently running."""
    try:
        # Run docker ps to see if any containers with the name 'cline-builder' are running
        cmd = ["docker", "ps", "--filter", "name=cline-builder", "--filter", "status=running", "--format", "{{.ID}}"]
        # Use asyncio.create_subprocess_exec for non-blocking check
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        return bool(stdout.strip())
    except (asyncio.SubprocessError, OSError) as e:
        logger.warning(f"Failed to check pipeline activity: {e}")
        return False


async def _docker_safety_monitor(container_name: str):
    """
    Background task that monitors a specific Docker container.
    When the container stops, it automatically triggers a VRAM cleanup.
    """
    logger.info(f"[Safety Monitor] Starting monitor for {container_name}")
    try:
        # Initial wait to let it start
        await asyncio.sleep(10)

        while True:
            # Check container status
            proc = await asyncio.create_subprocess_exec(
                "docker", "inspect", "-f", "{{.State.Running}}", container_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _stderr = await proc.communicate()

            if proc.returncode != 0:
                # Container likely deleted or vanished
                logger.info(f"[Safety Monitor] Container {container_name} vanished. Releasing VRAM.")
                await shutdown_expert()
                break

            status = stdout.decode().strip().lower()
            if status == "false":
                logger.info(f"[Safety Monitor] Container {container_name} stopped. Releasing VRAM.")
                await shutdown_expert()
                break

            # Wait before next poll
            await asyncio.sleep(10)

    except asyncio.CancelledError:
        logger.info(f"[Watchdog] Monitor for {container_name} cancelled.")
    except Exception as e:  # noqa: BLE001
        logger.error(f"[Watchdog] Error monitoring {container_name}: {e}")


async def _trigger_build_pipeline_safe(messages: list) -> str:
    """
    Triggers the build pipeline while ensuring VRAM is cleared and
    waiting for any active LLM tasks to finish.
    Includes a cooldown to prevent duplicate triggers from client retries.
    """
    global _last_build_trigger_time, vram_locked
    current_time = time.time()
    if current_time - _last_build_trigger_time < 10:
        logger.warning("Duplicate build trigger ignored (cooldown).")
        return "⚠️ **Build already starting.** Please wait a few seconds for the status update."

    _last_build_trigger_time = current_time

    async with gpu_lock:
        logger.info("Acquired GPU lock for pipeline trigger. Clearing VRAM...")
        # Protect VRAM from periodic cleanup while build runs
        vram_locked = True

        # Don't kill the Expert if it is a managed llama.cpp process
        # This prevents the 'Network unreachable' error when the container starts
        expert_cfg = _resolve_config(EXPERT_MODEL)
        if expert_cfg.get("provider") != "llamacpp":
            await verified_unload(EXPERT_MODEL)

        # Router and ComfyUI should always be cleared as they are small/fast to reload
        await verified_unload(ROUTER_MODEL)
        await free_comfyui()

        # Now trigger the actual command
        return await _trigger_build_pipeline(messages)


def _stop_build_pipeline() -> str:
    """Stops and removes all cline-builder containers."""
    try:
        # Get list of containers
        list_cmd = ["docker", "ps", "-a", "--filter", "name=cline-builder", "--format", "{{.Names}}"]
        containers = subprocess.run(list_cmd, capture_output=True, text=True, check=False).stdout.strip().split("\n")

        if not containers or not containers[0]:
            return "📭 **No active build pipelines to stop.**"

        # Stop and remove them
        for name in containers:
            if name:
                logger.info(f"Stopping container: {name}")
                subprocess.run(["docker", "stop", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                subprocess.run(["docker", "rm", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

        return f"🛑 **Stopped and cleared {len(containers)} build pipeline(s).**"
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Stop Command Failed:** {e}"


async def _handle_doctor_command() -> str:
    """
    Performs a comprehensive diagnostic health check across the entire workspace:
    - GPU & VRAM Status (nvidia-smi)
    - GPU Mutex & Memory Locks
    - LLM Provider Services (Ollama, llama-server, LM Studio)
    - Image Generation (ComfyUI)
    - Search Engine (SearXNG)
    - Core Docker Containers
    """
    report = ["🩺 **Bob Workspace Doctor: System Diagnostics**\n"]

    # 1. GPU & Hardware Status
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free,temperature.gpu,utilization.gpu",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, _ = await proc.communicate()
        if proc.returncode == 0 and stdout.strip():
            gpu_name, total_mem, used_mem, free_mem, temp, util = [x.strip() for x in stdout.decode().split(",")]
            used_gb = float(used_mem) / 1024
            total_gb = float(total_mem) / 1024
            report.append(f"**GPU Hardware:** ✅ `{gpu_name}` ({temp}°C, {util}% Load)")
            report.append(f"- **VRAM Usage:** `{used_gb:.1f} GB` / `{total_gb:.1f} GB` ({free_mem} MB Free)")
        else:
            report.append("**GPU Hardware:** ⚠️ `nvidia-smi` returned non-zero or empty.")
    except Exception as e:  # noqa: BLE001
        report.append(f"**GPU Hardware:** ⚠️ Not detected or error: {e}")

    # Mutex & VRAM Locks
    lock_status = "🔒 Locked" if gpu_lock.locked() else "🔓 Available"
    pers_status = "🔒 Pinned (vram_locked=True)" if vram_locked else "⚡ Auto-managed (time-sliced)"
    warm_left = max(0, int(expert_warm_until - time.time()))
    report.append(f"- **GPU Mutex:** `{lock_status}` | **VRAM Strategy:** `{pers_status}` (Warm: {warm_left}s)")
    report.append("")

    # 2. LLM Engine Check (Ollama / Managed)
    report.append("**LLM Providers & Engines:**")
    ollama_url = _get_base_url(EXPERT_CONFIG if _is_ollama_provider(EXPERT_CONFIG) else ROUTER_CONFIG)
    try:
        resp = await http_client.get(f"{ollama_url}/api/tags", timeout=3.0)
        if resp.status_code == 200:
            models = [m.get("name") for m in resp.json().get("models", [])]
            ps_resp = await http_client.get(f"{ollama_url}/api/ps", timeout=2.0)
            loaded = [m.get("name") for m in ps_resp.json().get("models", [])] if ps_resp.status_code == 200 else []
            loaded_str = ", ".join(loaded) if loaded else "None (VRAM clear)"
            report.append(f"- **Ollama (`{ollama_url}`):** ✅ Online ({len(models)} models installed)")
            report.append(f"  - Active in VRAM: `{loaded_str}`")
        else:
            report.append(f"- **Ollama (`{ollama_url}`):** ⚠️ HTTP {resp.status_code}")
    except Exception as e:  # noqa: BLE001
        report.append(f"- **Ollama (`{ollama_url}`):** ❌ Unreachable ({e})")

    if _managed_processes:
        report.append("- **Managed llama-server:**")
        for m_name, proc in _managed_processes.items():
            alive = proc.poll() is None
            status_icon = "✅ Running" if alive else f"❌ Exited ({proc.returncode})"
            report.append(f"  - `{m_name}`: {status_icon}")

    report.append("")

    # 3. ComfyUI Check
    report.append("**Media & Search Services:**")
    try:
        resp = await http_client.get(f"{COMFYUI_URL}/queue", timeout=3.0)
        if resp.status_code == 200:
            queue_data = resp.json()
            running = len(queue_data.get("queue_running", []))
            pending = len(queue_data.get("queue_pending", []))
            report.append(f"- **ComfyUI (`{COMFYUI_URL}`):** ✅ Online (Queue: {running} running, {pending} pending)")
        else:
            report.append(f"- **ComfyUI (`{COMFYUI_URL}`):** ⚠️ HTTP {resp.status_code}")
    except Exception:  # noqa: BLE001
        report.append(f"- **ComfyUI (`{COMFYUI_URL}`):** ❌ Offline (Launch when needed for image generation)")

    # 4. SearXNG Check
    try:
        resp = await http_client.get("http://localhost:8080", timeout=3.0)
        if resp.status_code in [200, 302]:
            report.append("- **SearXNG (`http://localhost:8080`):** ✅ Online")
        else:
            report.append(f"- **SearXNG (`http://localhost:8080`):** ⚠️ HTTP {resp.status_code}")
    except Exception:  # noqa: BLE001
        report.append("- **SearXNG (`http://localhost:8080`):** ❌ Offline")

    report.append("")

    # 5. Docker Containers Status
    report.append("**Container Stack:**")
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, _ = await proc.communicate()
        if proc.returncode == 0 and stdout.strip():
            for line in stdout.decode().strip().split("\n"):
                if "\t" in line:
                    c_name, c_status = line.split("\t", 1)
                    c_icon = "🟢" if "Up" in c_status else "⚪"
                    report.append(f"- {c_icon} `{c_name}`: {c_status}")
        else:
            report.append("- ⚠️ No Docker containers found or Docker daemon unavailable.")
    except Exception as e:  # noqa: BLE001
        report.append(f"- ⚠️ Docker check failed: {e}")

    report.append("\n**Commands:** `!build` (start factory), `!status` (check pipeline), `!lock` / `!unlock` (VRAM retention).")
    return "\n".join(report)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False, log_level="warning")
