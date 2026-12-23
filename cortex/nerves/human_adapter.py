"""Zero-config `hu.ma.n` Organ Protocol adapter for `br.ai.n` (`cortex/nerves/human_adapter.py`).

Design guarantees:
- Zero hard dependency on `hu.ma.n`: `br.ai.n` runs completely standalone when no
  `hu.ma.n` Body is active (silent `standalone` mode, zero log spam, zero config).
- Zero-config auto-attach: watches `$XDG_RUNTIME_DIR/human/body.sock` (Linux/WSL2)
  or loopback `http://127.0.0.1:7700` (+ local key / `HUMAN_BUS_TOKEN` / `HUMAN_BODY_URL`),
  attaches live the instant `hu.ma.n` starts, streams heartbeats, caches Live
  Proprioception & Resource Profile (`dedicated` / `shared_work` / `cloud_only`),
  and falls back smoothly to `standalone` if `hu.ma.n` stops.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import re
import time
from pathlib import Path
from typing import Any

import httpx

from cortex import __version__
from cortex.prefrontal.config import get_config
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-HumanAdapter")

_SELF_STATE_MARKER = "[hu.ma.n SELF-STATE]"
_APPROVAL_ID_EXTRACT_RE = re.compile(r"\[approval_id=(apr-[a-f0-9]{6,24})\]")


def _default_socket_path() -> Path:
    override = os.environ.get("HUMAN_BODY_SOCKET", "").strip()
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "human" / "body.sock"
    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(local_app) / "human" / "run" / "body.sock"
    return Path(f"/tmp/human-{os.getuid()}/body.sock")


def _read_local_bus_token() -> str:
    env_tok = os.environ.get("HUMAN_BUS_TOKEN", "").strip()
    if env_tok:
        return env_tok
    override = os.environ.get("HUMAN_LOCAL_KEY_PATH", "").strip()
    if override:
        key_path = Path(override)
    elif platform.system() == "Windows":
        app_data = os.environ.get("APPDATA") or str(Path.home())
        key_path = Path(app_data) / "human" / "local.key"
    else:
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg_cfg) if xdg_cfg else Path.home() / ".config"
        key_path = base / "human" / "local.key"
    if key_path.is_file():
        return key_path.read_text(encoding="utf-8").strip()
    return ""


def _detect_display_mode() -> str:
    if platform.system().lower() == "windows":
        return "windows"
    if os.environ.get("WAYLAND_DISPLAY", "").strip():
        return "wayland"
    if os.environ.get("DISPLAY", "").strip():
        return "x11"
    return "headless"


class HumanOrganAdapter:
    """Zero-config lifecycle adapter connecting `br.ai.n` to an active `hu.ma.n` Body."""

    def __init__(
        self,
        *,
        socket_path: Path | None = None,
        http_url: str | None = None,
        bus_token: str | None = None,
        probe_interval_s: float = 5.0,
        heartbeat_interval_s: float = 5.0,
        asgi_app: Any | None = None,
    ) -> None:
        self._socket_path = socket_path
        self._http_url = http_url
        self._bus_token = bus_token
        self._probe_interval_s = probe_interval_s
        self._heartbeat_interval_s = heartbeat_interval_s
        self._asgi_app = asgi_app

        self.mode: str = "standalone"  # "standalone" | "attached"
        self.last_proprioception: dict[str, Any] | None = None
        self.last_proprioception_prompt: str = ""
        self.last_sync_ts: float = 0.0
        self._loop_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def _organ_id(self) -> str:
        cfg = get_config()
        return f"brain-{cfg.node.role}"

    def build_manifest(self) -> dict[str, Any]:
        """Build the `human-protocol` OrganManifest describing `br.ai.n`."""
        cfg = get_config()
        organ_id = self._organ_id()
        return {
            "organ_id": organ_id,
            "organ_type": "brain",
            "version": __version__,
            "protocol_version": "1.0",
            "host": cfg.node.role,
            "endpoint_url": f"http://127.0.0.1:{cfg.node.port}",
            "scaling": "singleton",
            "footprint": {
                "ram_mb": 2048,
                "vram_mb": 16384,
                "cpu_weight": 1.0,
                "needs_gui": False,
            },
            "display_mode": _detect_display_mode(),
            "capabilities": [
                {
                    "name": "cognition.chat",
                    "description": "Local & paid LLM chat orchestration, triage, and tool calling",
                    "risk": "low_impact",
                },
                {
                    "name": "cognition.plan",
                    "description": "Editable Action Plan & architecture design",
                    "risk": "read_only",
                },
                {
                    "name": "cognition.build",
                    "description": "Checkpointed, pauseable build runner & multi-agent swarms",
                    "risk": "sandbox",
                },
                {
                    "name": "memory.kb",
                    "description": "Unified FTS5 Knowledge Base (skills, tools, subagents, docs)",
                    "risk": "low_impact",
                },
                {
                    "name": "comms.notify_owner",
                    "description": "Send proactive Telegram text or voice note updates to authorized owner chats",
                    "risk": "low_impact",
                },
            ],
            "metadata": {
                "source_of_truth": cfg.node.source_of_truth,
                "default_expert": cfg.models.default_expert,
                "router_model": cfg.models.router_model,
            },
        }

    def _build_client(self) -> httpx.AsyncClient | None:
        token = self._bus_token if self._bus_token is not None else _read_local_bus_token()
        headers: dict[str, str] = {"X-Human-Organ-Id": self._organ_id()}
        if token:
            headers["X-Human-Bus-Token"] = token

        if self._asgi_app is not None:
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self._asgi_app),
                base_url="http://human.test",
                headers=headers,
                timeout=5.0,
            )

        explicit_url = (self._http_url or os.environ.get("HUMAN_BODY_URL", "")).strip()
        if explicit_url:
            return httpx.AsyncClient(base_url=explicit_url.rstrip("/"), headers=headers, timeout=5.0)

        if platform.system() != "Windows":
            sock = self._socket_path or _default_socket_path()
            if sock.exists():
                return httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=str(sock)),
                    base_url="http://human.local",
                    headers=headers,
                    timeout=5.0,
                )

        # Avoid noisy loopback probes unless a local key/token is present
        if not token:
            return None
        body_port = os.environ.get("HUMAN_BODY_PORT", "7700").strip() or "7700"
        return httpx.AsyncClient(base_url=f"http://127.0.0.1:{body_port}", headers=headers, timeout=3.0)

    def _reset_to_standalone(self) -> None:
        if self.mode != "standalone":
            logger.info("hu.ma.n Body unavailable - br.ai.n running in standalone mode.")
        self.mode = "standalone"
        self.last_proprioception = None
        self.last_proprioception_prompt = ""

    async def try_attach(self) -> bool:
        """Attempt one zero-config attachment handshake; stays quietly standalone if absent."""
        client = self._build_client()
        if client is None:
            self._reset_to_standalone()
            return False
        manifest = self.build_manifest()
        try:
            async with client:
                resp = await client.post("/v1/organs/attach", json=manifest)
                if resp.status_code == 200:
                    if self.mode != "attached":
                        logger.info("Attached br.ai.n (%s) to active hu.ma.n Body.", manifest["organ_id"])
                    self.mode = "attached"
                    await self._refresh_proprioception_with_client(client)
                    return True
        except (httpx.HTTPError, OSError):
            pass
        self._reset_to_standalone()
        return False

    async def _refresh_proprioception_with_client(self, client: httpx.AsyncClient) -> None:
        try:
            r_json = await client.get("/v1/proprioception")
            if r_json.status_code == 200:
                self.last_proprioception = r_json.json()
                self.last_sync_ts = time.time()
            r_prompt = await client.get("/v1/proprioception?format=prompt")
            if r_prompt.status_code == 200:
                self.last_proprioception_prompt = r_prompt.text.strip()
        except (httpx.HTTPError, OSError, ValueError):
            pass

    def _compute_budget_status(self) -> dict[str, Any]:
        """Compile sanitized daily paid-API budget totals (zero secrets) for `hu.ma.n` Homeostasis."""
        cfg = get_config()
        try:
            from cortex.prefrontal.secrets import is_secret_configured
            from cortex.synapses.paid import spend_tracker
        except ImportError:
            return {
                "paid_enabled": False,
                "daily_budget_usd": 0.0,
                "spent_today_usd": 0.0,
                "remaining_usd": 0.0,
                "exhausted": False,
                "providers_available": [],
            }

        total_cap = 0.0
        total_spent = 0.0
        available: list[str] = []
        any_enabled = False
        for name, pcfg in (cfg.paid_providers or {}).items():
            if not pcfg.enabled:
                continue
            if not is_secret_configured(pcfg.api_key_env):
                continue
            any_enabled = True
            spent = spend_tracker.get_today_spend_usd(name)
            cap = float(pcfg.daily_budget_usd or 0.0)
            total_spent += spent
            if cap > 0.0:
                total_cap += cap
                if spent < cap:
                    available.append(name)
            else:
                available.append(name)

        remaining = max(0.0, round(total_cap - total_spent, 4)) if total_cap > 0.0 else 0.0
        exhausted = any_enabled and total_cap > 0.0 and remaining <= 0.0
        return {
            "paid_enabled": any_enabled,
            "daily_budget_usd": round(total_cap, 4),
            "spent_today_usd": round(total_spent, 4),
            "remaining_usd": remaining,
            "exhausted": exhausted,
            "providers_available": sorted(available),
        }

    async def _collect_host_telemetry(self) -> dict[str, Any]:
        """Collect sanitized local CPU/RAM/VRAM telemetry so a remote Hub knows this node's live capacity."""
        ram_total_mb = 0
        ram_avail_mb = 0
        try:
            meminfo = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    ram_total_mb = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    ram_avail_mb = int(line.split()[1]) // 1024
        except OSError:
            pass

        cpu_cores = os.cpu_count() or 1
        cpu_pct = 0.0
        try:
            load1, _, _ = os.getloadavg()
            cpu_pct = round(min(100.0, (load1 / max(1, cpu_cores)) * 100.0), 1)
        except OSError:
            pass

        gpu_present = False
        gpu_name = ""
        gpu_util_pct = 0.0
        vram_total_mb = 0
        vram_used_mb = 0
        vram_free_mb = 0
        gpu_temp_c = 0
        try:
            from cortex.brainstem.status import query_gpu_metrics

            gpu = await query_gpu_metrics()
            if isinstance(gpu, dict):
                gpu_present = True
                gpu_name = str(gpu.get("name", ""))
                gpu_util_pct = float(gpu.get("utilization_pct", 0.0) or 0.0)
                vram_total_mb = int(gpu.get("vram_total_mb", 0) or 0)
                vram_used_mb = int(gpu.get("vram_used_mb", 0) or 0)
                vram_free_mb = int(gpu.get("vram_free_mb", 0) or 0)
                gpu_temp_c = int(gpu.get("temperature_c", 0) or 0)
        except (OSError, ValueError, RuntimeError, ImportError):
            logger.debug("GPU metrics probe unavailable during heartbeat telemetry", exc_info=True)

        return {
            "os_name": platform.system().lower(),
            "is_wsl2": False,
            "display_mode": _detect_display_mode(),
            "cpu_percent": cpu_pct,
            "cpu_cores": cpu_cores,
            "ram_total_mb": ram_total_mb,
            "ram_available_mb": ram_avail_mb,
            "gpu_present": gpu_present,
            "gpu_name": gpu_name,
            "gpu_util_pct": gpu_util_pct,
            "vram_total_mb": vram_total_mb,
            "vram_used_mb": vram_used_mb,
            "vram_free_mb": vram_free_mb,
            "gpu_temp_c": gpu_temp_c,
            "captured_at": time.time(),
        }

    async def send_heartbeat(self) -> bool:
        """Send liveness/busy telemetry + host CPU/RAM/VRAM + paid budget status and refresh Live Proprioception."""
        client = self._build_client()
        if client is None:
            self._reset_to_standalone()
            return False
        payload = {
            "organ_id": self._organ_id(),
            "ts": time.time(),
            "healthy": True,
            "busy": state.gpu_lock.locked(),
            "active_tasks": 1 if state.gpu_lock.locked() else 0,
            "display_mode": _detect_display_mode(),
            "budget": self._compute_budget_status(),
            "host_telemetry": await self._collect_host_telemetry(),
        }
        try:
            async with client:
                resp = await client.post("/v1/organs/heartbeat", json=payload)
                if resp.status_code == 200:
                    await self._refresh_proprioception_with_client(client)
                    return True
                if resp.status_code == 404:
                    # Body restarted - re-attach transparently
                    return await self.try_attach()
        except (httpx.HTTPError, OSError):
            pass
        self._reset_to_standalone()
        return False

    async def detach(self, reason: str = "shutdown") -> None:
        """Cleanly detach from the Body on shutdown (safe no-op when standalone)."""
        if self.mode != "attached":
            return
        client = self._build_client()
        if client is not None:
            with contextlib.suppress(httpx.HTTPError, OSError):
                async with client:
                    await client.post(
                        f"/v1/organs/{self._organ_id()}/detach",
                        json={"reason": reason},
                    )
        self._reset_to_standalone()

    def current_resource_profile(self) -> str | None:
        """Return active `hu.ma.n` ResourceProfile (`dedicated` | `shared_work` | `cloud_only`), or None standalone."""
        if self.mode != "attached" or not isinstance(self.last_proprioception, dict):
            return None
        profile = self.last_proprioception.get("resource_profile")
        return str(profile) if profile else None

    def get_proprioception_prompt(self) -> str:
        """Return compact `[hu.ma.n SELF-STATE]` block when attached, or empty string when standalone."""
        if self.mode != "attached":
            return ""
        return self.last_proprioception_prompt

    def inject_proprioception(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Non-destructively inject Live Proprioception into the system prompt when attached to `hu.ma.n`."""
        block = self.get_proprioception_prompt()
        if not block or not messages:
            return messages
        # Prevent duplicate injection if already present
        for m in messages:
            if m.get("role") == "system" and isinstance(m.get("content"), str) and _SELF_STATE_MARKER in m["content"]:
                return messages

        updated = [dict(m) for m in messages]
        if updated[0].get("role") == "system" and isinstance(updated[0].get("content"), str):
            updated[0]["content"] = f"{updated[0]['content'].rstrip()}\n\n{block}"
        else:
            updated.insert(0, {"role": "system", "content": block})
        return updated

    def status_snapshot(self) -> dict[str, Any]:
        """Return sanitized `hu.ma.n` connection state for `/api/v1/control/body`."""
        return {
            "mode": self.mode,
            "attached": self.mode == "attached",
            "resource_profile": self.current_resource_profile() or "standalone",
            "last_sync_ts": self.last_sync_ts or None,
            "proprioception": self.last_proprioception,
        }

    async def wait_for_approval(
        self,
        approval_id: str,
        *,
        timeout_s: float = 90.0,
    ) -> dict[str, Any]:
        """Await an event-driven owner decision for `approval_id` on `hu.ma.n`."""
        client = self._build_client()
        if client is None:
            raise RuntimeError("hu.ma.n Body is not reachable.")
        async with client:
            resp = await client.get(
                f"/v1/approvals/{approval_id}/wait",
                params={"timeout_s": max(0.05, min(float(timeout_s), 300.0))},
                timeout=max(10.0, float(timeout_s) + 10.0),
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Approval wait failed ({resp.status_code}): {resp.text[:200]}")
            return resp.json()

    async def _best_effort_notify_approval(self, approval_id: str, capability: str, detail: str) -> None:
        """Push an immediate approval alert to HUD (`vision.confirm_prompt`) and Telegram if configured."""
        client = self._build_client()
        if client is not None:
            with contextlib.suppress(Exception):
                async with client:
                    await client.post(
                        "/v1/capabilities/vision.confirm_prompt/invoke",
                        json={
                            "payload": {
                                "prompt_id": approval_id,
                                "title": f"Approve {capability}?",
                                "detail": detail[:200],
                                "capability": capability,
                            },
                            "timeout_s": 3.0,
                        },
                        timeout=4.0,
                    )
        if self._asgi_app is not None:
            return  # Never push real Telegram network alerts from in-process ASGI test adapters
        with contextlib.suppress(Exception):
            from cortex.nerves.telegram_bot import send_telegram_notification
            from cortex.prefrontal.secrets import resolve_secret

            if resolve_secret("TELEGRAM_BOT_TOKEN"):
                await send_telegram_notification(
                    text=(
                        f"🔐 Approval needed (`{approval_id}`): `{capability}`\n"
                        f"{detail[:220]}\n"
                        f"Reply `/approve_action {approval_id}` or `/deny_action {approval_id}` "
                        "(or click Approve in the Dashboard)."
                    )
                )

    async def read_blackboard(
        self,
        *,
        limit: int = 15,
        topic: str | None = None,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Read recent scrubbed cross-organ thoughts/observations from `hu.ma.n`'s Shared Blackboard."""
        client = self._build_client()
        if client is None:
            return {"count": 0, "tainted": False, "entries": [], "error": "hu.ma.n Body not reachable"}
        params: dict[str, Any] = {"limit": max(1, min(int(limit), 128))}
        if topic:
            params["topic"] = topic.strip()
        if turn_id:
            params["turn_id"] = turn_id.strip()
        try:
            async with client:
                resp = await client.get("/v1/blackboard", params=params, timeout=5.0)
                if resp.status_code == 200:
                    return resp.json()
        except (httpx.HTTPError, OSError, ValueError):
            pass
        return {"count": 0, "tainted": False, "entries": [], "error": "blackboard_unavailable"}

    async def post_blackboard(
        self,
        *,
        content: str,
        kind: str = "thought",
        topic: str = "general",
        tainted: bool = False,
        ttl_s: float = 1800.0,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Post a scrubbed structured thought/plan/observation onto `hu.ma.n`'s Shared Blackboard."""
        client = self._build_client()
        if client is None:
            return {"ok": False, "error": "hu.ma.n Body not reachable"}
        payload: dict[str, Any] = {
            "author_organ": self._organ_id(),
            "kind": kind,
            "topic": topic,
            "content": content,
            "tainted": tainted,
            "ttl_s": min(float(ttl_s), 600.0 if tainted else 3600.0),
        }
        if turn_id:
            payload["turn_id"] = turn_id.strip()
        try:
            async with client:
                resp = await client.post("/v1/blackboard", json=payload, timeout=5.0)
                if resp.status_code == 200:
                    return resp.json()
                return {"ok": False, "error": resp.text[:200]}
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)[:200]}

    async def delete_blackboard(self, entry_id: str, *, author_prefix: str | None = "brain") -> dict[str, Any]:
        """Retract a bad or obsolete Blackboard entry (scoped by author_prefix for LLM calls)."""
        clean_id = (entry_id or "").strip()
        if not clean_id or "/" in clean_id or ".." in clean_id:
            return {"ok": False, "error": "Invalid entry_id."}
        client = self._build_client()
        if client is None:
            return {"ok": False, "error": "hu.ma.n Body not reachable"}
        params = {"author_prefix": author_prefix} if author_prefix else {}
        try:
            async with client:
                resp = await client.delete(f"/v1/blackboard/{clean_id}", params=params, timeout=5.0)
                if resp.status_code == 200:
                    return resp.json()
                return {"ok": False, "error": resp.text[:200]}
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)[:200]}

    async def get_capability_workaround(self, capability: str) -> dict[str, Any] | None:
        """Query `hu.ma.n` Homeostasis for resilient fallback/install/impossible guidance on a failing capability."""
        client = self._build_client()
        if client is None:
            return None
        try:
            async with client:
                resp = await client.get(f"/v1/capabilities/{capability}/workaround", timeout=4.0)
                if resp.status_code == 200:
                    data = resp.json()
                    return data if isinstance(data, dict) else None
        except (httpx.HTTPError, OSError, ValueError):
            pass
        return None

    async def invoke_organ_capability(
        self,
        capability: str,
        payload: dict[str, Any] | None = None,
        *,
        turn_id: str | None = None,
        approval_id: str | None = None,
        timeout_s: float = 60.0,
        wait_for_approval: bool = False,
        approval_timeout_s: float = 90.0,
    ) -> dict[str, Any]:
        """Invoke any attached `hu.ma.n` organ capability live over the Body RPC Push Bus.

        When `wait_for_approval=True` and `hu.ma.n` returns 403 with `[approval_id=apr-...]`,
        automatically notifies the owner, awaits their decision, and retries the exact call seamlessly.
        """
        client = self._build_client()
        if client is None:
            raise RuntimeError("hu.ma.n Body is not reachable (br.ai.n is running standalone).")
        body_req: dict[str, Any] = {
            "payload": payload or {},
            "timeout_s": timeout_s,
        }
        if turn_id:
            body_req["turn_id"] = turn_id
        if approval_id:
            body_req["approval_id"] = approval_id

        async with client:
            resp = await client.post(f"/v1/capabilities/{capability}/invoke", json=body_req, timeout=timeout_s + 5.0)
            if resp.status_code == 403:
                detail = str(resp.json().get("detail", "Blocked by hu.ma.n Immune Taint Gate."))
                match = _APPROVAL_ID_EXTRACT_RE.search(detail)
                if wait_for_approval and match and not approval_id and approval_timeout_s > 0:
                    pending_id = match.group(1)
                    await self._best_effort_notify_approval(pending_id, capability, detail)
                    decision = await self.wait_for_approval(pending_id, timeout_s=approval_timeout_s)
                    status = str(decision.get("status", "pending"))
                    if status == "approved":
                        retry_req = {**body_req, "approval_id": pending_id}
                        retry_resp = await client.post(
                            f"/v1/capabilities/{capability}/invoke",
                            json=retry_req,
                            timeout=timeout_s + 5.0,
                        )
                        if retry_resp.status_code == 200:
                            return retry_resp.json()
                        raise PermissionError(
                            str(retry_resp.json().get("detail", f"Approved retry failed ({retry_resp.status_code})"))
                        )
                    if status == "denied":
                        raise PermissionError(f"Owner denied capability '{capability}' ({pending_id}).")
                    raise PermissionError(
                        f"Timed out waiting for owner approval ({pending_id}) for '{capability}'."
                    )
                raise PermissionError(detail)
            if resp.status_code != 200:
                raise RuntimeError(f"hu.ma.n invoke '{capability}' failed ({resp.status_code}): {resp.text[:240]}")
            return resp.json()

    async def start_background(self) -> None:
        if os.environ.get("HUMAN_DISABLE_AUTO_ATTACH", "").strip().lower() in ("1", "true", "yes"):
            return
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stop_event.clear()
        self._loop_task = asyncio.create_task(self._lifecycle_loop(), name="brain-human-adapter")

    async def stop_background(self) -> None:
        self._stop_event.set()
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None
        await self.detach(reason="brain_shutdown")

    async def _lifecycle_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.mode == "attached":
                ok = await self.send_heartbeat()
                wait_s = self._heartbeat_interval_s if ok else self._probe_interval_s
            else:
                attached = await self.try_attach()
                wait_s = self._heartbeat_interval_s if attached else self._probe_interval_s
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
            except TimeoutError:
                continue


