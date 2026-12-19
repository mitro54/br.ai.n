"""Shared Open WebUI Chat Bridge (`cortex/hippocampus/openwebui_chats.py`).

Lets Telegram, the VS Code extension, and any other interface converse *through* Open WebUI's
native `/api/chat/completions` + `/api/v1/chats` APIs so:
1. Every conversation appears live in Open WebUI's sidebar and can be continued seamlessly
   across Telegram, VS Code, and the browser.
2. Open WebUI's workspace models, Python Tools, SearXNG web search, ComfyUI image generation,
   and RAG knowledge bases work automatically across every connected interface.

Secrets: `OPENWEBUI_API_KEY` is read strictly from `.env` via `resolve_secret`.
"""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from typing import Any
from urllib.parse import urljoin

import httpx

from cortex.prefrontal.secrets import load_env_once, resolve_secret
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-OpenWebUI-Chats")

_IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")


def get_openwebui_url(explicit_url: str | None = None) -> str:
    """Resolve Open WebUI base URL from env (defaults to http://localhost:3000)."""
    load_env_once()
    return (explicit_url or os.getenv("OPENWEBUI_URL", "http://localhost:3000")).strip().rstrip("/")


def get_openwebui_api_key(explicit_key: str | None = None) -> str | None:
    """Resolve Open WebUI API key strictly from `.env` / environment."""
    return explicit_key or resolve_secret("OPENWEBUI_API_KEY")


def is_openwebui_bridge_configured(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
) -> bool:
    return bool(get_openwebui_url(base_url) and get_openwebui_api_key(api_key))


def extract_image_urls(markdown_text: str, base_url: str) -> list[str]:
    """Extract absolute image URLs from Markdown image tags (e.g. ComfyUI outputs in Open WebUI)."""
    urls: list[str] = []
    seen: set[str] = set()
    for match in _IMAGE_MD_RE.finditer(markdown_text or ""):
        raw = match.group(1).strip()
        if not raw or raw.startswith("data:"):
            continue
        full = raw if raw.startswith(("http://", "https://")) else urljoin(base_url + "/", raw.lstrip("/"))
        if full not in seen:
            seen.add(full)
            urls.append(full)
    return urls


def extract_messages_from_chat(chat_doc: dict[str, Any]) -> list[dict[str, str]]:
    """Extract ordered `{role, content, id}` messages from an Open WebUI chat JSON object."""
    inner = chat_doc.get("chat") if isinstance(chat_doc.get("chat"), dict) else chat_doc
    if not isinstance(inner, dict):
        return []

    # Open WebUI stores canonical messages either in `messages` list or `history.messages` tree
    raw_list = inner.get("messages")
    if isinstance(raw_list, list) and raw_list:
        out: list[dict[str, str]] = []
        for m in raw_list:
            if isinstance(m, dict) and m.get("role") in ("user", "assistant", "system"):
                out.append({
                    "id": str(m.get("id") or ""),
                    "role": str(m["role"]),
                    "content": str(m.get("content") or ""),
                })
        if out:
            return out

    history = inner.get("history")
    if isinstance(history, dict) and isinstance(history.get("messages"), dict):
        msg_map = history["messages"]
        cur_id = history.get("currentId")
        chain: list[dict[str, str]] = []
        visited: set[str] = set()
        while cur_id and str(cur_id) not in visited and str(cur_id) in msg_map:
            visited.add(str(cur_id))
            node = msg_map[str(cur_id)]
            if isinstance(node, dict) and node.get("role") in ("user", "assistant", "system"):
                chain.append({
                    "id": str(node.get("id") or cur_id),
                    "role": str(node["role"]),
                    "content": str(node.get("content") or ""),
                })
            cur_id = node.get("parentId") if isinstance(node, dict) else None
        chain.reverse()
        return chain

    return []


