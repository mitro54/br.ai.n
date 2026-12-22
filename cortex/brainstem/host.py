"""Host autonomic controls: display manager (gdm3) start/stop with session guard, and safe shutdown."""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import Any

from cortex.brainstem import vram
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-Brainstem")

DISPLAY_SERVICE = "gdm3"
SUDOERS_HINT = (
    "Ensure passwordless sudo is configured on the Desktop (via `sudo visudo -f /etc/sudoers.d/brain-host`):\n"
    "  <user> ALL=(ALL) NOPASSWD: /usr/bin/systemctl start gdm3, /usr/bin/systemctl stop gdm3, /usr/sbin/poweroff"
)


async def _run_cmd(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    """Run a subprocess without invoking a shell and return (returncode, stdout, stderr)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace").strip(),
            stderr.decode("utf-8", errors="replace").strip(),
        )
    except FileNotFoundError:
        return (127, "", f"Command not found: {args[0]}")
    except TimeoutError:
        return (124, "", f"Command timed out after {timeout}s: {' '.join(args)}")
    except OSError as e:
        return (1, "", str(e))


async def get_active_graphical_sessions() -> list[dict[str, str]]:
    """Return active logged-in graphical user sessions (excluding gdm-greeter login screens)."""
    if not shutil.which("loginctl"):
        return []

    rc, out, _ = await _run_cmd("loginctl", "list-sessions", "--no-legend")
    if rc != 0 or not out:
        return []

    user_sessions: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split()
        if not parts:
            continue
        session_id = parts[0]
        rc_s, info, _ = await _run_cmd(
            "loginctl", "show-session", session_id,
            "-p", "Name", "-p", "Type", "-p", "Class", "-p", "State", "-p", "Remote",
        )
        if rc_s != 0:
            continue
        props: dict[str, str] = {"session": session_id}
        for kv in info.splitlines():
            if "=" in kv:
                k, v = kv.split("=", 1)
                props[k.strip()] = v.strip()

        sess_type = props.get("Type", "").lower()
        sess_class = props.get("Class", "").lower()
        sess_state = props.get("State", "").lower()
        sess_user = props.get("Name", "")

        # Only real local graphical user sessions (not ssh/tty and not gdm-greeter)
        if (
            sess_type in ("wayland", "x11")
            and sess_class == "user"
            and sess_state in ("active", "online")
            and not sess_user.startswith("gdm")
        ):
            user_sessions.append(props)

    return user_sessions


async def get_gui_status() -> dict[str, Any]:
    """Inspect whether gdm3 is running and whether a human desktop session is logged in."""
    if not shutil.which("systemctl"):
        return {
            "service": DISPLAY_SERVICE,
            "gui_running": False,
            "mode": "unknown",
            "active_user_sessions": [],
        }

    rc, out, _ = await _run_cmd("systemctl", "is-active", DISPLAY_SERVICE)
    gui_running = rc == 0 and out.strip() == "active"
    user_sessions = await get_active_graphical_sessions() if gui_running else []

    if not gui_running:
        mode = "headless"
    elif user_sessions:
        mode = "desktop_session"
    else:
        mode = "greeter_only"

    return {
        "service": DISPLAY_SERVICE,
        "gui_running": gui_running,
        "mode": mode,
        "active_user_sessions": user_sessions,
    }


async def start_gui() -> dict[str, Any]:
    """Start the Ubuntu desktop display manager (gdm3) to turn the screen back on."""
    status = await get_gui_status()
    if status["gui_running"]:
        return {
            "ok": True,
            "already_running": True,
            "mode": status["mode"],
            "message": f"Desktop GUI (`{DISPLAY_SERVICE}`) is already running ({status['mode']}).",
        }

    rc, _out, err = await _run_cmd("sudo", "-n", "/usr/bin/systemctl", "start", DISPLAY_SERVICE, timeout=20.0)
    if rc == 0:
        logger.info("Host Control: Started %s (screen back on).", DISPLAY_SERVICE)
        return {
            "ok": True,
            "already_running": False,
            "mode": "greeter_only",
            "message": f"Desktop GUI (`{DISPLAY_SERVICE}`) started - screen is back on.",
        }

    logger.warning("Host Control: Failed to start %s (rc=%s): %s", DISPLAY_SERVICE, rc, err)
    return {
        "ok": False,
        "already_running": False,
        "mode": status["mode"],
        "error": err or f"systemctl start {DISPLAY_SERVICE} failed (code {rc})",
        "hint": SUDOERS_HINT,
        "message": f"Failed to start `{DISPLAY_SERVICE}`: {err or f'exit {rc}'}.\n\n{SUDOERS_HINT}",
    }


async def stop_gui(force: bool = False) -> dict[str, Any]:
    """Stop gdm3 to free ~1.5–2.5 GB VRAM, refusing to kill an active user session unless forced."""
    status = await get_gui_status()
    if not status["gui_running"]:
        return {
            "ok": True,
            "already_stopped": True,
            "mode": "headless",
            "message": f"Desktop GUI (`{DISPLAY_SERVICE}`) is already stopped (headless).",
        }

    sessions = status["active_user_sessions"]
    if sessions and not force:
        users = ", ".join(sorted({s.get("Name", "user") for s in sessions}))
        logger.warning("Host Control: Refused to stop %s - active user session(s): %s", DISPLAY_SERVICE, users)
        return {
            "ok": False,
            "blocked_by_user_session": True,
            "active_user_sessions": sessions,
            "mode": "desktop_session",
            "message": (
                f"Refused to stop `{DISPLAY_SERVICE}` because an active desktop session is open ({users}). "
                "Use `force=true` / `!screen off --force` to override."
            ),
        }

    rc, _out, err = await _run_cmd("sudo", "-n", "/usr/bin/systemctl", "stop", DISPLAY_SERVICE, timeout=20.0)
    if rc == 0:
        logger.info("Host Control: Stopped %s (headless mode enabled).", DISPLAY_SERVICE)
        return {
            "ok": True,
            "already_stopped": False,
            "mode": "headless",
            "message": f"Desktop GUI (`{DISPLAY_SERVICE}`) stopped - switched to headless mode to free VRAM.",
        }

    logger.warning("Host Control: Failed to stop %s (rc=%s): %s", DISPLAY_SERVICE, rc, err)
    return {
        "ok": False,
        "already_stopped": False,
        "mode": status["mode"],
        "error": err or f"systemctl stop {DISPLAY_SERVICE} failed (code {rc})",
        "hint": SUDOERS_HINT,
        "message": f"Failed to stop `{DISPLAY_SERVICE}`: {err or f'exit {rc}'}.\n\n{SUDOERS_HINT}",
    }


async def _delayed_poweroff(delay_seconds: float) -> None:
    """Wait briefly so the HTTP response flushes before invoking poweroff."""
    await asyncio.sleep(delay_seconds)
    rc, _out, err = await _run_cmd("sudo", "-n", "/usr/sbin/poweroff", timeout=10.0)
    if rc != 0:
        logger.error("Host Control: Delayed poweroff failed (rc=%s): %s", rc, err)


async def shutdown_host(
    force: bool = False,
    pipeline_active: bool = False,
    delay_seconds: float = 2.0,
) -> dict[str, Any]:
    """Safely unload models and power off the Desktop PC."""
    if not force:
        if pipeline_active:
            return {
                "ok": False,
                "blocked": True,
                "reason": "build_pipeline_active",
                "message": "Refused to shut down: a build pipeline is currently running. Pass `force=true` / `!shutdown --force` to override.",
            }
        if state.gpu_lock.locked():
            return {
                "ok": False,
                "blocked": True,
                "reason": "gpu_busy",
                "message": "Refused to shut down: GPU is currently busy. Pass `force=true` / `!shutdown --force` to override.",
            }

    # Verify passwordless sudo permission BEFORE scheduling shutdown so we can report errors cleanly
    rc_check, _out, err_check = await _run_cmd("sudo", "-n", "-l", "/usr/sbin/poweroff", timeout=5.0)
    if rc_check != 0:
        return {
            "ok": False,
            "error": err_check or "Passwordless sudo for /usr/sbin/poweroff is not configured.",
            "hint": SUDOERS_HINT,
            "message": f"Cannot shut down host: passwordless sudo for `/usr/sbin/poweroff` is not configured.\n\n{SUDOERS_HINT}",
        }

    # Cleanly stop managed LLM processes first
    await vram.shutdown_all_experts()

    logger.info("Host Control: Scheduling system poweroff in %.1fs...", delay_seconds)
    asyncio.create_task(_delayed_poweroff(delay_seconds))
    return {
        "ok": True,
        "scheduled": True,
        "delay_seconds": delay_seconds,
        "message": f"Desktop shutdown initiated (powering off in {delay_seconds:.0f}s).",
    }
