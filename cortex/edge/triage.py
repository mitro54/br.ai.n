"""Fast request pre-classification, local Pi LLM triage, and chat response formatters."""

from __future__ import annotations

import json
import re
import time

from fastapi.responses import JSONResponse, StreamingResponse

from cortex.edge import state as edge_state

logger = edge_state.logger


def _extract_message_text(content) -> str:
    """Safely extract plain text from str, None, or OpenAI multimodal content lists."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _is_bob_auto(model_name: str) -> bool:
    """True when the request targets Bob's auto-routed persona rather than a specific Desktop model."""
    normalized = (model_name or "").strip().lower()
    return normalized in ("", "bob", "bob:latest")


def _parse_explicit_paid_model(model_name: str) -> tuple[str | None, str | None]:
    """Parse explicit paid model names like `Paid (anthropic: claude-sonnet-4-6)` or `paid:openai:gpt-4o`."""
    raw = (model_name or "").strip()
    m = re.match(r"^paid\s*\(\s*([a-z0-9_-]+)\s*:\s*([^)]+)\s*\)$", raw, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip().lower(), m.group(2).strip()
    m2 = re.match(r"^paid:([a-z0-9_-]+):(.+)$", raw, flags=re.IGNORECASE)
    if m2:
        return m2.group(1).strip().lower(), m2.group(2).strip()
    return None, None


async def analyze_request(messages: list) -> dict:
    """Lightweight triage using the local Qwen 2.5 1.5B model on the Pi."""
    recent_msgs = [m for m in messages if m.get("role") == "user"][-2:]
    context_text = "\n".join(_extract_message_text(m.get("content")) for m in recent_msgs)

    system_msg = (
        "You are the Triage AI for a workspace. Read the user's prompt and evaluate it. "
        "The 'Expert' AI is incredibly busy and expensive. You must only call the Expert if "
        "the complexity is above 6 (e.g., coding, deep logic, advanced math). "
        "Complexity 1-4: Small talk, greetings, simple facts. "
        "Complexity 5-10: Deep logic, advanced math, structural coding. "
        "Guess if the user will need follow-up questions to solve this task (true/false). "
        "Also determine if this is a 'coding' task. "
        'Respond ONLY in pure JSON format: {"complexity": <int>, "expect_followups": <bool>, "is_coding": <bool>}'
    )

    payload = {
        "model": edge_state.ROUTER_MODEL,
        "format": "json",
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": context_text[:1000]},
        ],
        "stream": False,
        "keep_alive": "5m",
        "options": {"temperature": 0.0, "num_ctx": 2048},
    }

    try:
        resp = await edge_state.http_client.post(
            f"{edge_state.ROUTER_OLLAMA_URL}/api/chat", json=payload, timeout=15.0
        )
        if resp.status_code == 200:
            content = resp.json().get("message", {}).get("content", "{}")
            data = json.loads(content)
            return {
                "complexity": int(data.get("complexity", 1)),
                "followups": bool(data.get("expect_followups", False)),
                "is_coding": bool(data.get("is_coding", False)),
            }
    except Exception as e:  # noqa: BLE001
        logger.warning("Triage error: %s", e)

    return {"complexity": 1, "followups": False, "is_coding": False}


def _classify_request(messages: list) -> str:
    """Fast pre-classification running BEFORE LLM-based triage."""
    if not messages:
        return "local"

    last_msg = messages[-1]
    last_content = _extract_message_text(last_msg.get("content")).lower()
    role = last_msg.get("role", "")

    if role == "tool":
        return "desktop"

    desktop_commands = [
        "!build", "!move", "!lock", "!unlock", "!stop", "!status",
        "!logs", "!clone", "!doctor", "!expert", "!code", "!general",
        "!screen", "!gui", "!shutdown", "!scan", "!paid", "!escalate", "!routing", "!kb",
        "!projects", "!plan", "!approve", "!pause", "!resume", "!redirect", "!promote", "!inspect",
        "hey expert", "hey code",
    ]
    if any(cmd in last_content for cmd in desktop_commands):
        return "desktop"

    for m in messages:
        if m.get("role") == "system":
            sys_content = _extract_message_text(m.get("content")).lower()
            if any(kw in sys_content for kw in ["you are cline", "distillation", "architect", "engineer"]):
                return "desktop"

    if "@" in last_content and role == "user" and re.search(r"@[a-zA-Z0-9_\-./\\]+\.[a-zA-Z0-9]+", last_content):
        return "desktop"

    image_triggers = [
        "generate an image", "create an image", "create a picture",
        "draw a", "make an image", "flux", "comfyui",
    ]
    if role == "user" and any(kw in last_content for kw in image_triggers):
        return "desktop"

    bg_keywords = [
        "suggest 3-5", "generate a title", "generate a short title",
        "summarize", "short label", "tags",
    ]
    if any(kw in last_content for kw in bg_keywords):
        return "background"

    if any(kw in last_content for kw in ["!bob", "hey bob"]):
        return "local"

    return "triage_needed"


def _silent_response(is_native: bool, text: str = ""):
    """Return an empty assistant response to silently terminate an interaction."""
    if is_native:
        return JSONResponse(
            content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True}
        )
    return JSONResponse(
        content={
            "id": "chatcmpl-Bob",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "Bob",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        }
    )


def _command_response(text: str, is_streaming: bool = False, is_native: bool = False):
    """Return a formatted response for command/status messages."""
    if not is_streaming:
        if is_native:
            return JSONResponse(
                content={"model": "Bob", "message": {"role": "assistant", "content": text}, "done": True}
            )
        return JSONResponse(
            content={
                "id": "chatcmpl-Bob",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": "Bob",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        )

    async def _generator():
        if is_native:
            yield f"{json.dumps({'model': 'Bob', 'message': {'role': 'assistant', 'content': text}, 'done': False})}\n".encode()
            yield f"{json.dumps({'model': 'Bob', 'done': True})}\n".encode()
        else:
            chunk = {
                "id": "chatcmpl-Bob",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": "Bob",
                "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    return StreamingResponse(
        _generator(),
        media_type="application/x-ndjson" if is_native else "text/event-stream",
    )


def _error_chunk(msg: str, is_native: bool) -> bytes:
    """Generate a single error chunk in the appropriate streaming format."""
    if is_native:
        return f'{json.dumps({"model": "Bob", "message": {"role": "assistant", "content": f"⚠️ {msg}"}, "done": True})}\n'.encode()
    chunk = {
        "id": "chatcmpl-Bob",
        "object": "chat.completion.chunk",
        "model": "Bob",
        "choices": [{"index": 0, "delta": {"content": f"⚠️ {msg}"}, "finish_reason": "stop"}],
    }
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
