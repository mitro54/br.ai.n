"""Lightweight request triage using the local Router model."""

from __future__ import annotations

import json
import logging

from cortex.prefrontal.state import state
from cortex.synapses.llamacpp import provider_load
from cortex.synapses.registry import (
    ROUTER_MODEL,
    get_base_url,
    is_ollama_provider,
    resolve_config,
)

logger = logging.getLogger("Bob-Orchestrator")


async def analyze_request(messages: list) -> dict:
    """Perform request triage using the Router model to determine task complexity."""
    recent_msgs = [m for m in messages if m.get("role") == "user"][-2:]
    context_text = "\n".join([m.get("content", "") for m in recent_msgs])

    system_msg = (
        "You are the Triage AI for a workspace. Read the user's prompt and evaluate it. "
        "The 'Expert' AI is incredibly busy and expensive. You must only call the Expert if "
        "the complexity is above 6 (e.g., coding, deep logic, advanced math). "
        "Complexity 1-4: Small talk, greetings, simple facts. "
        "Complexity 5-10: Deep logic, advanced math, structural coding. "
        "Guess if the user will need follow-up questions to solve this task (true/false). "
        "Also determine if this is a 'coding' task (True if involves writing code, debugging, or technical WebDev logic). "
        "and if it requires a tool (True if it needs web search). "
        'Respond ONLY in pure JSON format: {"complexity": <int>, "expect_followups": <bool>, "requires_tool": <bool>, "is_coding": <bool>}'
    )

    router_config = resolve_config(ROUTER_MODEL)

    if is_ollama_provider(router_config):
        payload = {
            "model": ROUTER_MODEL,
            "format": "json",
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": context_text[:1000]},
            ],
            "stream": False,
            "keep_alive": 0,
            "options": {"temperature": 0.0, "num_ctx": 2048},
        }
        url = f"{get_base_url(router_config)}/api/chat"
    else:
        payload = {
            "model": ROUTER_MODEL,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": context_text[:1000]},
            ],
            "stream": False,
            "temperature": 0.0,
        }
        url = f"{get_base_url(router_config)}/v1/chat/completions"

    try:
        await provider_load(router_config)
        if state.http_client is not None:
            resp = await state.http_client.post(url, json=payload, timeout=10.0)
            if resp.status_code == 200:
                resp_data = resp.json()
                if is_ollama_provider(router_config):
                    content = resp_data.get("message", {}).get("content", "{}")
                else:
                    content = resp_data.get("choices", [{}])[0].get("message", {}).get("content", "{}")
                data = json.loads(content)
                return {
                    "complexity": int(data.get("complexity", 1)),
                    "followups": bool(data.get("expect_followups", False)),
                    "requires_tool": bool(data.get("requires_tool", False)),
                    "is_coding": bool(data.get("is_coding", False)),
                }
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Router network/parsing error: {e}")

    return {"complexity": 1, "followups": False, "requires_tool": False, "is_coding": False}
