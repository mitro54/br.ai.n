import asyncio
from unittest.mock import AsyncMock, MagicMock

import context_compactor as cc


def _make_conversation(num_turns: int, chars_per_msg: int = 800) -> list[dict]:
    msgs = [{"role": "system", "content": "You are Bob, the orchestrator."}]
    for i in range(num_turns):
        msgs.append({"role": "user", "content": f"Turn {i} user request: " + ("a" * chars_per_msg)})
        msgs.append({"role": "assistant", "content": f"Turn {i} assistant reply: " + ("b" * chars_per_msg)})
    return msgs


async def test_no_compaction_under_watermark():
    cc.clear_compaction_cache()
    msgs = _make_conversation(3, chars_per_msg=100)
    result = await cc.compact_messages(msgs, ctx_size=8192, use_llm_summary=False)
    assert result == msgs
    print("test_no_compaction_under_watermark passed!")


async def test_compaction_and_kv_cache_prefix_stability():
    cc.clear_compaction_cache()
    msgs = _make_conversation(10, chars_per_msg=600)

    # Mock LLM summarizer
    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "<think>internal</think>- Summary of turns 0..6"}}]
    }
    mock_client.post = AsyncMock(return_value=mock_resp)
    cfg = {"model": "qwen4", "provider": "ollama", "base_url": "http://localhost:11434"}

    # Trigger initial compaction with a small ctx_size so 10 turns exceed 88%
    compacted_1 = await cc.compact_messages(msgs, ctx_size=2600, target_config=cfg, http_client=mock_client)
    assert mock_client.post.await_count == 1
    assert compacted_1[0]["role"] == "system"
    assert "You are Bob, the orchestrator." in compacted_1[0]["content"]
    assert "- Summary of turns 0..6" in compacted_1[0]["content"]
    assert "<think>" not in compacted_1[0]["content"]
    # Only one leading system message (Jinja template safe)
    assert sum(1 for m in compacted_1 if m["role"] == "system") == 1
    assert len(compacted_1) < len(msgs)

    # Follow-up turn arrives with FULL history + 1 new short user message
    msgs_followup = msgs + [{"role": "user", "content": "Short follow-up question"}]
    compacted_2 = await cc.compact_messages(msgs_followup, ctx_size=2600, target_config=cfg, http_client=mock_client)
    # MUST reuse cached summary without calling LLM again (preserves KV cache!)
    assert mock_client.post.await_count == 1
    assert compacted_2[0]["content"] == compacted_1[0]["content"]
    assert compacted_2[:-1] == compacted_1
    assert compacted_2[-1]["content"] == "Short follow-up question"
    print("test_compaction_and_kv_cache_prefix_stability passed!")


async def test_rolling_compaction_and_fallback():
    cc.clear_compaction_cache()
    msgs = _make_conversation(10, chars_per_msg=600)

    # First compaction uses deterministic fallback (simulating LLM error)
    mock_client = MagicMock()
    mock_client.post = AsyncMock(side_effect=OSError("connection refused"))
    cfg = {"model": "qwen4", "provider": "ollama", "base_url": "http://localhost:11434"}

    compacted_1 = await cc.compact_messages(msgs, ctx_size=2600, target_config=cfg, http_client=mock_client)
    assert cc.SUMMARY_MARKER in compacted_1[0]["content"]
    assert "Turn 5 user request" in compacted_1[0]["content"]

    # Add several heavy turns so the cached view exceeds 88% again -> triggers rolling compaction
    for i in range(10, 16):
        msgs.append({"role": "user", "content": f"Turn {i} user request: " + ("c" * 600)})
        msgs.append({"role": "assistant", "content": f"Turn {i} assistant reply: " + ("d" * 600)})

    compacted_2 = await cc.compact_messages(msgs, ctx_size=2600, target_config=cfg, http_client=mock_client)
    assert len(compacted_2) < len(msgs)
    assert "Turn 15 assistant reply" in compacted_2[-1]["content"]
    assert "Turn 10 user request" in compacted_2[0]["content"]
    print("test_rolling_compaction_and_fallback passed!")


async def test_turn_grouping_preserves_tool_pairs():
    cc.clear_compaction_cache()
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u0 " + ("x" * 1200)},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "read"}}]},
        {"role": "tool", "content": "file data " + ("y" * 1200)},
        {"role": "assistant", "content": "a0 " + ("z" * 1200)},
        {"role": "user", "content": "u1 " + ("x" * 400)},
        {"role": "assistant", "content": "a1 " + ("z" * 400)},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]
    compacted = await cc.compact_messages(msgs, ctx_size=1400, use_llm_summary=False)
    # First kept non-system message must be a user message, never an orphaned tool message
    assert compacted[1]["role"] == "user"
    assert compacted[1]["content"].startswith("u1")
    print("test_turn_grouping_preserves_tool_pairs passed!")


async def test_single_user_turn_tool_retry_loop_compaction():
    cc.clear_compaction_cache()
    # Reproduces a 1-user-message agentic retry loop (like repeated manage_artifact retries)
    msgs = [
        {"role": "system", "content": "You are Bob."},
        {"role": "user", "content": "Build a compiler artifact."},
    ]
    for i in range(6):
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"call_{i}", "type": "function", "function": {"name": "manage_artifact", "arguments": "{" + ("x" * 1200) + "}"}}
            ],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"call_{i}",
            "name": "manage_artifact",
            "content": f"Error attempt {i}: Operation 0: Field required",
        })

    dummy_tools = [{"type": "function", "function": {"name": "manage_artifact", "description": "d" * 600}}]
    compacted = await cc.compact_messages(msgs, ctx_size=2400, use_llm_summary=False, tools=dummy_tools)
    assert len(compacted) < len(msgs)
    # Triggering user message stays pinned right after system+summary
    assert compacted[0]["role"] == "system"
    assert cc.SUMMARY_MARKER in compacted[0]["content"]
    assert compacted[1]["role"] == "user"
    assert compacted[1]["content"] == "Build a compiler artifact."
    # First kept tool step after user prompt must start with assistant (never an orphaned tool message)
    assert compacted[2]["role"] == "assistant"
    # Most recent tool error is preserved intact
    assert compacted[-1]["role"] == "tool"
    assert "Error attempt 5" in compacted[-1]["content"]
    print("test_single_user_turn_tool_retry_loop_compaction passed!")


async def main():
    await test_no_compaction_under_watermark()
    await test_compaction_and_kv_cache_prefix_stability()
    await test_rolling_compaction_and_fallback()
    await test_turn_grouping_preserves_tool_pairs()
    await test_single_user_turn_tool_retry_loop_compaction()


if __name__ == "__main__":
    asyncio.run(main())
