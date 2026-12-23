"""FastAPI composition root for the Desktop Orchestrator (`cortex.app`)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from cortex.brainstem import vram
from cortex.nerves import chat, control, internal
from cortex.nerves.human_adapter import human_adapter
from cortex.prefrontal.config import REPO_ROOT, get_config
from cortex.prefrontal.http_guard import (
    LOCAL_LAN_CORS_ORIGIN_REGEX,
    install_http_security_guard,
)
from cortex.prefrontal.state import state
from cortex.synapses.catalog import refresh_all_provider_catalogs

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
for _noisy_logger in ("httpx", "httpx2", "httpcore", "httpcore2"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)
logger = logging.getLogger("Bob-Orchestrator")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle: HTTP client, config validation, and idle sweeps."""
    # Validate brain.toml + secret isolation on boot
    get_config()
    state.http_client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
    logger.info("HTTP client initialized.")

    state.last_comfy_history_count = await vram.get_comfy_history_count()
    cleanup_task = asyncio.create_task(vram.periodic_cleanup())
    catalog_task = asyncio.create_task(refresh_all_provider_catalogs(force=False))
    await human_adapter.start_background()

    yield

    await human_adapter.stop_background()
    cleanup_task.cancel()
    catalog_task.cancel()
    await state.http_client.aclose()
    logger.info("HTTP client closed.")


def create_app() -> FastAPI:
    """Create and configure the modular br.ai.n FastAPI application."""
    application = FastAPI(title="Bob: AI Workspace Orchestrator (br.ai.n / cortex)", lifespan=lifespan)
    install_http_security_guard(application)
    application.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_LAN_CORS_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Human-Bus-Token", "X-Auth-Token", "X-Forwarded-By-Router"],
    )
    application.include_router(chat.router)
    application.include_router(internal.router)
    application.include_router(control.router)

    dist_dir = Path(REPO_ROOT) / "dashboard" / "dist"
    if dist_dir.is_dir():
        application.mount("/dashboard", StaticFiles(directory=str(dist_dir), html=True), name="dashboard")

    return application


app = create_app()