HUMAN_PROXY_ALLOWED_PREFIXES: tuple[str, ...] = (
    "health",
    "v1/policy/actions",
    "v1/policy/evaluate",
    "v1/approvals",
    "v1/organs",
    "v1/proprioception",
    "v1/immune/status",
    "v1/audit",
    "v1/reflection",
    "v1/forge/skills",
    "v1/forge/compile",
    "v1/connectors",
    "v1/blackboard",
    "v1/self-mod/config",
    "v1/self-mod/checkpoint",
    "v1/self-mod/reset-loop-guard",
)
MAX_HUMAN_PROXY_BODY_BYTES = 256 * 1024  # 256 KiB cap prevents OOM DoS on low-RAM Raspberry Pi
MAX_TELEGRAM_AUDIO_B64_CHARS = 14 * 1024 * 1024  # ~10 MiB decoded audio ceiling


def is_allowed_human_subpath(subpath: str, *, method: str = "GET") -> bool:
    """Validate a `hu.ma.n` proxy subpath against traversal, URL-encoded smuggling, HTTP method, and strict prefix allowlist."""
    from urllib.parse import unquote

    decoded = unquote(subpath or "")
    if "\x00" in decoded or "\\" in decoded or "//" in decoded:
        return False
    clean_sub = decoded.strip("/")
    parts = clean_sub.split("/")
    if not clean_sub or ".." in parts or "." in parts:
        return False
    verb = (method or "GET").upper()
    if verb == "DELETE":
        # DELETE is strictly confined to removing a named MCP connector or a single Blackboard entry
        return (
            len(parts) == 3
            and parts[0] == "v1"
            and parts[1] in ("connectors", "blackboard")
            and bool(parts[2])
        )
    return any(clean_sub == p or clean_sub.startswith(p + "/") for p in HUMAN_PROXY_ALLOWED_PREFIXES)


# Process-wide singleton used by `cortex.app`, `cortex.nerves.chat`, and `cortex.nerves.control.host`
human_adapter = HumanOrganAdapter()
