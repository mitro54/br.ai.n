import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

from starlette.requests import Request

import orchestrator


def _make_request(path: str, method: str = "GET", body: dict | None = None) -> Request:
    raw = json.dumps(body).encode() if body is not None else b""
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "scheme": "http",
            "server": ("localhost", 8000),
            "headers": [(b"content-type", b"application/json")],
        },
        receive=receive,
    )


async def test_list_models_and_resolution():
    # Mock Ollama /api/tags response
    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "models": [
            {"name": "qwen3.8:27b", "model": "qwen3.8:27b", "size": 17_000_000_000},
            {"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest", "size": 274_000_000},
            {"name": "qwen2.5:1.5b", "model": "qwen2.5:1.5b", "size": 986_000_000},
        ]
    }
    mock_client.get = AsyncMock(return_value=mock_resp)
    orchestrator.http_client = mock_client

    # Test /api/tags
    resp = await orchestrator.list_models(_make_request("/api/tags"))
    names = [m["name"] for m in json.loads(resp.body)["models"]]
    assert names[0] == "Bob"
    assert "Qwen4-35B (llama.cpp)" in names
    assert "Qwen4-35B Vision (llama.cpp)" in names
    assert "qwen3.8:27b" in names
    assert "nomic-embed-text:latest" not in names

    # Test /v1/models
    resp_oai = await orchestrator.list_models(_make_request("/v1/models"))
    ids = [m["id"] for m in json.loads(resp_oai.body)["data"]]
    assert ids == names

    # Test resolution (including :latest suffix normalization)
    assert orchestrator._is_bob_auto("Bob")
    assert orchestrator._is_bob_auto("bob:latest")
    assert not orchestrator._is_bob_auto("qwen3.8:27b")

    q4 = await orchestrator._resolve_dropdown_model("Qwen4-35B (llama.cpp):latest")
    assert q4["provider"] == "llamacpp"
    assert "--no-mmproj" in q4["args"]
    assert "--cache-type-k" in q4["args"] and "q8_0" in q4["args"]

    q4v = await orchestrator._resolve_dropdown_model("Qwen4-35B Vision (llama.cpp)")
    assert q4v["provider"] == "llamacpp"
    assert "--no-mmproj-offload" in q4v["args"]

    oll = await orchestrator._resolve_dropdown_model("qwen3.8:27b")
    assert oll["provider"] == "ollama"
    assert oll["model"] == "qwen3.8:27b"

    # Test /api/show for Vision preset
    show_resp = await orchestrator.show_model(
        _make_request("/api/show", method="POST", body={"name": "Qwen4-35B Vision (llama.cpp)"})
    )
    show_data = json.loads(show_resp.body)
    assert "vision" in show_data["capabilities"]
    assert show_data["model_info"]["llama.context_length"] == q4v["ctx_size"]

    print("test_list_models_and_resolution passed!")


async def test_stream_proxy_code_blocks_and_thinking():
    sse_lines = [
        'data: {"choices":[{"index":0,"delta":{"reasoning_content":"Thinking about x < 10","content":null},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{"content":"```python\\nif x < 10:\\n    print(\\"<ok>\\")\\n```"},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{"content":" Done < 5"},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":42,"total_tokens":142},"timings":{"prompt_n":100,"prompt_ms":25.0,"predicted_n":42,"predicted_ms":210.0}}',
        "data: [DONE]",
    ]

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for ln in sse_lines:
                yield ln

    mock_client = MagicMock()
    mock_client.stream = MagicMock(return_value=_FakeResp())
    orchestrator.http_client = mock_client

    lock = asyncio.Lock()
    await lock.acquire()
    chunks = []
    async for raw in orchestrator.stream_proxy(
        "http://localhost:8080/v1/chat/completions",
        {"model": "Qwen4-35B-A3B", "messages": [], "stream": True},
        lock,
        is_native=True,
        backend_is_ollama=False,
        response_model="Qwen4-35B (llama.cpp)",
        enable_scrubber=False,
    ):
        chunks.append(json.loads(raw.decode()))

    assert not lock.locked()
    assert all(c["model"] == "Qwen4-35B (llama.cpp)" for c in chunks)
    assert all(c["message"]["content"] is not None for c in chunks)
    assert sum(1 for c in chunks if c["done"]) == 1
    thinking = "".join(c["message"].get("thinking", "") for c in chunks)
    content = "".join(c["message"]["content"] for c in chunks)
    assert thinking == "Thinking about x < 10"
    assert content == '```python\nif x < 10:\n    print("<ok>")\n``` Done < 5'

    # Verify Ollama native timing metrics on the final done=True chunk
    done_chunk = chunks[-1]
    assert done_chunk["done"] is True
    assert done_chunk["prompt_eval_count"] == 100
    assert done_chunk["prompt_eval_duration"] == 25_000_000
    assert done_chunk["eval_count"] == 42
    assert done_chunk["eval_duration"] == 210_000_000
    assert done_chunk["total_duration"] == 235_000_000
    print("test_stream_proxy_code_blocks_and_thinking passed!")


