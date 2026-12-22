"""Desktop connectivity checks, Wake-on-LAN, SSH startup, and background cache sync."""

from __future__ import annotations

import asyncio
import os
import shlex
import time

import httpx

from cortex.edge import state as edge_state

logger = edge_state.logger


async def _refresh_desktop_models_cache() -> list[dict] | None:
    """Fetch /api/tags from the Desktop orchestrator and persist it locally."""
    if edge_state.http_client is None:
        return None
    try:
        resp = await edge_state.http_client.get(f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/tags", timeout=3.0)
        if resp.status_code == 200:
            models = resp.json().get("models", [])
            if isinstance(models, list) and models:
                edge_state._save_cached_models(models)
                return models
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return None


async def _refresh_desktop_sync_snapshot() -> dict | None:
    """Pull sanitized config/status snapshot from Desktop source of truth and cache it locally."""
    if edge_state.http_client is None:
        return None
    try:
        resp = await edge_state.http_client.get(
            f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/v1/control/sync-snapshot",
            timeout=3.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                edge_state._save_cached_sync_snapshot(data)
                return data
    except (httpx.HTTPError, OSError, ValueError):
        pass
    return None


async def _check_desktop_health() -> bool:
    """Quick health check against the desktop orchestrator's /health endpoint."""
    try:
        resp = await edge_state.http_client.get(f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/health", timeout=3.0)
        return resp.status_code == 200
    except (httpx.HTTPError, OSError, AttributeError):
        return False


async def is_desktop_online() -> bool:
    """Return cached desktop status, refreshing if stale."""
    if time.time() - edge_state._last_desktop_check > edge_state._desktop_check_interval:
        edge_state._desktop_online = await _check_desktop_health()
        edge_state._last_desktop_check = time.time()
    return edge_state._desktop_online


async def _desktop_health_monitor() -> None:
    """Background task that periodically checks if the desktop is reachable and refreshes caches."""
    while True:
        try:
            was_online = edge_state._desktop_online
            edge_state._desktop_online = await _check_desktop_health()
            edge_state._last_desktop_check = time.time()
            if edge_state._desktop_online and (not was_online or not os.path.isfile(edge_state.MODELS_CACHE_PATH)):
                await _refresh_desktop_models_cache()
            if edge_state._desktop_online:
                await _refresh_desktop_sync_snapshot()
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            logger.warning("Desktop health monitor error: %s", e)
            edge_state._desktop_online = False
        await asyncio.sleep(edge_state._desktop_check_interval)


async def _send_wol() -> bool:
    """Send Wake-on-LAN via the existing desktop-waker service on this Pi."""
    if not edge_state.WAKER_TOKEN:
        logger.error("WoL failed: WAKER_TOKEN not configured in .env")
        return False
    try:
        resp = await edge_state.http_client.get(
            f"{edge_state.WAKER_URL}/wake-desktop",
            headers={"x-auth-token": edge_state.WAKER_TOKEN},
            timeout=5.0,
        )
        if resp.status_code == 200:
            logger.info("WoL magic packet sent via desktop-waker service.")
            return True
        body = resp.text[:200] if hasattr(resp, "text") else str(resp.status_code)
        logger.error("Waker service returned %s: %s", resp.status_code, body)
        return False
    except httpx.ConnectError:
        logger.error("Waker service unreachable at %s. Is desktop-waker.service running?", edge_state.WAKER_URL)
        return False
    except Exception as e:  # noqa: BLE001
        logger.error("WoL request failed: %s", e)
        return False


async def _kill_desktop_gui() -> None:
    """Stop Desktop gdm3 on wake to free ~1.5-2.5GB VRAM, refusing if a real user session is active."""
    if not edge_state.KILL_GUI_ON_WAKE:
        return

    if edge_state.WAKER_TOKEN and edge_state.http_client is not None:
        try:
            resp = await edge_state.http_client.get(
                f"{edge_state.WAKER_URL}/kill-gui",
                headers={"x-auth-token": edge_state.WAKER_TOKEN},
                timeout=15.0,
            )
            if resp.status_code == 200:
                logger.info("Desktop GUI stopped via waker service to free VRAM.")
                return
            logger.warning("Waker /kill-gui returned %s; trying direct SSH fallback.", resp.status_code)
        except Exception as e:  # noqa: BLE001
            logger.warning("Waker /kill-gui failed (%s); trying direct SSH fallback.", e)

    if not edge_state.DESKTOP_SSH_USER or not edge_state.DESKTOP_SSH_HOST:
        logger.warning("Cannot stop Desktop GUI via SSH: DESKTOP_SSH_USER/HOST not configured.")
        return

    safe_stop_cmd = (
        "for s in $(loginctl list-sessions --no-legend 2>/dev/null | awk '{print $1}'); do "
        'info=$(loginctl show-session "$s" -p Type -p Class -p Name 2>/dev/null); '
        'if printf \'%s\\n\' "$info" | grep -Eq \'^Type=(wayland|x11)$\' '
        '&& printf \'%s\\n\' "$info" | grep -q \'^Class=user$\' '
        '&& ! printf \'%s\\n\' "$info" | grep -q \'^Name=gdm\'; then '
        "echo 'ACTIVE_USER_SESSION'; exit 0; fi; done; "
        "sudo -n /usr/bin/systemctl stop gdm3"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh",
            "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            f"{edge_state.DESKTOP_SSH_USER}@{edge_state.DESKTOP_SSH_HOST}",
            "--",
            safe_stop_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        out_str = stdout.decode().strip()
        if "ACTIVE_USER_SESSION" in out_str:
            logger.info("Skipped stopping Desktop GUI via SSH: active user session detected.")
        elif proc.returncode == 0:
            logger.info("Desktop GUI stopped via direct SSH fallback to free VRAM.")
        else:
            logger.warning("Direct SSH GUI stop returned code %s: %s", proc.returncode, stderr.decode().strip())
    except Exception as e:  # noqa: BLE001
        logger.warning("Direct SSH GUI stop failed (non-critical): %s", e)


async def _start_desktop_services() -> None:
    """SSH into the desktop and launch the orchestrator + ComfyUI via start_desktop.sh."""
    if not edge_state.DESKTOP_SSH_USER or not edge_state.DESKTOP_SSH_HOST:
        logger.warning("DESKTOP_SSH_USER or DESKTOP_SSH_HOST is not configured; skipping SSH startup.")
        return

    ws_dir = edge_state.DESKTOP_WORKSPACE_DIR
    if ws_dir.startswith("~/"):
        cd_target = f'"$HOME"/{shlex.quote(ws_dir[2:])}'
    elif ws_dir == "~":
        cd_target = '"$HOME"'
    else:
        cd_target = shlex.quote(ws_dir)
    remote_cmd = f"cd {cd_target} && bash start_desktop.sh"

    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh",
            "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            f"{edge_state.DESKTOP_SSH_USER}@{edge_state.DESKTOP_SSH_HOST}",
            "--",
            remote_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        if proc.returncode == 0:
            logger.info("Desktop services started via SSH.")
            if stdout:
                logger.info("SSH stdout: %s", stdout.decode().strip())
        else:
            logger.warning("SSH startup returned code %s: %s", proc.returncode, stderr.decode().strip())
    except TimeoutError:
        logger.warning("SSH startup timed out (services may still be starting).")
    except Exception as e:  # noqa: BLE001
        logger.error("SSH startup failed: %s", e)


async def ensure_desktop_ready() -> bool:
    """Full desktop wake + start sequence serialized via _wake_lock to prevent WoL/SSH storms."""
    if await _check_desktop_health():
        edge_state._desktop_online = True
        edge_state._last_desktop_check = time.time()
        return True

    async with edge_state._get_wake_lock():
        if await _check_desktop_health():
            edge_state._desktop_online = True
            edge_state._last_desktop_check = time.time()
            return True

        logger.info("Desktop is offline. Sending Wake-on-LAN...")
        if not await _send_wol():
            return False

        logger.info("Waiting %ss for desktop to boot...", edge_state.WOL_BOOT_WAIT)
        await asyncio.sleep(edge_state.WOL_BOOT_WAIT)

        await _kill_desktop_gui()

        logger.info("Starting desktop services via SSH...")
        await _start_desktop_services()

        logger.info("Polling desktop /health for up to %ss...", edge_state.WOL_HEALTH_TIMEOUT)
        deadline = time.time() + edge_state.WOL_HEALTH_TIMEOUT
        wol_resend_time = time.time()

        while time.time() < deadline:
            await asyncio.sleep(edge_state.WOL_POLL_INTERVAL)

            if await _check_desktop_health():
                logger.info("Desktop orchestrator is online and ready!")
                edge_state._desktop_online = True
                edge_state._last_desktop_check = time.time()
                return True

            if time.time() - wol_resend_time > 30:
                logger.info("Resending WoL packet (safety retry)...")
                await _send_wol()
                wol_resend_time = time.time()

        logger.error("Desktop orchestrator did not become ready within %ss.", edge_state.WOL_HEALTH_TIMEOUT)
        return False
