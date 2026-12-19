"""Build pipeline orchestration, Docker safety monitoring, and container inspection."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time

import mover
from cortex.brainstem import vram
from cortex.hippocampus.workspace import (
    extract_message_text,
    get_bound_project_dir,
    handle_clone_command,
)
from cortex.prefrontal.state import state
from cortex.synapses.registry import (
    CLINE_CTX,
    DISTILL_CTX,
    EXPERT_MODEL,
    ROUTER_MODEL,
    resolve_config,
)

logger = logging.getLogger("Bob-Orchestrator")


def latest_builder_container() -> str:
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


async def is_pipeline_active() -> bool:
    """Check if any cline-builder container is currently running."""
    try:
        cmd = ["docker", "ps", "--filter", "name=cline-builder", "--filter", "status=running", "--format", "{{.ID}}"]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        return bool(stdout.strip())
    except (asyncio.SubprocessError, OSError) as e:
        logger.warning(f"Failed to check pipeline activity: {e}")
        return False


async def docker_safety_monitor(container_name: str) -> None:
    """Monitor a Docker builder container and release VRAM when it stops."""
    logger.info(f"[Safety Monitor] Starting monitor for {container_name}")
    try:
        await asyncio.sleep(10)
        while True:
            proc = await asyncio.create_subprocess_exec(
                "docker", "inspect", "-f", "{{.State.Running}}", container_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await proc.communicate()

            if proc.returncode != 0:
                logger.info(f"[Safety Monitor] Container {container_name} vanished. Releasing VRAM.")
                await vram.shutdown_all_experts()
                break

            if stdout.decode().strip().lower() == "false":
                logger.info(f"[Safety Monitor] Container {container_name} stopped. Releasing VRAM.")
                await vram.shutdown_all_experts()
                break

            await asyncio.sleep(10)
    except asyncio.CancelledError:
        logger.info(f"[Watchdog] Monitor for {container_name} cancelled.")
    except Exception as e:  # noqa: BLE001
        logger.error(f"[Watchdog] Error monitoring {container_name}: {e}")


async def trigger_build_pipeline(messages: list) -> str:
    """Extract conversation workspace, serialize context, and launch cline-builder."""
    try:
        last_msg = extract_message_text(messages[-1].get("content")).strip()
        if "--repo" in last_msg or "http" in last_msg or "git@" in last_msg:
            logger.info("Direct repo/kb info detected in !build command. Triggering clone sync...")
            clone_status = await asyncio.to_thread(handle_clone_command, messages)
            if "❌" in clone_status:
                return clone_status

        status_msg = await asyncio.to_thread(mover.handle_move, messages)
        target_dir = None
        if "No code snippets" in status_msg:
            bound_dir = get_bound_project_dir(messages)
            if bound_dir:
                logger.info(f"No snippets found, but project is bound to {bound_dir}. Proceeding with build.")
                target_dir = bound_dir
            else:
                conv_id = mover.get_conversation_id(messages)
                target_dir = os.path.join("conversations", f"project_{conv_id}")
                os.makedirs(target_dir, exist_ok=True)
                logger.info(f"No snippets or bound project. Created conversation-only folder: {target_dir}")
        else:
            match = re.search(r"to `([^`]+)`", status_msg)
            if not match:
                if "Error" in status_msg:
                    return f"❌ **Build Aborted.** {status_msg}"
                return f"❌ **Critical Error:** Failed to determine workspace path. {status_msg}"
            target_dir = match.group(1)

        abs_target_dir = os.path.abspath(target_dir)
        context_dir = os.path.join(abs_target_dir, ".cline_context")
        os.makedirs(context_dir, exist_ok=True)
        conv_file_path = os.path.join(context_dir, "conversation.json")

        with open(conv_file_path, "w", encoding="utf-8") as f:  # noqa: ASYNC230
            json.dump(messages, f, indent=2)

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
            "cline-builder",
        ]

        logger.info(f"Launching pipeline command: {' '.join(cmd)}")
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: ASYNC220

        asyncio.create_task(docker_safety_monitor(container_name))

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


async def trigger_build_pipeline_safe(messages: list) -> str:
    """Trigger the build pipeline under gpu_lock with cooldown and VRAM sweep."""
    current_time = time.time()
    if current_time - state.last_build_trigger_time < 10:
        logger.warning("Duplicate build trigger ignored (cooldown).")
        return "⚠️ **Build already starting.** Please wait a few seconds for the status update."

    state.last_build_trigger_time = current_time

    async with state.gpu_lock:
        logger.info("Acquired GPU lock for pipeline trigger. Clearing VRAM...")
        state.vram_locked = True

        expert_cfg = resolve_config(EXPERT_MODEL)
        if expert_cfg.get("provider") != "llamacpp":
            await vram.verified_unload(EXPERT_MODEL)

        await vram.verified_unload(ROUTER_MODEL)
        await vram.free_comfyui()

        return await trigger_build_pipeline(messages)


def check_build_logs() -> str:
    """Fetch latest logs from the active or most recent build pipeline."""
    try:
        container_name = latest_builder_container()
        if not container_name:
            return "📭 **No build pipelines found.**"

        result = subprocess.run(["docker", "logs", "--tail", "50", container_name], capture_output=True, text=True, check=False)
        logs_output = (result.stdout + "\n" + result.stderr).strip() or "[No logs generated yet or container is empty]"
        logs_output = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]|\x1b\([A-Za-z0-9]|\x1b[=>]|\r", "", logs_output)

        if len(logs_output) > 3000:
            logs_output = "... [truncated]\n" + logs_output[-3000:]

        return f"📜 **Latest logs for `{container_name}`:**\n```text\n{logs_output}\n```"
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Failed to fetch logs:** {e}"


def check_build_status() -> str:
    """Check active or recently completed cline-builder containers."""
    try:
        cmd = ["docker", "ps", "-a", "--filter", "name=cline-builder", "--format", "{{.Names}}\t{{.Status}}\t{{.RunningFor}}"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if not result.stdout.strip():
            return "📭 **No active or recent build pipelines found.**"

        report = ["🔍 **Build Pipeline Status:**", ""]
        for line in result.stdout.strip().split("\n"):
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            name, status_txt, age = parts[0], parts[1], parts[2]
            icon = "🟢" if "Up" in status_txt else "⚪"
            report.append(f"{icon} `{name}`: {status_txt} (Started {age} ago)")

        return "\n".join(report)
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Status Check Failed:** {e}"


def stop_build_pipeline() -> str:
    """Stop and remove all cline-builder containers."""
    try:
        list_cmd = ["docker", "ps", "-a", "--filter", "name=cline-builder", "--format", "{{.Names}}"]
        containers = subprocess.run(list_cmd, capture_output=True, text=True, check=False).stdout.strip().split("\n")
        if not containers or not containers[0]:
            return "📭 **No active build pipelines to stop.**"

        for name in containers:
            if name:
                logger.info(f"Stopping container: {name}")
                subprocess.run(["docker", "stop", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                subprocess.run(["docker", "rm", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

        return f"🛑 **Stopped and cleared {len(containers)} build pipeline(s).**"
    except (subprocess.SubprocessError, OSError) as e:
        return f"❌ **Stop Command Failed:** {e}"