async def test_stream_proxy_tool_calls_forwarding():
    sse_lines = [
        'data: {"choices":[{"index":0,"delta":{"content":"Building artifact..."},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"create_artifact","arguments":""}}]},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"content\\": \\"<html>hi</html>\\"}"}}]},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}',
        'data: {"choices":[],"timings":{"prompt_n":50,"prompt_ms":10.0,"predicted_n":20,"predicted_ms":100.0}}',
        "data: [DONE]",
    ]

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for ln in sse_lines:
                yield ln

    mock_client = MagicMock()
    mock_client.stream = MagicMock(return_value=_FakeResp())
    orchestrator.http_client = mock_client

    # Case 1: Client provided `tools` -> emit native Ollama tool_calls
    lock = asyncio.Lock()
    await lock.acquire()
    chunks_with_tools = []
    async for raw in orchestrator.stream_proxy(
        "http://localhost:8080/v1/chat/completions",
        {"model": "Qwen4-35B-A3B", "messages": [], "stream": True, "tools": [{"type": "function"}]},
        lock,
        is_native=True,
        backend_is_ollama=False,
        response_model="Qwen4-35B (llama.cpp)",
    ):
        chunks_with_tools.append(json.loads(raw.decode()))

    tc_chunks = [c for c in chunks_with_tools if c["message"].get("tool_calls")]
    assert len(tc_chunks) == 1
    assert tc_chunks[0]["message"]["tool_calls"][0]["function"]["name"] == "create_artifact"
    assert tc_chunks[0]["message"]["tool_calls"][0]["function"]["arguments"] == {"content": "<html>hi</html>"}
    assert chunks_with_tools[-1]["done"] is True
    assert chunks_with_tools[-1]["eval_count"] == 20

    # Case 2: Client did NOT provide `tools` -> render code visibly so output never vanishes
    lock2 = asyncio.Lock()
    await lock2.acquire()
    chunks_no_tools = []
    async for raw in orchestrator.stream_proxy(
        "http://localhost:8080/v1/chat/completions",
        {"model": "Qwen4-35B-A3B", "messages": [], "stream": True},
        lock2,
        is_native=True,
        backend_is_ollama=False,
        response_model="Qwen4-35B (llama.cpp)",
    ):
        chunks_no_tools.append(json.loads(raw.decode()))

    combined = "".join(c["message"]["content"] for c in chunks_no_tools)
    assert "```html\n<html>hi</html>\n```" in combined
    print("test_stream_proxy_tool_calls_forwarding passed!")


