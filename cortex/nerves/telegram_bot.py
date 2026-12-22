"""Pi-hosted Telegram Bot interface for br.ai.n (`cortex/nerves/telegram_bot.py`).

Runs on the always-on Raspberry Pi (talking to the local Pi Router at `http://localhost:8001`,
or directly to Desktop in standalone mode via `BRAIN_API_URL`).

Secrets (strictly in `.env`):
- `TELEGRAM_BOT_TOKEN`         - BotFather token
- `TELEGRAM_ALLOWED_USER_IDS`  - Comma-separated numeric Telegram user/chat IDs allowed to interact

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
import re
from typing import Any

import httpx

from cortex.hippocampus.openwebui_chats import (
    OpenWebUIChatBridge,
    extract_messages_from_chat,
)
from cortex.prefrontal.secrets import load_env_once, resolve_secret

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("Bob-Telegram")

MAX_TELEGRAM_MSG_LEN = 3900
MAX_CHAT_HISTORY = 16
_APPROVAL_ID_RE = re.compile(r"^apr-[a-f0-9]{6,24}$")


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


async def send_telegram_notification(
    text: str = "",
    *,
    audio_bytes: bytes | None = None,
    voice_filename: str = "hu_ma_n.ogg",
    token: str | None = None,
    chat_ids: set[int] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Push a proactive text message and/or playable voice note to authorized owner Telegram chats.

    Reads `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS` strictly from `.env`.
    """
    load_env_once()
    tok = (token if token is not None else resolve_secret("TELEGRAM_BOT_TOKEN")) or ""
    targets = (
        chat_ids
        if chat_ids is not None
        else parse_allowed_ids(resolve_secret("TELEGRAM_ALLOWED_USER_IDS"))
    )
    if not tok:
        return {"ok": False, "sent": 0, "error": "TELEGRAM_BOT_TOKEN is not configured in .env."}
    if not targets:
        return {"ok": False, "sent": 0, "error": "TELEGRAM_ALLOWED_USER_IDS is empty in .env."}
    if not text.strip() and not audio_bytes:
        return {"ok": False, "sent": 0, "error": "Provide either non-empty 'text' or 'audio_bytes'."}

    base = f"https://api.telegram.org/bot{tok}"
    sent = 0
    errors: list[str] = []
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        for cid in sorted(targets):
            if text.strip():
                r_txt = await client.post(
                    f"{base}/sendMessage",
                    json={"chat_id": cid, "text": text.strip()[:MAX_TELEGRAM_MSG_LEN]},
                )
                if r_txt.status_code == 200:
                    sent += 1
                else:
                    errors.append(f"chat {cid} text HTTP {r_txt.status_code}")
            if audio_bytes:
                r_voice = await client.post(
                    f"{base}/sendVoice",
                    data={"chat_id": str(cid), "caption": text.strip()[:200] if text.strip() else ""},
                    files={"voice": (voice_filename, audio_bytes, "audio/ogg")},
                )
                if r_voice.status_code == 200:
                    sent += 1
                else:
                    errors.append(f"chat {cid} voice HTTP {r_voice.status_code}")
    finally:
        if owns_client:
            await client.aclose()

    return {"ok": sent > 0 and not errors, "sent": sent, "targets": len(targets), "errors": errors}


