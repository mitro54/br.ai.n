import asyncio
import json
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock

from starlette.requests import Request

import router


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
            "server": ("localhost", 8001),
            "headers": [(b"content-type", b"application/json")],
        },
        receive=receive,
    )


def test_classify_doctor_and_tool_roles():
    assert router._classify_request([{"role": "user", "content": "!doctor"}]) == "desktop"
    assert router._classify_request([{"role": "tool", "content": '{"ok": true}'}]) == "desktop"
    assert router._classify_request([{"role": "user", "content": "hey bob"}]) == "local"
    assert router._is_bob_auto("Bob")
    assert router._is_bob_auto("bob:latest")
    assert not router._is_bob_auto("Qwen4-35B (llama.cpp)")
    print("test_classify_doctor_and_tool_roles passed!")


async def test_models_proxy_and_offline_cache():
    with tempfile.TemporaryDirectory() as tmpdir:
        cache_file = os.path.join(tmpdir, "cache.json")
        orig_cache = router.MODELS_CACHE_PATH
        router.MODELS_CACHE_PATH = cache_file
        try:
            desktop_models = [
                {"name": "Bob", "model": "Bob"},
                {"name": "Qwen4-35B (llama.cpp)", "model": "Qwen4-35B (llama.cpp)"},
                {"name": "qwen3.8:27b", "model": "qwen3.8:27b"},
            ]
            mock_client = MagicMock()
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {"models": desktop_models}
            mock_client.get = AsyncMock(return_value=mock_resp)
            router.http_client = mock_client

            # Desktop online: proxies list and writes cache
            resp_online = await router.list_models(_make_request("/api/tags"))
            names_online = [m["name"] for m in json.loads(resp_online.body)["models"]]
            assert names_online == ["Bob", "Qwen4-35B (llama.cpp)", "qwen3.8:27b"]
            assert os.path.isfile(cache_file)

            # Desktop asleep/offline: falls back to cached list!
            mock_client.get = AsyncMock(side_effect=OSError("host unreachable"))
            resp_offline = await router.list_models(_make_request("/v1/models"))
            ids_offline = [m["id"] for m in json.loads(resp_offline.body)["data"]]
            assert ids_offline == ["Bob", "Qwen4-35B (llama.cpp)", "qwen3.8:27b"]
        finally:
            router.MODELS_CACHE_PATH = orig_cache
    print("test_models_proxy_and_offline_cache passed!")


async def test_explicit_dropdown_model_routes_to_desktop():
    orig_forward = router._forward_to_desktop
    orig_local = router._handle_locally
    forward_mock = AsyncMock(return_value="DESKTOP_OK")
    local_mock = AsyncMock(return_value="LOCAL_OK")
    router._forward_to_desktop = forward_mock
    router._handle_locally = local_mock
    try:
        req = _make_request(
            "/api/chat",
            method="POST",
            body={
                "model": "Qwen4-35B (llama.cpp)",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
            },
        )
        res = await router.route_request(req)
        assert res == "DESKTOP_OK"
        assert forward_mock.await_count == 1
        assert local_mock.await_count == 0
    finally:
        router._forward_to_desktop = orig_forward
        router._handle_locally = orig_local
    print("test_explicit_dropdown_model_routes_to_desktop passed!")


async def main():
    test_classify_doctor_and_tool_roles()
    await test_models_proxy_and_offline_cache()
    await test_explicit_dropdown_model_routes_to_desktop()


if __name__ == "__main__":
    asyncio.run(main())
