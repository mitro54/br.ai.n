"""Shared mutable runtime state for the Desktop orchestrator (`cortex`)."""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass, field

import httpx


@dataclass
class CortexState:
    """Centralized runtime state replacing scattered module globals."""

    http_client: httpx.AsyncClient | None = None
    gpu_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    vram_locked: bool = False
    expert_warm_until: float = 0.0
    expert_mode: str = "general"  # "general" | "coding"
    last_comfy_history_count: int = 0

    # Live activity tracking for Online / Busy / Offline status badge
    active_activity: str = "idle"  # idle | loading_model | generating | building | generating_image
    active_model: str | None = None

    # Managed llama-server subprocess tracking
    managed_processes: dict[str, subprocess.Popen] = field(default_factory=dict)
    managed_cmds: dict[str, list[str]] = field(default_factory=dict)
    llamacpp_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    llamacpp_ready_events: dict[str, asyncio.Event] = field(default_factory=dict)
    llamacpp_startup_errors: dict[str, str] = field(default_factory=dict)

    # Debounce timer for !build triggers
    last_build_trigger_time: float = 0.0


# Process-wide singleton instance
state = CortexState()
