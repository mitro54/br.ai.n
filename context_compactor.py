"""
KV-Cache-Preserving Rolling Context Compactor for br.ai.n

Replaces hard server-side truncation with token-aware, turn-grouped compaction:
- Triggers when a conversation exceeds HIGH_WATERMARK (default 88% of ctx_size).
- Compacts oldest turns down to TARGET_WATERMARK (default 68% of ctx_size),
  preserving the system prompt and recent turns intact.
- Summarizes evicted turns using the already-loaded LLM (rolling any prior
  summary forward), with a deterministic fallback if summarization fails.
- Pins a compaction anchor per conversation session so subsequent turns produce
  a byte-identical prefix, keeping llama-server's KV prompt cache hot.
"""

import hashlib
import json
import logging
import re
from collections import OrderedDict

import httpx

logger = logging.getLogger("Bob-Compactor")

HIGH_WATERMARK_RATIO = 0.84
TARGET_WATERMARK_RATIO = 0.62
MIN_KEEP_TURNS = 2
MIN_KEEP_TOOL_STEPS = 2
MAX_CACHE_ENTRIES = 128
MAX_SUMMARY_INPUT_CHARS = 28000
SUMMARY_MARKER = "[COMPACTED CONVERSATION SUMMARY — Earlier turns were summarized to fit context]"

SUMMARY_SYSTEM_PROMPT = (
    "You are a concise technical context compactor. Summarize the evicted conversation turns "
    "so an assistant can seamlessly continue helping the user without losing critical state.\n"
    "Rules:\n"
    "- Preserve: user goals, technical decisions, exact file paths, symbol/function names, "
    "config values, constraints, bugs fixed, and unresolved issues.\n"
    "- Omit: greetings, filler, redundant code dumps, and dead-end retries.\n"
    "- If a prior summary is provided, merge it with the newly evicted turns into one cohesive summary.\n"
    "- Output plain Markdown bullet points under 400 words. Do not add conversational preamble."
)

# LRU cache: session_key -> {"anchor_index": int, "anchor_hash": str, "summary": str}
_compaction_cache: OrderedDict[str, dict] = OrderedDict()


def clear_compaction_cache() -> None:
    """Clear all cached compaction anchors (useful in tests or manual resets)."""
    _compaction_cache.clear()


