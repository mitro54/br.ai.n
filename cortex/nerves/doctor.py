"""Workspace Doctor (!doctor) diagnostic command."""

from __future__ import annotations

import asyncio
import time

from cortex.brainstem import vram
from cortex.prefrontal.state import state
from cortex.synapses.registry import (
    EXPERT_CONFIG,
    ROUTER_CONFIG,
    get_base_url,
    is_ollama_provider,
)


async def handle_doctor_command() -> str:
    """Perform a comprehensive diagnostic health check across the workspace."""
    report = ["🩺 **Bob Workspace Doctor: System Diagnostics**\n"]

    # 1. GPU & Hardware Status
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free,temperature.gpu,utilization.gpu",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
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

    lock_status = "🔒 Locked" if state.gpu_lock.locked() else "🔓 Available"
    pers_status = "🔒 Pinned (vram_locked=True)" if state.vram_locked else "⚡ Auto-managed (time-sliced)"
    warm_left = max(0, int(state.expert_warm_until - time.time()))
    report.append(f"- **GPU Mutex:** `{lock_status}` | **VRAM Strategy:** `{pers_status}` (Warm: {warm_left}s)")
    report.append("")

    # 2. LLM Engine Check
    report.append("**LLM Providers & Engines:**")
    ollama_url = get_base_url(EXPERT_CONFIG if is_ollama_provider(EXPERT_CONFIG) else ROUTER_CONFIG)
    try:
        resp = await state.http_client.get(f"{ollama_url}/api/tags", timeout=3.0)
        if resp.status_code == 200:
            models = [m.get("name") for m in resp.json().get("models", [])]
            ps_resp = await state.http_client.get(f"{ollama_url}/api/ps", timeout=2.0)
            loaded = [m.get("name") for m in ps_resp.json().get("models", [])] if ps_resp.status_code == 200 else []
            loaded_str = ", ".join(loaded) if loaded else "None (VRAM clear)"
            report.append(f"- **Ollama (`{ollama_url}`):** ✅ Online ({len(models)} models installed)")
            report.append(f"  - Active in VRAM: `{loaded_str}`")
        else:
            report.append(f"- **Ollama (`{ollama_url}`):** ⚠️ HTTP {resp.status_code}")
    except Exception as e:  # noqa: BLE001
        report.append(f"- **Ollama (`{ollama_url}`):** ❌ Unreachable ({e})")

    if state.managed_processes:
        report.append("- **Managed llama-server:**")
        for m_name, proc in state.managed_processes.items():
            alive = proc.poll() is None
            status_icon = "✅ Running" if alive else f"❌ Exited ({proc.returncode})"
            report.append(f"  - `{m_name}`: {status_icon}")

    report.append("")

    # 3. ComfyUI Check
    report.append("**Media & Search Services:**")
    try:
        resp = await state.http_client.get(f"{vram.COMFYUI_URL}/queue", timeout=3.0)
        if resp.status_code == 200:
            queue_data = resp.json()
            running = len(queue_data.get("queue_running", []))
            pending = len(queue_data.get("queue_pending", []))
            report.append(f"- **ComfyUI (`{vram.COMFYUI_URL}`):** ✅ Online (Queue: {running} running, {pending} pending)")
        else:
            report.append(f"- **ComfyUI (`{vram.COMFYUI_URL}`):** ⚠️ HTTP {resp.status_code}")
    except Exception:  # noqa: BLE001
        report.append(f"- **ComfyUI (`{vram.COMFYUI_URL}`):** ❌ Offline (Launch when needed for image generation)")

    # 4. SearXNG Check
    try:
        resp = await state.http_client.get("http://localhost:8080", timeout=3.0)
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
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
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
