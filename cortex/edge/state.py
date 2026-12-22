"""Shared configuration, runtime state, and disk caches for the Pi Edge Router."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import httpx

# Load environment from .env file if python-dotenv is available
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("Bob-Router")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# =============================================================================
# CONFIGURATION
# =============================================================================

ROUTER_PORT = int(os.getenv("ROUTER_PORT", "8001"))
ROUTER_MODEL = os.getenv("ROUTER_MODEL", "qwen2.5:1.5b")
ROUTER_OLLAMA_URL = os.getenv("ROUTER_OLLAMA_URL", "http://localhost:11434")
ROUTER_CTX = int(os.getenv("ROUTER_CTX", "4096"))

# Desktop (Expert Node)
DESKTOP_IP = os.getenv("DESKTOP_IP", "127.0.0.1")
DESKTOP_PORT = int(os.getenv("DESKTOP_PORT", "8000"))
DESKTOP_ORCHESTRATOR_URL = f"http://{DESKTOP_IP}:{DESKTOP_PORT}"

# Desktop Waker Service (already running on this Pi at port 8000)
WAKER_URL = os.getenv("WAKER_URL", "http://localhost:8000")
WAKER_TOKEN = os.getenv("WAKER_TOKEN", "")

# Always-On hu.ma.n Hub Body (optional; runs locally on Pi in Hub role)
HUMAN_BODY_URL = os.getenv("HUMAN_BODY_URL", "http://127.0.0.1:7700").rstrip("/")
HUMAN_BUS_TOKEN = os.getenv("HUMAN_BUS_TOKEN", "").strip()
# Allow Pi to answer with configured paid cloud APIs when Desktop is offline (zero GPU required)
PI_PAID_OFFLINE_FALLBACK = os.getenv("PI_PAID_OFFLINE_FALLBACK", "true").lower() == "true"

# Desktop remote startup (SSH into desktop to launch orchestrator on demand)
DESKTOP_SSH_USER = os.getenv("DESKTOP_SSH_USER", "")
DESKTOP_SSH_HOST = os.getenv("DESKTOP_SSH_HOST", DESKTOP_IP)
DESKTOP_WORKSPACE_DIR = os.getenv("DESKTOP_WORKSPACE_DIR", "~/br.ai.n")

# WoL Timing
WOL_BOOT_WAIT = int(os.getenv("WOL_BOOT_WAIT", "35"))
WOL_HEALTH_TIMEOUT = int(os.getenv("WOL_HEALTH_TIMEOUT", "90"))
WOL_POLL_INTERVAL = int(os.getenv("WOL_POLL_INTERVAL", "5"))

# Optional: Kill GUI on desktop to free ~2.5GB VRAM for AI workloads
KILL_GUI_ON_WAKE = os.getenv("KILL_GUI_ON_WAKE", "false").lower() == "true"

# Complexity threshold: queries above this score get forwarded to the desktop expert
COMPLEXITY_THRESHOLD = int(os.getenv("COMPLEXITY_THRESHOLD", "6"))

# Persistent cache of the desktop's model dropdown list (used when desktop is asleep)
MODELS_CACHE_PATH = os.getenv(
    "MODELS_CACHE_PATH",
    os.path.join(REPO_ROOT, ".desktop_models_cache.json"),
)
# Read-only synced snapshot from the Desktop source of truth (zero secrets)
SYNC_SNAPSHOT_PATH = os.getenv(
    "SYNC_SNAPSHOT_PATH",
    os.path.join(REPO_ROOT, ".desktop_sync_snapshot.json"),
)

# =============================================================================
# RUNTIME STATE
# =============================================================================

http_client: httpx.AsyncClient | None = None
_desktop_online: bool = False
_last_desktop_check: float = 0.0
_desktop_check_interval = 30  # Cache desktop status for 30s
_expert_warm_until: float = 0.0  # Mirrors desktop's expert_warm_until - skips triage while warm
_wake_lock: asyncio.Lock | None = None


def _get_wake_lock() -> asyncio.Lock:
    """Lazily initialize the WoL lock on the active event loop."""
    global _wake_lock
    if _wake_lock is None:
        _wake_lock = asyncio.Lock()
    return _wake_lock


def _is_expert_warm() -> bool:
    """Check if the desktop expert is still within its warm window."""
    return time.time() < _expert_warm_until


def _set_expert_warm(duration: int = 600) -> None:
    """Set the expert warm timer (default 10 minutes)."""
    global _expert_warm_until
    _expert_warm_until = time.time() + duration
    logger.info("Expert warm timer set for %ss.", duration)


def _human_headers() -> dict[str, str]:
    tok = os.getenv("HUMAN_BUS_TOKEN", "").strip() or HUMAN_BUS_TOKEN
    return {"X-Human-Bus-Token": tok} if tok else {}


def _load_cached_models() -> list[dict]:
    """Load last known Desktop /api/tags model list from disk."""
    if not os.path.isfile(MODELS_CACHE_PATH):
        return []
    try:
        with open(MODELS_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
    except (OSError, ValueError):
        pass
    return []


def _save_cached_models(models: list[dict]) -> None:
    """Persist Desktop model list so Open WebUI's dropdown works while the Desktop is asleep."""
    try:
        with open(MODELS_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(models, f)
    except OSError as e:
        logger.debug("Could not save desktop models cache: %s", e)


def _load_cached_sync_snapshot() -> dict:
    """Load the last read-only Desktop sync snapshot from disk."""
    if not os.path.isfile(SYNC_SNAPSHOT_PATH):
        return {}
    try:
        with open(SYNC_SNAPSHOT_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_cached_sync_snapshot(data: dict) -> None:
    """Persist read-only Desktop sync snapshot locally."""
    try:
        with open(SYNC_SNAPSHOT_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError as e:
        logger.debug("Could not save desktop sync snapshot: %s", e)