def test_adapt_body_normalizes_ollama_tool_history():
    ollama_body = {
        "model": "Qwen4-35B-A3B",
        "stream": True,
        "messages": [
            {"role": "user", "content": "Build it", "images": ["AAAA"]},
            {
                "role": "assistant",
                "content": "",
                "thinking": "planning...",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_abc",
                        "function": {"name": "manage_artifact", "arguments": {"method": "create"}},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_name": "manage_artifact",
                "content": {"error": "Operation 0: Field required"},
            },
        ],
    }
    adapted = orchestrator._adapt_body(ollama_body, {"provider": "llamacpp", "model": "Qwen4-35B-A3B"})
    msgs = adapted["messages"]

    # User images translated to OpenAI multimodal content
    assert isinstance(msgs[0]["content"], list)
    assert msgs[0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,AAAA")
    assert "images" not in msgs[0]

    # Assistant tool_calls have required type="function" and JSON-stringified arguments
    tc = msgs[1]["tool_calls"][0]
    assert tc["type"] == "function"
    assert tc["id"] == "call_abc"
    assert isinstance(tc["function"]["arguments"], str)
    assert json.loads(tc["function"]["arguments"]) == {"method": "create"}
    assert msgs[1]["reasoning_content"] == "planning..."

    # Tool reply has matching tool_call_id and string content
    assert msgs[2]["tool_call_id"] == "call_abc"
    assert msgs[2]["name"] == "manage_artifact"
    assert isinstance(msgs[2]["content"], str)
    assert "Field required" in msgs[2]["content"]
    print("test_adapt_body_normalizes_ollama_tool_history passed!")


async def test_image_tool_call_triggers_vram_unload():
    sse_lines = [
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_img","type":"function","function":{"name":"generate_image","arguments":"{\\"prompt\\": \\"a cat\\"}"}}]},"finish_reason":null}]}',
        'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}',
        "data: [DONE]",
    ]

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for ln in sse_lines:
                yield ln

    mock_client = MagicMock()
    mock_client.stream = MagicMock(return_value=_FakeResp())
    orchestrator.http_client = mock_client

    orig_unload = orchestrator.unload_all_llms_for_comfyui
    unload_mock = AsyncMock()
    orchestrator.unload_all_llms_for_comfyui = unload_mock
    try:
        lock = asyncio.Lock()
        await lock.acquire()
        chunks = []
        async for raw in orchestrator.stream_proxy(
            "http://localhost:8080/v1/chat/completions",
            {"model": "Qwen4-35B-A3B", "messages": [], "stream": True, "tools": [{"type": "function"}]},
            lock,
            is_native=True,
            backend_is_ollama=False,
            response_model="Qwen4-35B (llama.cpp)",
        ):
            chunks.append(json.loads(raw.decode()))
        assert unload_mock.await_count == 1
        assert any(c["message"].get("tool_calls") for c in chunks)
    finally:
        orchestrator.unload_all_llms_for_comfyui = orig_unload
    print("test_image_tool_call_triggers_vram_unload passed!")


async def test_llamacpp_startup_fails_fast_on_crash():
    import time
    from unittest.mock import patch

    fake_proc = MagicMock()
    fake_proc.poll.return_value = 1
    fake_proc.returncode = 1

    model_id = "/tmp/fake-oom-model.gguf"
    cfg = {
        "model": model_id,
        "provider": "llamacpp",
        "base_url": "http://localhost:18080",
        "ctx_size": 4096,
        "binary_path": "/usr/bin/false",
        "args": [],
    }

    start = time.monotonic()
    with patch.object(orchestrator.subprocess, "Popen", return_value=fake_proc):
        try:
            await orchestrator._start_llamacpp_server(cfg)
            raise AssertionError("Expected RuntimeError when llama-server crashes on startup")
        except RuntimeError as e:
            assert "code 1" in str(e)
    elapsed = time.monotonic() - start
    assert elapsed < 2.0, f"Expected fail-fast startup error, took {elapsed:.2f}s"
    assert model_id not in orchestrator._managed_processes
    orchestrator._llamacpp_startup_errors.pop(model_id, None)
    orchestrator._llamacpp_ready_events.pop(model_id, None)
    orchestrator._llamacpp_locks.pop(model_id, None)
    print("test_llamacpp_startup_fails_fast_on_crash passed!")


async def main():
    await test_list_models_and_resolution()
    await test_stream_proxy_code_blocks_and_thinking()
    await test_stream_proxy_tool_calls_forwarding()
    test_adapt_body_normalizes_ollama_tool_history()
    await test_image_tool_call_triggers_vram_unload()
    await test_llamacpp_startup_fails_fast_on_crash()


if __name__ == "__main__":
    asyncio.run(main())