def _append_turn_to_chat_obj(
    chat_obj: dict[str, Any],
    *,
    user_text: str,
    assistant_text: str,
    model: str,
) -> dict[str, Any]:
    """Append a user + assistant turn to Open WebUI's `chat` JSON structure (messages + history tree)."""
    now = int(time.time())
    chat = dict(chat_obj) if isinstance(chat_obj, dict) else {}
    models = list(chat.get("models") or [])
    if model and model not in models:
        models.insert(0, model)
    chat["models"] = models or [model]

    history = dict(chat.get("history") or {})
    msg_map = dict(history.get("messages") or {})
    parent_id = history.get("currentId")

    user_id = str(uuid.uuid4())
    asst_id = str(uuid.uuid4())

    user_node: dict[str, Any] = {
        "id": user_id,
        "parentId": parent_id,
        "childrenIds": [asst_id],
        "role": "user",
        "content": user_text,
        "timestamp": now,
        "models": [model],
    }
    asst_node: dict[str, Any] = {
        "id": asst_id,
        "parentId": user_id,
        "childrenIds": [],
        "role": "assistant",
        "content": assistant_text,
        "model": model,
        "modelName": model,
        "timestamp": now,
        "done": True,
    }

    if parent_id and str(parent_id) in msg_map and isinstance(msg_map[str(parent_id)], dict):
        parent_node = dict(msg_map[str(parent_id)])
        kids = list(parent_node.get("childrenIds") or [])
        if user_id not in kids:
            kids.append(user_id)
        parent_node["childrenIds"] = kids
        msg_map[str(parent_id)] = parent_node

    msg_map[user_id] = user_node
    msg_map[asst_id] = asst_node

    history["messages"] = msg_map
    history["currentId"] = asst_id
    chat["history"] = history

    flat_msgs = list(chat.get("messages") or [])
    flat_msgs.append(user_node)
    flat_msgs.append(asst_node)
    chat["messages"] = flat_msgs
    return chat


