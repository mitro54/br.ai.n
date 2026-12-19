"""Open WebUI Chat Bridge HTTP routes (used by VS Code Project Chat & external clients)."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.hippocampus.openwebui_chats import (
    extract_messages_from_chat,
    openwebui_chat_bridge,
)
from cortex.hippocampus.workspace import (
    get_project_tree,
    get_symbol_skeleton,
    resolve_confined_path,
)
from cortex.prefrontal.config import get_config
from cortex.prefrontal.state import state as app_state

router = APIRouter()


@router.get("/owui/status")
async def control_owui_status():
    """Report whether Open WebUI Chat Bridge is configured (never exposes API key)."""
    return JSONResponse(content={
        "configured": openwebui_chat_bridge.configured,
        "openwebui_url": openwebui_chat_bridge.base_url,
    })


@router.get("/owui/chats")
async def control_owui_list_chats(limit: int = 15):
    """List recent Open WebUI sidebar chats (for Telegram & VS Code chat sync)."""
    if not openwebui_chat_bridge.configured:
        return JSONResponse(content={"configured": False, "openwebui_url": openwebui_chat_bridge.base_url, "chats": []})
    chats = await openwebui_chat_bridge.list_chats(limit=max(1, min(limit, 50)))
    return JSONResponse(content={"configured": True, "openwebui_url": openwebui_chat_bridge.base_url, "chats": chats})


@router.get("/owui/chats/{chat_id}")
async def control_owui_get_chat(chat_id: str):
    """Fetch ordered messages from a synced Open WebUI chat thread."""
    if not openwebui_chat_bridge.configured:
        return JSONResponse(status_code=400, content={"error": "Open WebUI bridge not configured."})
    doc = await openwebui_chat_bridge.get_chat(chat_id)
    if doc is None:
        return JSONResponse(status_code=404, content={"error": f"Chat '{chat_id}' not found."})
    return JSONResponse(content={
        "id": str(doc.get("id") or chat_id),
        "title": str(doc.get("title") or "Untitled Chat"),
        "messages": extract_messages_from_chat(doc),
        "openwebui_url": f"{openwebui_chat_bridge.base_url}/c/{chat_id}",
    })


@router.post("/owui/chat")
async def control_owui_send_chat(request: Request):
    """Send a project-aware chat message synced to Open WebUI (with direct local fallback if OWUI key unset)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    message = str(body.get("message") or "").strip()
    if not message:
        return JSONResponse(status_code=400, content={"error": "Field 'message' is required."})

    model = str(body.get("model") or "Bob").strip() or "Bob"
    chat_id = str(body.get("chat_id") or "").strip() or None
    title = str(body.get("title") or "").strip() or None
    workspace_path = str(body.get("workspace_path") or "").strip()
    active_file = str(body.get("active_file") or "").strip()
    prior_history = body.get("history") if isinstance(body.get("history"), list) else []

    system_context = ""
    if workspace_path:
        ws = Path(workspace_path).expanduser().resolve()
        if ws.is_dir():
            tree = get_project_tree(str(ws))[:3000]
            skeleton = get_symbol_skeleton(str(ws))[:3000]
            parts = [
                f"You are discussing local project `{ws.name}` (`{ws}`).",
                f"File tree:\n{tree}",
                f"Symbol skeleton:\n{skeleton}",
            ]
            if active_file:
                confined = resolve_confined_path(str(ws), active_file)
                if confined and Path(confined).is_file():
                    try:
                        snippet = Path(confined).read_text(encoding="utf-8", errors="replace")[:4000]
                        parts.append(f"Currently open file `{active_file}`:\n```\n{snippet}\n```")
                    except OSError:
                        pass
            system_context = "\n\n".join(parts)
            if not title:
                title = f"VS Code: {ws.name}"

    if openwebui_chat_bridge.configured:
        try:
            res = await openwebui_chat_bridge.send_message(
                message,
                model=model,
                chat_id=chat_id,
                title=title,
                system_context=system_context or None,
            )
            return JSONResponse(content={"synced_openwebui": True, **res})
        except RuntimeError as e:
            return JSONResponse(status_code=502, content={"error": str(e)})

    msgs: list[dict[str, object]] = []
    if system_context:
        msgs.append({"role": "system", "content": system_context})
    for h in prior_history[-16:]:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant"):
            msgs.append({"role": h["role"], "content": str(h.get("content") or "")})
    msgs.append({"role": "user", "content": message})

    cfg = get_config()
    local_url = f"http://127.0.0.1:{cfg.node.port}/v1/chat/completions"
    client = app_state.http_client
    owns = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
        owns = True
    try:
        resp = await client.post(local_url, json={"model": model, "messages": msgs, "stream": False}, timeout=300.0)
        if resp.status_code != 200:
            return JSONResponse(status_code=resp.status_code, content={"error": resp.text[:300]})
        data = resp.json()
        reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "") or "(empty response)"
        return JSONResponse(content={
            "synced_openwebui": False,
            "chat_id": chat_id or "",
            "title": title or "Local Chat",
            "model": model,
            "reply": reply,
            "image_urls": [],
            "openwebui_url": "",
        })
    except (httpx.HTTPError, OSError, ValueError) as e:
        return JSONResponse(status_code=502, content={"error": f"Chat request failed: {e}"})
    finally:
        if owns:
            await client.aclose()
