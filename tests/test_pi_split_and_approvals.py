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
                                "approval_id": "apr-abc12",
                                "capability": "edge.wake_desktop",
                                "reason": "Wake Desktop PC for Qwen4-35B",
                                "tainted": False,
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/v1/approvals/apr-abc12/decide"):
                return httpx.Response(
                    200,
                    json={"approval_id": "apr-abc12", "capability": "edge.wake_desktop", "status": "approved"},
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
            self.assertIn("apr-abc12", list_reply)
            self.assertIn("edge.wake_desktop", list_reply)

            approve_reply = await bot.handle_text(1001, 1001, "/approve_action apr-abc12")
            self.assertIn("Approved `apr-abc12`", approve_reply)
            self.assertIn("Desktop is online and ready.", approve_reply)
            self.assertIn(("GET", "/wake-desktop"), calls)
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