class OpenWebUIChatBridge:
    """Async client for synced, tool-enabled conversations through Open WebUI."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._explicit_url = base_url
        self._explicit_key = api_key
        self._external_client = http_client

    @property
    def base_url(self) -> str:
        return get_openwebui_url(self._explicit_url)

    @property
    def api_key(self) -> str | None:
        return get_openwebui_api_key(self._explicit_key)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key or ''}",
            "Content-Type": "application/json",
        }

    def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        if state.http_client is not None:
            return state.http_client, False
        return httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0)), True

    async def list_chats(self, limit: int = 15) -> list[dict[str, Any]]:
        """List recent Open WebUI sidebar chats."""
        if not self.configured:
            return []
        client, owns = self._get_client()
        try:
            resp = await client.get(
                f"{self.base_url}/api/v1/chats",
                params={"page": 1},
                headers=self._headers(),
                timeout=15.0,
            )
            if resp.status_code != 200:
                return []
            raw = resp.json()
            items = raw if isinstance(raw, list) else raw.get("chats", [])
            result: list[dict[str, Any]] = []
            for item in (items or [])[:limit]:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                result.append({
                    "id": str(item["id"]),
                    "title": str(item.get("title") or "Untitled Chat"),
                    "updated_at": item.get("updated_at") or item.get("created_at") or 0,
                    "url": f"{self.base_url}/c/{item['id']}",
                })
            return result
        except (httpx.HTTPError, OSError, ValueError) as e:
            logger.warning("Open WebUI list_chats failed: %s", e)
            return []
        finally:
            if owns:
                await client.aclose()

    async def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        """Fetch a persisted Open WebUI chat document by ID."""
        if not self.configured or not chat_id:
            return None
        client, owns = self._get_client()
        try:
            resp = await client.get(
                f"{self.base_url}/api/v1/chats/{chat_id}",
                headers=self._headers(),
                timeout=15.0,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except (httpx.HTTPError, OSError, ValueError) as e:
            logger.warning("Open WebUI get_chat(%s) failed: %s", chat_id, e)
            return None
        finally:
            if owns:
                await client.aclose()

    async def create_chat(self, title: str, model: str) -> dict[str, Any] | None:
        """Create a new persisted chat in Open WebUI's sidebar."""
        if not self.configured:
            return None
        client, owns = self._get_client()
        try:
            payload = {
                "chat": {
                    "id": "",
                    "title": title[:120] or "New Chat",
                    "models": [model],
                    "messages": [],
                    "history": {"messages": {}, "currentId": None},
                    "timestamp": int(time.time() * 1000),
                }
            }
            resp = await client.post(
                f"{self.base_url}/api/v1/chats/new",
                json=payload,
                headers=self._headers(),
                timeout=15.0,
            )
            if resp.status_code not in (200, 201):
                logger.warning("Open WebUI create_chat HTTP %s: %s", resp.status_code, resp.text[:200])
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except (httpx.HTTPError, OSError, ValueError) as e:
            logger.warning("Open WebUI create_chat failed: %s", e)
            return None
        finally:
            if owns:
                await client.aclose()

    async def send_message(
        self,
        user_text: str,
        *,
        model: str = "Bob",
        chat_id: str | None = None,
        title: str | None = None,
        system_context: str | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Send a turn through Open WebUI `/api/chat/completions` and persist to its sidebar chat."""
        if not self.configured:
            raise RuntimeError("Open WebUI bridge is not configured (set OPENWEBUI_API_KEY in .env).")

        client, owns = self._get_client()
        try:
            existing_doc = await self.get_chat(chat_id) if chat_id else None
            active_chat_id = str(existing_doc.get("id") or "") if existing_doc else ""
            chat_title = str(existing_doc.get("title") or "") if existing_doc else ""

            if not active_chat_id:
                derived_title = (title or user_text.strip().splitlines()[0][:64] or "br.ai.n Chat").strip()
                created = await self.create_chat(derived_title, model)
                if created and created.get("id"):
                    existing_doc = created
                    active_chat_id = str(created["id"])
                    chat_title = str(created.get("title") or derived_title)
                else:
                    chat_title = derived_title

            # Build full conversation history from Open WebUI so context stays 100% synced
            prior_msgs = extract_messages_from_chat(existing_doc) if existing_doc else []
            llm_messages: list[dict[str, Any]] = []
            if system_context and system_context.strip():
                llm_messages.append({"role": "system", "content": system_context.strip()})
            for pm in prior_msgs[-20:]:
                llm_messages.append({"role": pm["role"], "content": pm["content"]})
            llm_messages.append({"role": "user", "content": user_text})

            comp_payload: dict[str, Any] = {
                "model": model,
                "messages": llm_messages,
                "stream": False,
            }
            if active_chat_id:
                comp_payload["chat_id"] = active_chat_id
            if files:
                comp_payload["files"] = files

            resp = await client.post(
                f"{self.base_url}/api/chat/completions",
                json=comp_payload,
                headers=self._headers(),
                timeout=300.0,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Open WebUI completion error (HTTP {resp.status_code}): {resp.text[:300]}")

            data = resp.json()
            reply = (
                (data.get("choices") or [{}])[0]
                .get("message", {})
                .get("content", "")
            ) or "(empty response)"

            # Persist turn back to Open WebUI chat document so sidebar always stays updated
            if active_chat_id:
                inner_chat = existing_doc.get("chat") if isinstance(existing_doc, dict) else {}
                updated_chat_obj = _append_turn_to_chat_obj(
                    inner_chat if isinstance(inner_chat, dict) else {},
                    user_text=user_text,
                    assistant_text=reply,
                    model=model,
                )
                updated_chat_obj["title"] = chat_title or updated_chat_obj.get("title") or "br.ai.n Chat"
                try:
                    await client.post(
                        f"{self.base_url}/api/v1/chats/{active_chat_id}",
                        json={"chat": updated_chat_obj},
                        headers=self._headers(),
                        timeout=15.0,
                    )
                except (httpx.HTTPError, OSError) as e:
                    logger.warning("Open WebUI chat persist warning: %s", e)

            return {
                "chat_id": active_chat_id,
                "title": chat_title,
                "model": model,
                "reply": reply,
                "image_urls": extract_image_urls(reply, self.base_url),
                "openwebui_url": f"{self.base_url}/c/{active_chat_id}" if active_chat_id else self.base_url,
            }
        finally:
            if owns:
                await client.aclose()

    async def download_image(self, image_url: str) -> tuple[bytes, str] | None:
        """Download an Open WebUI-hosted image (e.g. ComfyUI output) for forwarding to Telegram."""
        if not self.configured or not image_url:
            return None
        # Only attach Open WebUI Bearer token when fetching from our own Open WebUI host
        headers = self._headers() if image_url.startswith(self.base_url) else {}
        client, owns = self._get_client()
        try:
            resp = await client.get(image_url, headers=headers, timeout=30.0)
            if resp.status_code == 200 and resp.content:
                ctype = resp.headers.get("content-type", "image/png").split(";")[0].strip()
                return resp.content, ctype
            return None
        except (httpx.HTTPError, OSError):
            return None
        finally:
            if owns:
                await client.aclose()


openwebui_chat_bridge = OpenWebUIChatBridge()
