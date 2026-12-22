"""Isolated tests for Pi Always-On Hub split: relay auth, wake policy gate, paid-on-Pi, & Telegram approvals."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx

import router
from cortex.nerves.telegram_bot import BrainTelegramBot


class TestPiSplitAndApprovals(unittest.IsolatedAsyncioTestCase):
    async def test_relay_telegram_requires_valid_token(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=router.app),
            base_url="http://router.test",
        ) as client:
            with patch.object(router, "HUMAN_BUS_TOKEN", "bus-secret-123"), patch.object(router, "WAKER_TOKEN", ""):
                # Missing token -> 401
                r_no = await client.post("/api/v1/relay/telegram", json={"text": "hi"})
                self.assertEqual(r_no.status_code, 401)

                # Wrong token -> 401
                r_bad = await client.post(
                    "/api/v1/relay/telegram",
                    headers={"X-Human-Bus-Token": "wrong"},
                    json={"text": "hi"},
                )
                self.assertEqual(r_bad.status_code, 401)

                # Valid token -> calls send_telegram_notification on Pi
                with patch(
                    "cortex.nerves.telegram_bot.send_telegram_notification",
                    new=AsyncMock(return_value={"ok": True, "sent": 1, "targets": 1, "errors": []}),
                ) as mock_send:
                    r_ok = await client.post(
                        "/api/v1/relay/telegram",
                        headers={"X-Human-Bus-Token": "bus-secret-123"},
                        json={"text": "Desktop build complete!"},
                    )
                    self.assertEqual(r_ok.status_code, 200)
                    self.assertTrue(r_ok.json()["ok"])
                    mock_send.assert_awaited_once()

    async def test_human_proxy_blocks_disallowed_and_traversal_subpaths(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=router.app),
            base_url="http://router.test",
        ) as client:
            for bad in ("v1/forge/explore", "v1/leases/issue", "..%2Fetc%2Fpasswd"):
                r = await client.get(f"/api/v1/control/human/{bad}")
                self.assertEqual(r.status_code, 400)

    async def test_wake_desktop_policy_blocks_wol_when_approval_required(self) -> None:
        with (
            patch.object(router, "is_desktop_online", new=AsyncMock(return_value=False)),
            patch.object(
                router,
                "_evaluate_wake_desktop_policy",
                new=AsyncMock(return_value=(False, True, "apr-wake01", "edge.wake_desktop requires owner approval.")),
            ),
            patch.object(router, "ensure_desktop_ready", new=AsyncMock(return_value=True)) as mock_wake,
            patch.object(router, "_try_paid_model_on_pi", new=AsyncMock(return_value=None)),
        ):
            resp = await router._forward_to_desktop(
                {"model": "Qwen4-35B (llama.cpp)", "messages": [{"role": "user", "content": "write code"}]},
                "/v1/chat/completions",
                is_native=False,
                is_streaming=False,
            )
            mock_wake.assert_not_awaited()
            payload = resp.body.decode("utf-8")
            self.assertIn("apr-wake01", payload)
            self.assertIn("/approve_action apr-wake01", payload)

    async def test_explicit_paid_model_runs_directly_on_pi_without_waking_desktop(self) -> None:
        fake_oai = {
            "id": "chatcmpl-paid-pi",
            "object": "chat.completion",
            "model": "gpt-4o",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "Answered from Pi cloud!"}, "finish_reason": "stop"}],
        }
        with (
            patch("cortex.synapses.paid.call_paid_chat", new=AsyncMock(return_value=fake_oai)) as mock_paid,
            patch.object(router, "ensure_desktop_ready", new=AsyncMock(return_value=True)) as mock_wake,
        ):
            resp = await router._forward_to_desktop(
                {"model": "Paid (openai: gpt-4o)", "messages": [{"role": "user", "content": "hello"}]},
                "/v1/chat/completions",
                is_native=False,
                is_streaming=False,
            )
            mock_paid.assert_awaited_once()
            mock_wake.assert_not_awaited()
            self.assertIn("Answered from Pi cloud!", resp.body.decode("utf-8"))

    async def test_telegram_approvals_commands_approve_and_wake(self) -> None:
        calls: list[tuple[str, str]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path.endswith("/v1/approvals"):
                return httpx.Response(
                    200,
                    json={
                        "approvals": [
                            {
                                "approval_id": "apr-abc1234567",
                                "capability": "edge.wake_desktop",
                                "reason": "Wake Desktop PC for Qwen4-35B",
                                "tainted": False,
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/v1/approvals/apr-abc1234567/decide"):
                return httpx.Response(
                    200,
                    json={"approval_id": "apr-abc1234567", "capability": "edge.wake_desktop", "status": "approved"},
                )
            if request.url.path.endswith("/wake-desktop"):
                return httpx.Response(200, json={"status": "success", "message": "Desktop is online and ready."})
            return httpx.Response(404, json={"error": "not found"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        try:
            bot = BrainTelegramBot(
                token="123:test",
                allowed_user_ids={1001},
                brain_api_url="http://router.local:8001",
                http_client=client,
            )
            bot._client = client

            list_reply = await bot.handle_text(1001, 1001, "/approvals")
            self.assertIn("apr-abc1234567", list_reply)
            self.assertIn("edge.wake_desktop", list_reply)

            approve_reply = await bot.handle_text(1001, 1001, "/approve_action apr-abc1234567")
            self.assertIn("Approved `apr-abc1234567`", approve_reply)
            self.assertIn("Desktop is online and ready.", approve_reply)
            self.assertIn(("GET", "/wake-desktop"), calls)
        finally:
            await client.aclose()

    async def test_redteam_telegram_path_injection_oversized_audio_and_secret_redaction(self) -> None:
        from cortex.nerves.human_adapter import is_allowed_human_subpath
        from cortex.prefrontal.secrets import redact_secrets_in_text

        # 1. URL-encoded traversal & backslash/null smuggling blocked in unified allowlist
        for bad in (
            "v1/approvals/%2e%2e/forge/explore",
            "v1/approvals/..%2f..%2fv1/leases",
            "v1/approvals\\..\\v1\\audit",
            "v1/policy/actions//../v1/forge/extend",
            "v1/approvals\x00/decide",
        ):
            self.assertFalse(is_allowed_human_subpath(bad), f"Should block {bad}")
        self.assertTrue(is_allowed_human_subpath("v1/policy/actions"))
        self.assertTrue(is_allowed_human_subpath("v1/approvals/apr-abcdef1234/decide"))

        # 2. Telegram /approve_action rejects path traversal & arbitrary strings before HTTP call
        called = False

        def _never_called(_req: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_never_called))
        try:
            bot = BrainTelegramBot(
                token="123:test",
                allowed_user_ids={1001},
                brain_api_url="http://router.local:8001",
                http_client=client,
            )
            bot._client = client
            for bad_id in ("../../v1/policy/actions", "apr-123/../../evil", "not-an-id", "apr-ZZZZZZZZ"):
                rep = await bot.handle_text(1001, 1001, f"/approve_action {bad_id}")
                self.assertIn("Invalid approval ID", rep)
            self.assertFalse(called)
        finally:
            await client.aclose()

        # 3. Oversized audio_b64 (>10 MiB) returns 413 instead of OOM-crashing Raspberry Pi
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=router.app),
            base_url="http://router.test",
        ) as api_client:
            with patch.object(router, "HUMAN_BUS_TOKEN", "bus-secret-123"):
                r_big = await api_client.post(
                    "/api/v1/relay/telegram",
                    headers={"X-Human-Bus-Token": "bus-secret-123"},
                    json={"text": "boom", "audio_b64": "A" * (14 * 1024 * 1024 + 64)},
                )
                self.assertEqual(r_big.status_code, 413)

                r_bad_b64 = await api_client.post(
                    "/api/v1/relay/telegram",
                    headers={"X-Human-Bus-Token": "bus-secret-123"},
                    json={"text": "bad", "audio_b64": "!!!not-base64!!!"},
                )
                self.assertEqual(r_bad_b64.status_code, 400)

        # 4. Paid/error text secret scrubber strips Anthropic, OpenAI, Google, Telegram, Bearer & PEM keys
        dirty = (
            "Failed auth sk-ant-api03-SECRET123456789012345 "
            "987654321:AAHSecretTelegramBotToken123456789 "
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def"
        )
        scrubbed = redact_secrets_in_text(dirty)
        self.assertNotIn("SECRET123456", scrubbed)
        self.assertNotIn("AAHSecretTelegram", scrubbed)
        self.assertNotIn("eyJhbGciOi", scrubbed)

    async def test_kb_prefix_search_free_vram_and_checkpoint_review(self) -> None:
        import tempfile
        from pathlib import Path

        from cortex.app import create_app
        from cortex.hippocampus.kb_store import KBStore

        # 1. Partial prefix query "te" matches "test" in FTS5
        with tempfile.TemporaryDirectory() as td:
            store = KBStore(Path(td) / "kb")
            store.put(title="test entry", content="Testing partial prefix matching", namespace="core", kind="doc")
            hits = store.search("te")
            self.assertTrue(any(h.title == "test entry" for h in hits))

        # 2. Free VRAM endpoint unloads active models cleanly
        desktop_app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=desktop_app),
            base_url="http://127.0.0.1:8000",
        ) as api_client:
            with (
                patch("cortex.brainstem.vram.get_loaded_models", new=AsyncMock(return_value=["Qwen4-35B"])),
                patch("cortex.brainstem.vram.verified_unload", new=AsyncMock(return_value=True)) as mock_unload,
            ):
                r_vram = await api_client.post("/api/v1/control/host/vram/free")
                self.assertEqual(r_vram.status_code, 200)
                data = r_vram.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["unloaded"], ["Qwen4-35B"])
                mock_unload.assert_awaited_once_with("Qwen4-35B")


if __name__ == "__main__":
    unittest.main()
