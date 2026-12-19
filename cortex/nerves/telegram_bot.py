"""Pi-hosted Telegram Bot interface for br.ai.n (`cortex/nerves/telegram_bot.py`).

Runs on the always-on Raspberry Pi (talking to the local Pi Router at `http://localhost:8001`,
or directly to Desktop in standalone mode via `BRAIN_API_URL`).

Secrets (strictly in `.env`):
- `TELEGRAM_BOT_TOKEN`         — BotFather token
- `TELEGRAM_ALLOWED_USER_IDS`  — Comma-separated numeric Telegram user/chat IDs allowed to interact

Capabilities:
- Full conversational chat with Bob (preserving per-chat context like Open WebUI)
- Informational commands: `/status`, `/wake`, `/screen on|off`, `/shutdown`, `/routing`,
  `/projects`, `/plan`, `/approve`, `/pause`, `/resume`, `/redirect`, `/promote`, `/kb`, `/clear`
- Proactive automation & build lifecycle notifications pushed to subscribed chats whenever
  a project hits `awaiting_plan_approval`, `checkpoint_paused`, `paused`, `completed`, or `failed`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from cortex.prefrontal.secrets import load_env_once, resolve_secret

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("Bob-Telegram")

MAX_TELEGRAM_MSG_LEN = 3900
MAX_CHAT_HISTORY = 16


def parse_allowed_ids(raw: str | None) -> set[int]:
    """Parse comma-separated numeric Telegram user/chat IDs from `.env`."""
    ids: set[int] = set()
    if not raw:
        return ids
    for tok in raw.split(","):
        tok = tok.strip()
        if tok.lstrip("-").isdigit():
            ids.add(int(tok))
    return ids


class BrainTelegramBot:
    """Async Telegram Bot API long-polling client + build update notifier."""

    def __init__(
        self,
        *,
        token: str | None = None,
        allowed_user_ids: set[int] | None = None,
        brain_api_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        load_env_once()
        self.token = token or resolve_secret("TELEGRAM_BOT_TOKEN") or ""
        self.allowed_ids = (
            allowed_user_ids
            if allowed_user_ids is not None
            else parse_allowed_ids(resolve_secret("TELEGRAM_ALLOWED_USER_IDS"))
        )
        self.brain_api_url = (brain_api_url or os.getenv("BRAIN_API_URL", "http://localhost:8001")).rstrip("/")
        self._external_client = http_client
        self._client: httpx.AsyncClient | None = http_client
        self._offset: int = 0
        self._histories: dict[int, list[dict[str, str]]] = {}
        self._selected_models: dict[int, str] = {}
        self._last_model_list: dict[int, list[str]] = {}
        self._known_project_states: dict[str, tuple[str, int]] = {}

    @property
    def tg_base(self) -> str:
        return f"https://api.telegram.org/bot{self.token}"

    def is_authorized(self, user_id: int | None, chat_id: int | None) -> bool:
        """Fail closed unless TELEGRAM_ALLOWED_USER_IDS explicitly permits this user/chat."""
        if not self.allowed_ids:
            return False
        return (user_id in self.allowed_ids) or (chat_id in self.allowed_ids)

    async def send_message(self, chat_id: int, text: str) -> None:
        """Send a text message (auto-chunking if longer than Telegram's limit)."""
        if self._client is None or not self.token:
            return
        chunks = [text[i : i + MAX_TELEGRAM_MSG_LEN] for i in range(0, max(1, len(text)), MAX_TELEGRAM_MSG_LEN)]
        for chunk in chunks:
            try:
                await self._client.post(
                    f"{self.tg_base}/sendMessage",
                    json={"chat_id": chat_id, "text": chunk},
                    timeout=15.0,
                )
            except httpx.HTTPError as e:
                logger.warning("Telegram sendMessage failed: %s", e)

    async def _format_status(self) -> str:
        assert self._client is not None
        try:
            resp = await self._client.get(f"{self.brain_api_url}/api/v1/control/status", timeout=5.0)
            if resp.status_code != 200:
                return f"⚠️ Status endpoint returned HTTP {resp.status_code}"
            data = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            return f"❌ br.ai.n unreachable: {e}"

        desktop = data.get("desktop") if data.get("node") == "router" else data
        state_lbl = data.get("desktop_status") or data.get("status") or "unknown"
        icon = "🔴" if state_lbl == "offline" else ("🟡" if data.get("busy") else "🟢")
        lines = [f"{icon} Desktop PC: {state_lbl}"]
        if isinstance(desktop, dict):
            gpu = desktop.get("gpu")
            if isinstance(gpu, dict):
                lines.append(
                    f"GPU: {gpu.get('name')} — {gpu.get('vram_used_mb')}/{gpu.get('vram_total_mb')} MiB ({gpu.get('temperature_c')}°C)"
                )
            gui = desktop.get("gui")
            if isinstance(gui, dict):
                lines.append(f"Display: {gui.get('mode')}")
            if desktop.get("active_model"):
                lines.append(f"Active Model: {desktop.get('active_model')}")
        return "\n".join(lines)

    async def _list_available_models(self) -> list[str]:
        """Fetch available models (Bob, Qwen4 presets, Ollama, local GGUFs & Paid models)."""
        assert self._client is not None
        resp = await self._client.get(f"{self.brain_api_url}/v1/models", timeout=5.0)
        if resp.status_code != 200:
            return ["Bob"]
        data = resp.json().get("data", [])
        models = [str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")]
        return models or ["Bob"]

    async def handle_text(self, chat_id: int, user_id: int | None, text: str) -> str:
        """Process one incoming Telegram message and return the reply text."""
        if not self.is_authorized(user_id, chat_id):
            logger.warning("Rejected unauthorized Telegram access (user_id=%s, chat_id=%s)", user_id, chat_id)
            return "⛔ Unauthorized. Add your numeric Telegram ID to TELEGRAM_ALLOWED_USER_IDS in .env."

        assert self._client is not None
        cleaned = (text or "").strip()
        if not cleaned:
            return ""

        lower = cleaned.lower()

        if lower in ("/start", "/help"):
            active_model = self._selected_models.get(chat_id, "Bob")
            return (
                f"🧠 br.ai.n Telegram Gateway (Model: {active_model})\n\n"
                "Model & Chat Controls:\n"
                "  /models — List all available local & paid models\n"
                "  /model <number|name> — Switch active model (e.g. Qwen4, Paid, or Bob)\n"
                "  /clear — Reset chat history\n\n"
                "Informational & Host Controls:\n"
                "  /status — Online/Busy/Offline badge + GPU VRAM\n"
                "  /wake — Wake Desktop PC via WoL\n"
                "  /screen on | /screen off — Start/stop Desktop GUI\n"
                "  /shutdown — Safe Desktop shutdown\n"
                "  /routing — Routing policy matrix & daily spend\n\n"
                "Build & Automation Controls:\n"
                "  /projects, /plan <name> <goal>, /approve <name> [--all]\n"
                "  /pause <name>, /resume <name>, /redirect <name> <note>, /promote <name>\n"
                "  /kb list|search|ingest|merge\n\n"
                "Or send any regular message to chat with your selected model!"
            )

        if lower == "/clear":
            self._histories.pop(chat_id, None)
            return "🧹 Chat history cleared."

        if lower == "/models":
            try:
                models = await self._list_available_models()
                self._last_model_list[chat_id] = models
                cur = self._selected_models.get(chat_id, "Bob")
                lines = [f"🤖 Available Models (current: {cur}):"]
                for idx, name in enumerate(models, 1):
                    mark = " ✅" if name == cur else ""
                    lines.append(f"  {idx}. {name}{mark}")
                lines.append("\nSwitch with `/model <number>` or `/model <name>` (fuzzy match supported).")
                return "\n".join(lines)
            except (httpx.HTTPError, ValueError) as e:
                return f"⚠️ Could not fetch models: {e}"

        if lower == "/model" or lower.startswith("/model "):
            arg = cleaned[6:].strip()
            if not arg:
                cur = self._selected_models.get(chat_id, "Bob")
                return f"🤖 Current chat model: `{cur}`\nUse `/models` to list options or `/model <number|name>` to switch."
            try:
                models = self._last_model_list.get(chat_id) or await self._list_available_models()
                self._last_model_list[chat_id] = models
            except (httpx.HTTPError, ValueError):
                models = ["Bob"]

            chosen: str | None = None
            if arg.isdigit():
                idx = int(arg) - 1
                if 0 <= idx < len(models):
                    chosen = models[idx]
                else:
                    return f"⚠️ Model number {arg} out of range (1–{len(models)}). Run `/models`."
            else:
                # Exact match -> case-insensitive exact -> substring match -> raw model ID fallback
                for m in models:
                    if m.lower() == arg.lower():
                        chosen = m
                        break
                if chosen is None:
                    matches = [m for m in models if arg.lower() in m.lower()]
                    chosen = matches[0] if matches else arg

            self._selected_models[chat_id] = chosen
            return f"✅ Switched chat model to: `{chosen}`"

        if lower == "/status":
            cur = self._selected_models.get(chat_id, "Bob")
            return f"{await self._format_status()}\nSelected Chat Model: {cur}"

        if lower == "/wake":
            try:
                resp = await self._client.get(f"{self.brain_api_url}/wake-desktop", timeout=150.0)
                return f"⚡ {resp.json().get('message', resp.text[:200])}"
            except (httpx.HTTPError, ValueError) as e:
                return f"⚠️ Wake failed: {e}"

        # Map slash commands cleanly to br.ai.n's universal `!` chat commands
        slash_to_bang = (
            "/screen", "/gui", "/shutdown", "/scan", "/routing", "/paid", "/escalate",
            "/projects", "/plan", "/approve", "/pause", "/resume", "/redirect", "/promote",
            "/inspect", "/kb", "/doctor", "/build", "/logs", "/stop",
        )
        forwarded_text = cleaned
        for cmd in slash_to_bang:
            if lower == cmd or lower.startswith(cmd + " "):
                forwarded_text = "!" + cleaned[1:]
                break

        history = self._histories.setdefault(chat_id, [])
        history.append({"role": "user", "content": forwarded_text})
        if len(history) > MAX_CHAT_HISTORY:
            history[:] = history[-MAX_CHAT_HISTORY:]

        selected_model = self._selected_models.get(chat_id, "Bob")
        try:
            resp = await self._client.post(
                f"{self.brain_api_url}/v1/chat/completions",
                json={"model": selected_model, "messages": list(history), "stream": False},
                timeout=300.0,
            )
            if resp.status_code != 200:
                return f"⚠️ br.ai.n returned HTTP {resp.status_code}: {resp.text[:250]}"
            data = resp.json()
            reply = (
                (data.get("choices") or [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            ) or "(empty response)"
            history.append({"role": "assistant", "content": reply})
            return reply
        except (httpx.HTTPError, ValueError) as e:
            return f"⚠️ Request failed: {e}"

    async def check_build_notifications(self) -> list[str]:
        """Poll `/api/v1/control/projects` and emit human alerts on lifecycle transitions."""
        if self._client is None:
            return []
        try:
            resp = await self._client.get(f"{self.brain_api_url}/api/v1/control/projects", timeout=5.0)
            if resp.status_code != 200:
                return []
            projects_list = resp.json().get("projects", [])
        except (httpx.HTTPError, ValueError):
            return []

        alerts: list[str] = []
        notifiable = {"awaiting_plan_approval", "checkpoint_paused", "paused", "completed", "failed"}
        for proj in projects_list:
            name = str(proj.get("name", ""))
            lifecycle = str(proj.get("lifecycle", "idle"))
            done = int(proj.get("steps_completed", 0))
            total = int(proj.get("steps_total", 0))
            prev = self._known_project_states.get(name)
            cur = (lifecycle, done)
            self._known_project_states[name] = cur

            if prev is not None and prev != cur and lifecycle in notifiable:
                next_hint = ""
                if lifecycle == "awaiting_plan_approval":
                    next_hint = f"\nReply `/approve {name}` to start Phase 1."
                elif lifecycle == "checkpoint_paused":
                    next_hint = f"\nReply `/resume {name}` or `/redirect {name} <note>`."
                elif lifecycle == "completed":
                    next_hint = f"\nReply `/promote {name}` to push to your main PC."
                alerts.append(
                    f"🔔 Build Update · `{name}` -> `{lifecycle}` ({done}/{total} steps){next_hint}"
                )

        if alerts and self.allowed_ids:
            for cid in self.allowed_ids:
                for alert in alerts:
                    await self.send_message(cid, alert)
        return alerts

    async def _poll_once(self) -> None:
        assert self._client is not None
        resp = await self._client.get(
            f"{self.tg_base}/getUpdates",
            params={"timeout": 25, "offset": self._offset},
            timeout=35.0,
        )
        if resp.status_code != 200:
            await asyncio.sleep(3.0)
            return
        for upd in resp.json().get("result", []):
            self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
            msg: dict[str, Any] = upd.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            user_id = (msg.get("from") or {}).get("id")
            text = msg.get("text")
            if chat_id is None or not text:
                continue
            reply = await self.handle_text(int(chat_id), int(user_id) if user_id is not None else None, str(text))
            if reply:
                await self.send_message(int(chat_id), reply)

    async def run_forever(self) -> None:
        """Start Telegram long-polling + background automation update watcher."""
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not set in .env.")
        if not self.allowed_ids:
            raise RuntimeError("TELEGRAM_ALLOWED_USER_IDS must be set in .env (fail-closed security).")

        owns = self._external_client is None
        if owns:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))

        async def _watcher():
            while True:
                try:
                    await self.check_build_notifications()
                except asyncio.CancelledError:
                    break
                except Exception as e:  # noqa: BLE001
                    logger.debug("Build notifier tick error: %s", e)
                await asyncio.sleep(15.0)

        watcher_task = asyncio.create_task(_watcher())
        logger.info("Telegram bot polling started (gateway=%s, allowed=%s)", self.brain_api_url, sorted(self.allowed_ids))
        try:
            while True:
                try:
                    await self._poll_once()
                except asyncio.CancelledError:
                    break
                except Exception as e:  # noqa: BLE001
                    logger.warning("Telegram poll error: %s", e)
                    await asyncio.sleep(3.0)
        finally:
            watcher_task.cancel()
            if owns and self._client is not None:
                await self._client.aclose()


if __name__ == "__main__":
    asyncio.run(BrainTelegramBot().run_forever())