def _content_to_text(content) -> str:
    """Flatten string or OpenAI multimodal list content into searchable text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif item.get("type") == "image_url":
                    parts.append("[image]")
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _estimate_message_tokens(msg: dict) -> int:
    """Conservative local token estimate (~3.5 chars/token + framing + image budget)."""
    content = msg.get("content")
    image_tokens = 0
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "image_url":
                image_tokens += 512
    text = _content_to_text(content)
    tool_calls = msg.get("tool_calls")
    thinking = msg.get("thinking") or msg.get("reasoning_content") or ""
    extra_chars = (len(json.dumps(tool_calls)) if tool_calls else 0) + len(str(thinking))
    return int((len(text) + extra_chars) / 3.5) + image_tokens + 12


def _estimate_tools_tokens_local(tools: list | None) -> int:
    """Estimate token overhead of OpenAI/Ollama tool schemas."""
    if not tools:
        return 0
    try:
        return int(len(json.dumps(tools)) / 3.5) + 32
    except (TypeError, ValueError):
        return int(len(str(tools)) / 3.5) + 32


def _estimate_messages_tokens_local(messages: list[dict], tools: list | None = None) -> int:
    """Estimate total tokens across a message list + tool schemas without network I/O."""
    return sum(_estimate_message_tokens(m) for m in messages) + _estimate_tools_tokens_local(tools)


async def estimate_tokens(
    messages: list[dict],
    target_config: dict | None = None,
    http_client: httpx.AsyncClient | None = None,
    tools: list | None = None,
) -> int:
    """
    Estimate token count for messages + tool schemas. Uses llama-server's /tokenize
    endpoint when available for exact counting, falling back to conservative heuristics.
    """
    if target_config and http_client and target_config.get("provider") == "llamacpp":
        base_url = target_config.get("base_url", "")
        if base_url:
            parts = []
            image_tokens = 0
            if tools:
                try:
                    parts.append(json.dumps(tools))
                except (TypeError, ValueError):
                    parts.append(str(tools))
            for m in messages:
                content = m.get("content")
                if isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and item.get("type") == "image_url":
                            image_tokens += 512
                role = m.get("role", "user")
                text = _content_to_text(content)
                thinking = m.get("thinking") or m.get("reasoning_content") or ""
                tool_calls = m.get("tool_calls")
                tc_str = f"\n{json.dumps(tool_calls)}" if tool_calls else ""
                th_str = f"\n{thinking}" if thinking else ""
                parts.append(f"<|{role}|>\n{text}{th_str}{tc_str}")
            joined = "\n".join(parts)
            try:
                resp = await http_client.post(
                    f"{base_url}/tokenize",
                    json={"content": joined, "add_special": True},
                    timeout=3.0,
                )
                if resp.status_code == 200:
                    tokens = resp.json().get("tokens")
                    if isinstance(tokens, list):
                        # Add small Jinja template formatting overhead per message
                        return len(tokens) + image_tokens + len(messages) * 6
            except (httpx.HTTPError, OSError, ValueError):
                pass
    return _estimate_messages_tokens_local(messages, tools=tools)


def _hash_message(msg: dict) -> str:
    """Stable content hash for an individual message."""
    role = str(msg.get("role", ""))
    text = _content_to_text(msg.get("content"))
    tool_calls = str(msg.get("tool_calls", ""))
    raw = f"{role}\0{text}\0{tool_calls}".encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:24]


def _split_leading_system(messages: list[dict]) -> tuple[list[dict], int]:
    """Return leading system messages and the index of the first non-system message."""
    idx = 0
    while idx < len(messages) and messages[idx].get("role") == "system":
        idx += 1
    return messages[:idx], idx


def _session_key(messages: list[dict]) -> str | None:
    """Compute a stable conversation key from system prompt + first non-system message."""
    leading_sys, start_idx = _split_leading_system(messages)
    if start_idx >= len(messages):
        return None
    sys_hash = hashlib.sha256(
        "\0".join(_content_to_text(m.get("content")) for m in leading_sys).encode("utf-8", errors="replace")
    ).hexdigest()[:16]
    first_hash = _hash_message(messages[start_idx])
    return f"{sys_hash}:{first_hash}"


def _group_into_turns(messages: list[dict], start_idx: int) -> list[tuple[int, int]]:
    """
    Partition messages[start_idx:] into atomic (start, end) turn ranges.
    A new turn begins at each `user` message so assistant replies and tool-call
    exchanges remain grouped with the prompt that triggered them.
    """
    if start_idx >= len(messages):
        return []
    turns: list[tuple[int, int]] = []
    turn_start = start_idx
    for i in range(start_idx + 1, len(messages)):
        if messages[i].get("role") == "user":
            turns.append((turn_start, i))
            turn_start = i
    turns.append((turn_start, len(messages)))
    return turns


def _build_compacted_messages(
    leading_sys: list[dict],
    summary: str,
    kept_tail: list[dict],
) -> list[dict]:
    """
    Attach the rolling summary into a single leading system message so Jinja
    templates that require `system` only at index 0 always remain valid.
    """
    summary_block = f"{SUMMARY_MARKER}\n{summary.strip()}\n---"
    if leading_sys:
        merged_base = "\n\n".join(_content_to_text(m.get("content")).strip() for m in leading_sys if _content_to_text(m.get("content")).strip())
        combined = f"{merged_base}\n\n---\n{summary_block}" if merged_base else summary_block
        sys_msg = {"role": "system", "content": combined}
    else:
        sys_msg = {"role": "system", "content": summary_block}
    return [sys_msg, *kept_tail]


def _group_into_tool_steps(messages: list[dict], start_idx: int) -> list[tuple[int, int]]:
    """
    Sub-split an oversized agentic turn into atomic (assistant + tool replies) steps
    so long tool-retry loops under a single user prompt can still be compacted cleanly
    without ever orphaning a `tool` message from its preceding `assistant` tool call.
    """
    if start_idx >= len(messages):
        return []
    steps: list[tuple[int, int]] = []
    i = start_idx
    while i < len(messages):
        step_start = i
        role = messages[i].get("role")
        i += 1
        if role == "assistant":
            # Attach all immediate `tool` responses to this assistant message
            while i < len(messages) and messages[i].get("role") == "tool":
                i += 1
        steps.append((step_start, i))
    return steps


def _deterministic_digest(prior_summary: str | None, dropped: list[dict]) -> str:
    """Fast, zero-LLM fallback digest of evicted turns."""
    lines: list[str] = []
    if prior_summary:
        lines.append(prior_summary.strip())
    for msg in dropped:
        role = msg.get("role", "unknown").upper()
        text = _content_to_text(msg.get("content")).strip()
        if not text and msg.get("tool_calls"):
            tc_names = [
                (tc.get("function") or {}).get("name", "tool")
                for tc in msg["tool_calls"]
                if isinstance(tc, dict)
            ]
            text = f"Called tools: {', '.join(tc_names)}"
        if not text:
            continue
        # Strip thinking blocks from assistant turns
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        if not text:
            continue
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        snippet = first_line[:220] + ("..." if len(first_line) > 220 else "")
        lines.append(f"- [{role}] {snippet}")
    digest = "\n".join(lines)
    if len(digest) > 3000:
        digest = "...[older digest trimmed]\n" + digest[-2950:]
    return digest or "- Earlier turns compacted."


def _format_dropped_for_summarizer(prior_summary: str | None, dropped: list[dict]) -> str:
    """Format prior summary + newly evicted messages within a safe char budget."""
    parts: list[str] = []
    if prior_summary:
        parts.append(f"## Existing Summary of Earlier Turns\n{prior_summary.strip()}")

    transcript_parts: list[str] = []
    for msg in dropped:
        role = msg.get("role", "unknown").upper()
        text = _content_to_text(msg.get("content")).strip()
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        if msg.get("tool_calls"):
            tc_summaries = []
            for tc in msg["tool_calls"]:
                if isinstance(tc, dict):
                    fn = tc.get("function") or {}
                    name = fn.get("name", "tool")
                    args_preview = str(fn.get("arguments", ""))[:300]
                    tc_summaries.append(f"{name}({args_preview})")
            tc_line = "Tool calls: " + "; ".join(tc_summaries)
            text = f"{text}\n{tc_line}".strip()
        if not text:
            continue
        if len(text) > 4000:
            text = text[:2000] + "\n...[truncated middle]...\n" + text[-1500:]
        transcript_parts.append(f"[{role}]\n{text}")

    transcript = "\n\n".join(transcript_parts)
    if len(transcript) > MAX_SUMMARY_INPUT_CHARS:
        half = MAX_SUMMARY_INPUT_CHARS // 2
        transcript = transcript[:half] + "\n\n...[middle turns elided]...\n\n" + transcript[-half:]

    parts.append(f"## Newly Evicted Turns\n{transcript}")
    return "\n\n".join(parts)


async def _summarize_evicted(
    prior_summary: str | None,
    dropped: list[dict],
    target_config: dict | None,
    http_client: httpx.AsyncClient | None,
) -> str:
    """Summarize evicted turns via the active LLM, falling back to deterministic digest."""
    if not target_config or not http_client:
        return _deterministic_digest(prior_summary, dropped)

    base_url = target_config.get("base_url", "")
    model = target_config.get("model", "")
    if not base_url or not model:
        return _deterministic_digest(prior_summary, dropped)

    user_content = _format_dropped_for_summarizer(prior_summary, dropped)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "stream": False,
        "temperature": 0.2,
        "max_tokens": 600,
    }

    try:
        resp = await http_client.post(
            f"{base_url}/v1/chat/completions",
            json=payload,
            timeout=45.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            raw = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
            # Strip <think>...</think> tags if reasoning model emitted them inline
            cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
            if cleaned:
                logger.info(f"[Compactor] Generated rolling summary ({len(cleaned)} chars) for {len(dropped)} evicted messages.")
                return cleaned
        logger.warning(f"[Compactor] Summarization HTTP {resp.status_code}; using fallback digest.")
    except (httpx.HTTPError, OSError, ValueError, KeyError) as e:
        logger.warning(f"[Compactor] Summarization failed ({e}); using fallback digest.")

    return _deterministic_digest(prior_summary, dropped)


def _store_cache(key: str, entry: dict) -> None:
    """Store compaction anchor in bounded LRU cache."""
    _compaction_cache[key] = entry
    _compaction_cache.move_to_end(key)
    while len(_compaction_cache) > MAX_CACHE_ENTRIES:
        _compaction_cache.popitem(last=False)


async def compact_messages(
    messages: list[dict],
    ctx_size: int,
    target_config: dict | None = None,
    http_client: httpx.AsyncClient | None = None,
    use_llm_summary: bool = True,
    high_ratio: float = HIGH_WATERMARK_RATIO,
    target_ratio: float = TARGET_WATERMARK_RATIO,
    min_keep_turns: int = MIN_KEEP_TURNS,
    tools: list | None = None,
) -> list[dict]:
    """
    Ensure `messages` + `tools` fits safely within `ctx_size` while preserving KV-cache
    prefix stability via cached compaction anchors and rolling summarization.
    Handles both multi-turn chats and single-user multi-step tool-retry loops.
    """
    if not messages or ctx_size <= 0:
        return messages

    leading_sys, sys_end = _split_leading_system(messages)
    if len(messages) - sys_end <= 2:
        return messages

    high_limit = max(512, int(ctx_size * high_ratio))
    target_limit = max(256, int(ctx_size * target_ratio))
    tools_tokens = _estimate_tools_tokens_local(tools)

    key = _session_key(messages)
    prior_summary: str | None = None
    active_start = sys_end
    pinned_prefix: list[dict] = []

    # 1. Check for a valid cached compaction anchor for this conversation
    if key and key in _compaction_cache:
        cached = _compaction_cache[key]
        anchor_idx = cached["anchor_index"]
        if sys_end < anchor_idx < len(messages) and _hash_message(messages[anchor_idx]) == cached["anchor_hash"]:
            _compaction_cache.move_to_end(key)
            prior_summary = cached["summary"]
            active_start = anchor_idx
            pinned_prefix = cached.get("pinned_prefix", [])
            candidate = _build_compacted_messages(leading_sys, prior_summary, [*pinned_prefix, *messages[active_start:]])
            active_tokens = await estimate_tokens(candidate, target_config, http_client, tools=tools)
            if active_tokens <= high_limit:
                return candidate
            logger.info(
                f"[Compactor] Cached view grew to ~{active_tokens} tokens (> {high_limit}); rolling summary forward."
            )
        else:
            # History was edited/branched; drop stale anchor
            _compaction_cache.pop(key, None)

    # 2. If no prior anchor, check whether the raw conversation even needs compaction
    if prior_summary is None:
        total_tokens = await estimate_tokens(messages, target_config, http_client, tools=tools)
        if total_tokens <= high_limit:
            return messages
        logger.info(
            f"[Compactor] Context ~{total_tokens} tokens exceeds {high_limit} ({int(high_ratio * 100)}% of {ctx_size}); compacting."
        )

    # 3. Group active turns; if a single user turn grew huge via tool retries, sub-split by tool steps
    turns = _group_into_turns(messages, active_start)
    sys_tokens = _estimate_messages_tokens_local(leading_sys) + tools_tokens + 700
    new_pinned_prefix = list(pinned_prefix)

    if len(turns) > min_keep_turns:
        units = turns
        keep_min = min_keep_turns
        unit_label = "turns"
    else:
        # Sub-split inside an oversized agentic tool loop, pinning the triggering user prompt
        step_start = active_start
        if not new_pinned_prefix and step_start < len(messages) and messages[step_start].get("role") == "user":
            new_pinned_prefix = [messages[step_start]]
            step_start += 1
        units = _group_into_tool_steps(messages, step_start)
        keep_min = MIN_KEEP_TOOL_STEPS
        unit_label = "tool steps"

    if len(units) <= keep_min:
        if prior_summary is not None:
            return _build_compacted_messages(leading_sys, prior_summary, [*pinned_prefix, *messages[active_start:]])
        return messages

    pinned_tokens = _estimate_messages_tokens_local(new_pinned_prefix)
    unit_tokens = [_estimate_messages_tokens_local(messages[s:e]) for s, e in units]
    remaining_tokens = sys_tokens + pinned_tokens + sum(unit_tokens)

    drop_count = 0
    max_droppable = len(units) - keep_min
    while drop_count < max_droppable and remaining_tokens > target_limit:
        remaining_tokens -= unit_tokens[drop_count]
        drop_count += 1

    # Always drop at least 1 unit when high_limit was exceeded and units are droppable
    if drop_count == 0 and max_droppable > 0:
        drop_count = 1

    if drop_count == 0:
        if prior_summary is not None:
            return _build_compacted_messages(leading_sys, prior_summary, [*pinned_prefix, *messages[active_start:]])
        return messages

    new_anchor_idx = units[drop_count][0]
    drop_start_idx = units[0][0]
    dropped = messages[drop_start_idx:new_anchor_idx]

    # 4. Generate rolling summary (LLM or deterministic fallback)
    if use_llm_summary:
        new_summary = await _summarize_evicted(prior_summary, dropped, target_config, http_client)
    else:
        new_summary = _deterministic_digest(prior_summary, dropped)

    # 5. Cache new anchor so subsequent turns keep exact prefix bytes (KV cache hit)
    if key:
        _store_cache(
            key,
            {
                "anchor_index": new_anchor_idx,
                "anchor_hash": _hash_message(messages[new_anchor_idx]),
                "summary": new_summary,
                "pinned_prefix": new_pinned_prefix,
            },
        )

    compacted = _build_compacted_messages(leading_sys, new_summary, [*new_pinned_prefix, *messages[new_anchor_idx:]])
    logger.info(
        f"[Compactor] Compacted {len(dropped)} messages ({drop_count} {unit_label}); kept {len(messages) - new_anchor_idx} messages (~{remaining_tokens} est. tokens)."
    )
    return compacted