class BrainTelegramBot:
    """Async Telegram Bot API long-polling client + build update notifier."""

    def __init__(
        self,
        *,
        token: str | None = None,
        allowed_user_ids: set[int] | None = None,
        brain_api_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        owui_bridge: OpenWebUIChatBridge | None = None,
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
        self.owui_bridge = owui_bridge or OpenWebUIChatBridge(http_client=http_client)
        self._offset: int = 0
        self._histories: dict[int, list[dict[str, str]]] = {}
        self._selected_models: dict[int, str] = {}
        self._last_model_list: dict[int, list[str]] = {}
        self._owui_chat_ids: dict[int, str] = {}
        self._last_owui_chats: dict[int, list[dict[str, Any]]] = {}
        self._known_project_states: dict[str, tuple[str, int]] = {}
        self._notified_approval_ids: set[str] = set()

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

    async def send_photo(self, chat_id: int, image_bytes: bytes, content_type: str = "image/png", caption: str = "") -> None:
        """Send a generated image (e.g. from Open WebUI / ComfyUI) back as a native Telegram photo."""
        if self._client is None or not self.token:
            return
        ext = "jpg" if "jpeg" in content_type or "jpg" in content_type else ("webp" if "webp" in content_type else "png")
        try:
            await self._client.post(
                f"{self.tg_base}/sendPhoto",
                data={"chat_id": str(chat_id), **({"caption": caption[:1000]} if caption else {})},
                files={"photo": (f"image.{ext}", image_bytes, content_type)},
                timeout=30.0,
            )
        except httpx.HTTPError as e:
            logger.warning("Telegram sendPhoto failed: %s", e)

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
                    f"GPU: {gpu.get('name')} - {gpu.get('vram_used_mb')}/{gpu.get('vram_total_mb')} MiB ({gpu.get('temperature_c')}°C)"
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
            owui_state = f"Synced ({self.owui_bridge.base_url})" if self.owui_bridge.configured else "Direct (set OPENWEBUI_API_KEY in .env to sync)"
            return (
                f"🧠 br.ai.n Telegram Gateway (Model: {active_model})\n"
                f"🔗 Open WebUI Bridge: {owui_state}\n\n"
                "Model & Open WebUI Chat Controls:\n"
                "  /models - List all available local & paid models\n"
                "  /model <number|name> - Switch active model (e.g. Qwen4, Paid, or Bob)\n"
                "  /chats - List recent Open WebUI sidebar chats\n"
                "  /chat <number|id> - Attach Telegram to an Open WebUI chat\n"
                "  /new [title] - Start a fresh synced chat thread\n"
                "  /owui - Check Open WebUI bridge status & active thread link\n"
                "  /clear - Reset chat session\n\n"
                "Informational & Host Controls:\n"
                "  /status - Online/Busy/Offline badge + GPU VRAM\n"
                "  /wake - Wake Desktop PC via WoL\n"
                "  /screen on | /screen off - Start/stop Desktop GUI\n"
                "  /shutdown - Safe Desktop shutdown\n"
                "  /routing - Routing policy matrix & daily spend\n"
                "  /approvals - List pending hu.ma.n permission approvals\n"
                "  /approve_action <id> | /deny_action <id> - Decide a pending approval\n\n"
                "Build & Automation Controls:\n"
                "  /projects, /plan <name> <goal>, /approve <name> [--all]\n"
                "  /pause <name>, /resume <name>, /redirect <name> <note>, /promote <name>\n"
                "  /kb list|search|ingest|merge\n\n"
                "Or send any regular message to chat with your selected model!"
            )

        if lower == "/approvals":
            try:
                r = await self._client.get(
                    f"{self.brain_api_url}/api/v1/control/human/v1/approvals",
                    params={"status": "pending"},
                    timeout=10.0,
                )
                if r.status_code != 200:
                    return f"⚠️ Could not fetch pending approvals (HTTP {r.status_code}). Is hu.ma.n running?"
                items = r.json().get("approvals", [])
                if not items:
                    return "✅ No pending hu.ma.n approvals."
                lines = ["🔐 Pending hu.ma.n Approvals:"]
                for item in items[:10]:
                    taint_flag = " [TAINTED]" if item.get("tainted") else ""
                    lines.append(
                        f"- `{item['approval_id']}` · `{item['capability']}`{taint_flag}\n"
                        f"  {item.get('reason', '')[:140]}"
                    )
                lines.append("\nReply `/approve_action <id>` or `/deny_action <id>`.")
                return "\n".join(lines)
            except (httpx.HTTPError, ValueError) as e:
                return f"⚠️ Approvals lookup failed: {e}"

        if lower.startswith(("/approve_action ", "/deny_action ")):
            is_approve = lower.startswith("/approve_action ")
            aid = cleaned.split(None, 1)[1].strip()
            if not _APPROVAL_ID_RE.fullmatch(aid):
                return "⚠️ Invalid approval ID format (expected `apr-<hex>`). Run `/approvals` to list pending IDs."
            try:
                r = await self._client.post(
                    f"{self.brain_api_url}/api/v1/control/human/v1/approvals/{aid}/decide",
                    json={"decision": "approve" if is_approve else "deny", "decided_by": "telegram"},
                    timeout=10.0,
                )
                if r.status_code != 200:
                    return f"⚠️ Could not update approval `{aid}` (HTTP {r.status_code}): {r.text[:160]}"
                data = r.json()
                cap = str(data.get("capability", ""))
                st = str(data.get("status", ""))
                if is_approve and cap == "edge.wake_desktop" and st == "approved":
                    try:
                        w = await self._client.get(f"{self.brain_api_url}/wake-desktop", timeout=150.0)
                        w_msg = w.json().get("message", "Wake triggered.") if w.status_code == 200 else f"HTTP {w.status_code}"
                        return f"✅ Approved `{aid}` (`edge.wake_desktop`). Desktop wake result: {w_msg}"
                    except (httpx.HTTPError, ValueError) as exc:
                        return f"✅ Approved `{aid}` (`edge.wake_desktop`), but wake request reported: {exc}"
                icon = "✅" if st == "approved" else "🛑"
                return f"{icon} Approval `{aid}` (`{cap}`) marked `{st}`."
            except (httpx.HTTPError, ValueError) as e:
                return f"⚠️ Approval decision failed: {e}"

        if lower == "/clear":
            self._histories.pop(chat_id, None)
            self._owui_chat_ids.pop(chat_id, None)
            return "🧹 Chat session reset (next message starts a fresh conversation)."

        if lower == "/owui":
            if not self.owui_bridge.configured:
                return (
                    "ℹ️ Open WebUI Chat Bridge is currently OFF.\n"
                    "Set `OPENWEBUI_URL` (e.g. `http://localhost:3000`) and `OPENWEBUI_API_KEY` "
                    "(from Open WebUI -> Settings -> Account -> API Keys) in `.env` and restart `./start_telegram.sh` "
                    "to sync Telegram chats with Open WebUI and unlock Open WebUI tools/RAG/ComfyUI."
                )
            active_cid = self._owui_chat_ids.get(chat_id)
            link = f"{self.owui_bridge.base_url}/c/{active_cid}" if active_cid else "(will create on next message)"
            return f"✅ Open WebUI Bridge ACTIVE\nServer: {self.owui_bridge.base_url}\nCurrent Thread: {link}"

        if lower == "/new" or lower.startswith("/new "):
            title = cleaned[4:].strip()
            self._histories.pop(chat_id, None)
            self._owui_chat_ids.pop(chat_id, None)
            if self.owui_bridge.configured:
                active_model = self._selected_models.get(chat_id, "Bob")
                created = await self.owui_bridge.create_chat(title or "Telegram Chat", active_model)
                if created and created.get("id"):
                    cid = str(created["id"])
                    self._owui_chat_ids[chat_id] = cid
                    return f"✨ Started new Open WebUI chat: `{created.get('title', title or 'Telegram Chat')}`\n{self.owui_bridge.base_url}/c/{cid}"
            return "✨ Started a fresh conversation."

        if lower == "/chats":
            if not self.owui_bridge.configured:
                return "⚠️ Open WebUI bridge not configured. Set `OPENWEBUI_API_KEY` in `.env` to browse Open WebUI chats."
            chats = await self.owui_bridge.list_chats(limit=10)
            self._last_owui_chats[chat_id] = chats
            if not chats:
                return "📭 No Open WebUI chats found yet. Send a message or `/new` to start one."
            active_cid = self._owui_chat_ids.get(chat_id)
            lines = ["💬 Recent Open WebUI Chats:"]
            for idx, c in enumerate(chats, 1):
                mark = " ✅" if c["id"] == active_cid else ""
                lines.append(f"  {idx}. {c['title']}{mark}")
            lines.append("\nAttach with `/chat <number>` or start fresh with `/new`.")
            return "\n".join(lines)

        if lower == "/chat" or lower.startswith("/chat "):
            if not self.owui_bridge.configured:
                return "⚠️ Open WebUI bridge not configured. Set `OPENWEBUI_API_KEY` in `.env`."
            arg = cleaned[5:].strip()
            if not arg:
                active_cid = self._owui_chat_ids.get(chat_id)
                return f"Current Open WebUI chat: `{active_cid or 'none'}`. Use `/chats` to pick one."
            chats = self._last_owui_chats.get(chat_id) or await self.owui_bridge.list_chats(limit=15)
            self._last_owui_chats[chat_id] = chats
            target_id = arg
            if arg.isdigit():
                idx = int(arg) - 1
                if 0 <= idx < len(chats):
                    target_id = chats[idx]["id"]
                else:
                    return f"⚠️ Chat number {arg} out of range (1–{len(chats)}). Run `/chats`."
            doc = await self.owui_bridge.get_chat(target_id)
            if doc is None:
                return f"⚠️ Could not load Open WebUI chat `{target_id}`."
            self._owui_chat_ids[chat_id] = str(doc.get("id") or target_id)
            msgs = extract_messages_from_chat(doc)
            preview = f"\nLast message: {msgs[-1]['content'][:220]}" if msgs else ""
            return f"🔗 Attached to Open WebUI chat: `{doc.get('title', target_id)}` ({len(msgs)} msgs){preview}"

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
        is_control_bang = False
        for cmd in slash_to_bang:
            if lower == cmd or lower.startswith(cmd + " "):
                forwarded_text = "!" + cleaned[1:]
                is_control_bang = True
                break
        if forwarded_text.startswith("!"):
            is_control_bang = True

        selected_model = self._selected_models.get(chat_id, "Bob")

        # Route conversational messages through Open WebUI when OPENWEBUI_API_KEY is configured
        # so chats sync to Open WebUI's sidebar and invoke Open WebUI Tools/RAG/SearXNG/ComfyUI!
        if not is_control_bang and self.owui_bridge.configured:
            try:
                res = await self.owui_bridge.send_message(
                    cleaned,
                    model=selected_model,
                    chat_id=self._owui_chat_ids.get(chat_id),
                    title=f"Telegram: {cleaned[:48]}",
                )
                if res.get("chat_id"):
                    self._owui_chat_ids[chat_id] = str(res["chat_id"])
                for img_url in res.get("image_urls") or []:
                    img_data = await self.owui_bridge.download_image(img_url)
                    if img_data:
                        await self.send_photo(chat_id, img_data[0], content_type=img_data[1])
                return str(res.get("reply") or "(empty response)")
            except RuntimeError as e:
                logger.warning("Open WebUI bridge call failed (%s); falling back to direct br.ai.n API.", e)

        history = self._histories.setdefault(chat_id, [])
        history.append({"role": "user", "content": forwarded_text})
        if len(history) > MAX_CHAT_HISTORY:
            history[:] = history[-MAX_CHAT_HISTORY:]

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

        # Also check pending hu.ma.n approvals (e.g. edge.wake_desktop, privileged actions)
        try:
            ar = await self._client.get(
                f"{self.brain_api_url}/api/v1/control/human/v1/approvals",
                params={"status": "pending"},
                timeout=4.0,
            )
            if ar.status_code == 200:
                for item in ar.json().get("approvals", []):
                    aid = str(item.get("approval_id", ""))
                    if aid and aid not in self._notified_approval_ids:
                        self._notified_approval_ids.add(aid)
                        taint_flag = " [TAINTED]" if item.get("tainted") else ""
                        alerts.append(
                            f"🔐 Approval Needed · `{aid}` (`{item.get('capability', '')}`){taint_flag}\n"
                            f"{str(item.get('reason', ''))[:160]}\n"
                            f"Reply `/approve_action {aid}` or `/deny_action {aid}`."
                        )
        except (httpx.HTTPError, ValueError):
            pass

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
            if self.owui_bridge._external_client is None:
                self.owui_bridge._external_client = self._client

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
