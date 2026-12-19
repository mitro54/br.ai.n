"""Phase 5 tests: Telegram bot auth/chat/build-alerts, PATCH /config guard, Dashboard & VS Code build."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from starlette.requests import Request

import orchestrator
from cortex.cerebellum import projects
from cortex.hippocampus.openwebui_chats import OpenWebUIChatBridge
from cortex.nerves.control import control_patch_config
from cortex.nerves.telegram_bot import BrainTelegramBot, parse_allowed_ids
from cortex.prefrontal.app import create_app
from cortex.prefrontal.config import BrainConfig, invalidate_config_cache, save_config


def _make_request(path: str, method: str = "PATCH", body: dict | None = None) -> Request:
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


async def test_telegram_bot_auth_chat_and_notifications():
    assert parse_allowed_ids("12345, -67890, invalid") == {12345, -67890}

    # Fail-closed when allowed list is empty
    empty_bot = BrainTelegramBot(token="fake", allowed_user_ids=set())
    assert empty_bot.is_authorized(12345, 12345) is False

    mock_client = MagicMock()
    status_resp = MagicMock(status_code=200)
    status_resp.json.return_value = {
        "node": "router",
        "desktop_status": "online_idle",
        "busy": False,
        "desktop": {
            "gpu": {"name": "RTX 4090", "vram_used_mb": 1200, "vram_total_mb": 24564, "temperature_c": 38},
            "gui": {"mode": "headless"},
        },
    }
    chat_resp = MagicMock(status_code=200)
    chat_resp.json.return_value = {
        "choices": [{"message": {"content": "Hello from Bob!"}}],
    }

    async def fake_get(url, **kwargs):
        if "/projects" in url:
            r = MagicMock(status_code=200)
            r.json.return_value = {"projects": current_projects}
            return r
        if "/v1/models" in url:
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "data": [
                    {"id": "Bob"},
                    {"id": "Qwen4-35B (llama.cpp)"},
                    {"id": "Paid: openrouter/anthropic/claude-sonnet-4"},
                ]
            }
            return r
        return status_resp

    current_projects = [{"name": "demo", "lifecycle": "running", "steps_completed": 0, "steps_total": 3}]
    mock_client.get = AsyncMock(side_effect=fake_get)
    mock_client.post = AsyncMock(return_value=chat_resp)

    bot = BrainTelegramBot(
        token="123456:fake",
        allowed_user_ids={999},
        brain_api_url="http://localhost:8001",
        http_client=mock_client,
        owui_bridge=OpenWebUIChatBridge(base_url="http://localhost:3000", api_key="", http_client=mock_client),
    )

    # Unauthorized rejected
    unauth = await bot.handle_text(111, 111, "/status")
    assert "Unauthorized" in unauth

    # Authorized /status
    st_msg = await bot.handle_text(999, 999, "/status")
    assert "RTX 4090" in st_msg and "headless" in st_msg

    # Authorized slash command forwarded as `!screen on`
    await bot.handle_text(999, 999, "/screen on")
    sent_payload = mock_client.post.call_args.kwargs["json"]
    assert sent_payload["messages"][-1]["content"] == "!screen on"
    assert sent_payload["model"] == "Bob"

    # Switch Telegram chat model directly to Qwen4 or a Paid model (just like Open WebUI)
    models_msg = await bot.handle_text(999, 999, "/models")
    assert "Qwen4-35B (llama.cpp)" in models_msg and "Paid: openrouter" in models_msg
    sw_msg = await bot.handle_text(999, 999, "/model 2")
    assert "Qwen4-35B (llama.cpp)" in sw_msg
    await bot.handle_text(999, 999, "Hello Qwen4 directly")
    assert mock_client.post.call_args.kwargs["json"]["model"] == "Qwen4-35B (llama.cpp)"

    sw_paid = await bot.handle_text(999, 999, "/model openrouter")
    assert "Paid: openrouter/anthropic/claude-sonnet-4" in sw_paid
    await bot.handle_text(999, 999, "Use paid model now")
    assert mock_client.post.call_args.kwargs["json"]["model"] == "Paid: openrouter/anthropic/claude-sonnet-4"

    # Build lifecycle transition pushes proactive Telegram notification
    first_alerts = await bot.check_build_notifications()
    assert first_alerts == []  # baseline snapshot
    current_projects[0] = {"name": "demo", "lifecycle": "checkpoint_paused", "steps_completed": 1, "steps_total": 3}
    second_alerts = await bot.check_build_notifications()
    assert len(second_alerts) == 1
    assert "checkpoint_paused" in second_alerts[0] and "/resume demo" in second_alerts[0]
    print("test_telegram_bot_auth_chat_and_notifications passed!")


async def test_patch_config_and_secret_rejection():
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "brain.toml"
        save_config(BrainConfig(), config_path=cfg_path)

        orig = os.environ.get("BRAIN_CONFIG_PATH")
        os.environ["BRAIN_CONFIG_PATH"] = str(cfg_path)
        invalidate_config_cache()
        try:
            # Valid paths + hardware update succeeds
            ok_req = _make_request(
                "/api/v1/control/config",
                body={"paths": {"projects_dir": "./my_projects"}, "hardware": {"expert_ctx": 131072}},
            )
            ok_resp = await control_patch_config(ok_req)
            assert ok_resp.status_code == 200
            data = json.loads(ok_resp.body)
            assert data["paths"]["projects_dir"] == "./my_projects"
            assert data["hardware"]["expert_ctx"] == 131072

            # Raw secret inside PATCH body is rejected with 400
            bad_req = _make_request(
                "/api/v1/control/config",
                body={"paths": {"projects_dir": "sk-1234567890abcdef1234567890"}},
            )
            bad_resp = await control_patch_config(bad_req)
            assert bad_resp.status_code == 400
        finally:
            if orig is None:
                os.environ.pop("BRAIN_CONFIG_PATH", None)
            else:
                os.environ["BRAIN_CONFIG_PATH"] = orig
            invalidate_config_cache()
    print("test_patch_config_and_secret_rejection passed!")


def test_dashboard_and_vscode_artifacts_exist():
    repo_root = Path(__file__).resolve().parents[1]
    # Source manifests & entrypoints must always exist (even in Python-only CI containers)
    assert (repo_root / "dashboard" / "package.json").is_file()
    assert (repo_root / "dashboard" / "src" / "App.tsx").is_file()
    assert (repo_root / "vscode-extension" / "package.json").is_file()
    assert (repo_root / "vscode-extension" / "src" / "extension.ts").is_file()

    # When compiled locally, verify /dashboard static mount is active on FastAPI app
    if (repo_root / "dashboard" / "dist" / "index.html").is_file():
        fresh_app = create_app()
        mount_paths = [getattr(r, "path", "") for r in fresh_app.routes]
        assert "/dashboard" in mount_paths
    assert "/api/v1/control/config" in orchestrator.app.openapi()["paths"]
    print("test_dashboard_and_vscode_artifacts_exist passed!")


async def test_openwebui_chat_bridge_and_telegram_sync():
    stored_chats: dict[str, dict] = {}
    sent_photos: list[bytes] = []

    async def fake_get(url, **kwargs):
        if url.endswith("/api/v1/chats"):
            r = MagicMock(status_code=200)
            r.json.return_value = [
                {"id": cid, "title": doc["title"], "updated_at": 100}
                for cid, doc in stored_chats.items()
            ]
            return r
        if "/api/v1/chats/" in url:
            cid = url.rsplit("/", 1)[-1]
            doc = stored_chats.get(cid)
            r = MagicMock(status_code=200 if doc else 404)
            r.json.return_value = doc or {}
            return r
        if url.endswith("/api/v1/files/img1/content"):
            r = MagicMock(status_code=200, content=b"\x89PNGfake", headers={"content-type": "image/png"})
            return r
        return MagicMock(status_code=404)

    async def fake_post(url, **kwargs):
        if url.endswith("/api/v1/chats/new"):
            body = kwargs["json"]["chat"]
            cid = "owui-chat-1"
            stored_chats[cid] = {"id": cid, "title": body["title"], "chat": body}
            r = MagicMock(status_code=200)
            r.json.return_value = stored_chats[cid]
            return r
        if "/api/v1/chats/" in url:
            cid = url.rsplit("/", 1)[-1]
            stored_chats[cid]["chat"] = kwargs["json"]["chat"]
            r = MagicMock(status_code=200)
            r.json.return_value = stored_chats[cid]
            return r
        if url.endswith("/api/chat/completions"):
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "choices": [{"message": {"content": "Here is your image:\n![cat](/api/v1/files/img1/content)"}}]
            }
            return r
        if "/sendPhoto" in url:
            sent_photos.append(kwargs["files"]["photo"][1])
            return MagicMock(status_code=200)
        return MagicMock(status_code=200, json=dict)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=fake_get)
    mock_client.post = AsyncMock(side_effect=fake_post)

    bridge = OpenWebUIChatBridge(
        base_url="http://localhost:3000",
        api_key="sk-owui-test-key",
        http_client=mock_client,
    )
    bot = BrainTelegramBot(
        token="123456:fake",
        allowed_user_ids={777},
        brain_api_url="http://localhost:8001",
        http_client=mock_client,
        owui_bridge=bridge,
    )

    reply = await bot.handle_text(777, 777, "Draw a cat using ComfyUI")
    assert "Here is your image" in reply
    assert "owui-chat-1" in stored_chats
    assert len(stored_chats["owui-chat-1"]["chat"]["messages"]) == 2
    assert len(sent_photos) == 1

    chats_out = await bot.handle_text(777, 777, "/chats")
    assert "Telegram: Draw a cat" in chats_out

    owui_out = await bot.handle_text(777, 777, "/owui")
    assert "ACTIVE" in owui_out and "owui-chat-1" in owui_out
    print("test_openwebui_chat_bridge_and_telegram_sync passed!")


def test_adopt_external_git_workspace():
    with tempfile.TemporaryDirectory() as tmpdir:
        projects_root = Path(tmpdir) / "managed_projects"
        ext_repo = Path(tmpdir) / "my-random-git-repo"
        (ext_repo / "src").mkdir(parents=True)
        (ext_repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (ext_repo / "README.md").write_text("# Demo\n", encoding="utf-8")

        st = projects.adopt_workspace_project(ext_repo, projects_dir=projects_root)
        assert st.project_name == "my-random-git-repo"
        assert "src/app.py" in st.components
        assert st.components["src/app.py"].status == "pending"
        assert (ext_repo / ".brain" / "state.json").is_file()

        # Adopted repo resolves cleanly by project name & appears in list_projects()
        assert projects.resolve_project_dir("my-random-git-repo", projects_dir=projects_root) == ext_repo.resolve()
        listed = projects.list_projects(projects_dir=projects_root)
        assert any(p["name"] == "my-random-git-repo" and p["linked"] is True for p in listed)

        # Protected system directories are refused
        try:
            projects.adopt_workspace_project("/etc", projects_dir=projects_root)
            raise AssertionError("Expected PermissionError for /etc")
        except PermissionError:
            pass
    print("test_adopt_external_git_workspace passed!")


async def main():
    await test_telegram_bot_auth_chat_and_notifications()
    await test_openwebui_chat_bridge_and_telegram_sync()
    test_adopt_external_git_workspace()
    await test_patch_config_and_secret_rejection()
    test_dashboard_and_vscode_artifacts_exist()


if __name__ == "__main__":
    asyncio.run(main())
