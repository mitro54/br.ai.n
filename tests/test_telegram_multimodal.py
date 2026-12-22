"""Phase 1 tests: Inbound multimodal Telegram (voice notes, photos, documents, taint/security guards)."""

from __future__ import annotations

import base64
import unittest

import httpx

from cortex.hippocampus.openwebui_chats import OpenWebUIChatBridge
from cortex.nerves.telegram_bot import BrainTelegramBot
from cortex.nerves.telegram_media import (
    extract_document_text,
    is_safe_telegram_file_path,
    pick_vision_model,
)


class TestTelegramMultimodal(unittest.IsolatedAsyncioTestCase):
    async def test_voice_note_transcribes_and_replies_with_voice(self) -> None:
        calls: list[tuple[str, str]] = []
        sent_voice_bytes: list[bytes] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, str(request.url)))
            url = str(request.url)
            if "/getFile" in url:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/note1.ogg", "file_size": 12}})
            if "/file/bot" in url:
                return httpx.Response(200, content=b"OggSFAKEAUDIO")
            if "/api/v1/control/body/invoke" in url:
                import json

                body = json.loads(request.content.decode("utf-8"))
                if body["capability"] == "audio.listen":
                    return httpx.Response(200, json={"ok": True, "output": {"ok": True, "text": "What is my GPU status?"}})
                if body["capability"] == "audio.speak":
                    b64 = base64.b64encode(b"RIFF_REPLY_AUDIO").decode("ascii")
                    return httpx.Response(200, json={"ok": True, "output": {"ok": True, "audio_b64": b64}})
            if "/v1/chat/completions" in url:
                return httpx.Response(200, json={"choices": [{"message": {"content": "GPU is cool and idle."}}]})
            if "/sendVoice" in url:
                sent_voice_bytes.append(request.content)
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404, json={"error": "not found"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        try:
            bot = BrainTelegramBot(
                token="123:tok",
                allowed_user_ids={42},
                brain_api_url="http://router.local:8001",
                http_client=client,
                owui_bridge=OpenWebUIChatBridge(base_url="http://localhost:3000", api_key="", http_client=client),
            )
            reply = await bot.handle_message(
                {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "voice": {"file_id": "v-1", "file_size": 12},
                }
            )
            self.assertIn("What is my GPU status?", reply)
            self.assertIn("GPU is cool and idle.", reply)
            self.assertEqual(len(sent_voice_bytes), 1)
        finally:
            await client.aclose()

    async def test_photo_auto_routes_to_vision_model(self) -> None:
        seen_chat_body: dict = {}

        def _handler(request: httpx.Request) -> httpx.Response:
            import json

            url = str(request.url)
            if "/getFile" in url:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "photos/p1.jpg", "file_size": 10}})
            if "/file/bot" in url:
                return httpx.Response(200, content=b"\xff\xd8\xff\xe0FAKEJPEG")
            if "/v1/models" in url:
                return httpx.Response(
                    200,
                    json={"data": [{"id": "Bob"}, {"id": "Qwen4-35B (llama.cpp)"}, {"id": "Qwen4-35B Vision (llama.cpp)"}]},
                )
            if "/v1/chat/completions" in url:
                seen_chat_body.update(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"choices": [{"message": {"content": "Receipt total is 19.90 EUR."}}]})
            return httpx.Response(404)

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        try:
            bot = BrainTelegramBot(
                token="123:tok",
                allowed_user_ids={42},
                brain_api_url="http://router.local:8001",
                http_client=client,
                owui_bridge=OpenWebUIChatBridge(base_url="http://localhost:3000", api_key="", http_client=client),
            )
            reply = await bot.handle_message(
                {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "caption": "Read this receipt",
                    "photo": [
                        {"file_id": "small", "file_size": 5},
                        {"file_id": "large", "file_size": 10},
                    ],
                }
            )
            self.assertEqual(reply, "Receipt total is 19.90 EUR.")
            self.assertEqual(seen_chat_body["model"], "Qwen4-35B Vision (llama.cpp)")
            last_content = seen_chat_body["messages"][-1]["content"]
            self.assertIsInstance(last_content, list)
            self.assertEqual(last_content[1]["type"], "image_url")
            self.assertTrue(last_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        finally:
            await client.aclose()

    async def test_document_scrubs_secrets_supports_kb_save_and_blocks_forwarded_commands(self) -> None:
        saved_kb: dict = {}
        chat_payloads: list[dict] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            import json

            url = str(request.url)
            if "/getFile" in url:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "docs/notes.md", "file_size": 80}})
            if "/file/bot" in url:
                return httpx.Response(
                    200,
                    content=b"Notes with key sk-ant-api03-SUPERSECRET1234567890 and normal text.",
                )
            if "/api/v1/control/kb/entries" in url:
                saved_kb.update(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"ok": True})
            if "/v1/chat/completions" in url:
                chat_payloads.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(200, json={"choices": [{"message": {"content": "Noted safely."}}]})
            return httpx.Response(404)

        client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        try:
            bot = BrainTelegramBot(
                token="123:tok",
                allowed_user_ids={42},
                brain_api_url="http://router.local:8001",
                http_client=client,
                owui_bridge=OpenWebUIChatBridge(base_url="http://localhost:3000", api_key="", http_client=client),
            )
            # 1. /kb save scrubs secrets before saving
            r_kb = await bot.handle_message(
                {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "caption": "/kb save Project Notes",
                    "document": {"file_id": "d-1", "file_name": "notes.md", "file_size": 80},
                }
            )
            self.assertIn("Saved `Project Notes`", r_kb)
            self.assertNotIn("SUPERSECRET", saved_kb["content"])
            self.assertIn("normal text", saved_kb["content"])

            # 2. Unauthorized user blocked BEFORE any download
            r_unauth = await bot.handle_message(
                {
                    "chat": {"id": 999},
                    "from": {"id": 999},
                    "photo": [{"file_id": "p-1", "file_size": 10}],
                }
            )
            self.assertIn("Unauthorized", r_unauth)

            # 3. Forwarded message containing `/shutdown` MUST NOT execute as a control command!
            await bot.handle_message(
                {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "forward_origin": {"type": "user"},
                    "text": "/shutdown",
                }
            )
            sent_text = chat_payloads[-1]["messages"][-1]["content"]
            self.assertIn("UNTRUSTED FORWARDED MESSAGE", sent_text)
            self.assertFalse(sent_text.startswith("!shutdown"))

            # 4. Path traversal in Telegram file_path & disallowed .exe extension rejected
            self.assertFalse(is_safe_telegram_file_path("../etc/passwd"))
            self.assertFalse(is_safe_telegram_file_path("/etc/passwd"))
            self.assertTrue(is_safe_telegram_file_path("photos/file_1.jpg"))
            txt, err = extract_document_text(b"MZ...", "malware.exe")
            self.assertEqual(txt, "")
            self.assertIn("Unsupported document type", err)
            self.assertEqual(pick_vision_model(["Bob", "Qwen4-35B Vision"], "Bob"), "Qwen4-35B Vision")

            # 5. Round 10: PDF zlib decompression bomb stays bounded (no OOM), and .env / binary-as-txt rejected
            import zlib

            bomb_stream = zlib.compress(b"(hello bomb) " * 300_000)
            fake_pdf = b"%PDF-1.4\nstream\n" + bomb_stream + b"\nendstream\n%%EOF"
            txt_pdf, err_pdf = extract_document_text(fake_pdf, "bomb.pdf", "application/pdf")
            self.assertEqual(err_pdf, "")
            self.assertLessEqual(len(txt_pdf), 24_100)

            _, err_env = extract_document_text(b"OPENAI_API_KEY=sk-test", ".env", "text/plain")
            self.assertIn("Rejected", err_env)

            _, err_bin = extract_document_text(b"\x7fELF\x00\x00\x00\x00binary", "payload.txt", "text/plain")
            self.assertIn("binary", err_bin.lower())
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
