import asyncio
import json
import os
import sys
import tempfile
import time
from unittest.mock import AsyncMock, MagicMock, patch

from starlette.requests import Request

import mover
import orchestrator
import router

# Add cline-builder/tools to path so we can test fetch_page directly
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS_DIR = os.path.join(_REPO_ROOT, "cline-builder")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from tools import fetch_page


def _make_request(path: str, body: dict) -> Request:
    raw = json.dumps(body).encode()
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
            "method": "POST",
            "path": path,
            "scheme": "http",
            "server": ("localhost", 8000),
            "headers": [(b"content-type", b"application/json")],
        },
        receive=receive,
    )


def test_multimodal_extract_text():
    mm_content = [
        {"type": "text", "text": "What is in this screenshot?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    assert orchestrator._extract_message_text(mm_content) == "What is in this screenshot?"
    assert router._extract_message_text(mm_content) == "What is in this screenshot?"
    assert mover._extract_text(mm_content) == "What is in this screenshot?"

    # Must not crash get_conversation_id or router._classify_request on multimodal content
    msgs = [{"role": "user", "content": mm_content}]
    conv_id = mover.get_conversation_id(msgs)
    assert len(conv_id) == 12
    assert router._classify_request(msgs) in ("local", "desktop", "triage_needed", "background")
    print("test_multimodal_extract_text passed!")


def test_symlink_confinement_in_execute_tool():
    with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as project:
        secret_file = os.path.join(outer, "secret.txt")
        with open(secret_file, "w", encoding="utf-8") as f:
            f.write("TOP_SECRET")

        safe_file = os.path.join(project, "hello.py")
        with open(safe_file, "w", encoding="utf-8") as f:
            f.write("def greet():\n    return 'hi'\n")

        escape_link = os.path.join(project, "escape.txt")
        os.symlink(secret_file, escape_link)

        # Normal file read succeeds
        ok_res = orchestrator._execute_tool("orchestrator_read_file", {"path": "hello.py"}, project)
        assert "def greet" in ok_res

        # Symlink pointing outside project_dir is blocked
        blocked_res = orchestrator._execute_tool("orchestrator_read_file", {"path": "escape.txt"}, project)
        assert "TOP_SECRET" not in blocked_res
        assert "escapes" in blocked_res.lower()

        # Symlinked file inside directory expansion is skipped
        escape_py = os.path.join(project, "leak.py")
        os.symlink(secret_file, escape_py)
        expand_res = orchestrator._execute_tool("orchestrator_expand_dir", {"path": "."}, project)
        assert "hello.py" in expand_res
        assert "leak.py" not in expand_res
    print("test_symlink_confinement_in_execute_tool passed!")


def test_git_clone_rejects_option_injection():
    msgs = [{"role": "user", "content": "!clone --repo --upload-pack=touch_/tmp/pwned"}]
    res = orchestrator._handle_clone_command(msgs)
    assert "Invalid repository URL" in res

    assert not orchestrator._is_valid_git_url("--upload-pack=evil")
    assert not orchestrator._is_valid_git_url("file:///etc/passwd")
    assert orchestrator._is_valid_git_url("https://github.com/user/repo.git")
    assert orchestrator._is_valid_git_url("git@github.com:user/repo.git")
    print("test_git_clone_rejects_option_injection passed!")


def test_ssrf_guard_blocks_internal_targets():
    blocked_urls = [
        "http://127.0.0.1:8000/v1/shutdown_expert",
        "http://localhost:8000/health",
        "http://host.docker.internal:8000/v1/shutdown_expert",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/admin",
        "http://10.0.0.1/",
        "http://[::1]:8000/",
        "file:///etc/passwd",
        "ftp://example.com/file",
    ]
    for url in blocked_urls:
        ok, reason = fetch_page.validate_public_url(url)
        assert not ok, f"Expected SSRF guard to block {url}, got ok=True"
        assert reason

    # Public IP literal should be allowed
    ok_pub, _ = fetch_page.validate_public_url("https://1.1.1.1/")
    assert ok_pub
    print("test_ssrf_guard_blocks_internal_targets passed!")


async def test_non_streaming_user_request_not_hijacked_when_warm():
    orig_warm = orchestrator.expert_warm_until
    orig_comfy_active = orchestrator.is_comfy_active
    orig_comfy_count = orchestrator.get_comfy_history_count
    try:
        orchestrator.expert_warm_until = time.time() + 600
        orchestrator.is_comfy_active = AsyncMock(return_value=False)
        orchestrator.get_comfy_history_count = AsyncMock(return_value=0)

        # 1. Background non-streaming title ping SHOULD still be silenced with "Analyzing..."
        bg_req = _make_request(
            "/v1/chat/completions",
            {
                "model": "Bob",
                "stream": False,
                "messages": [{"role": "user", "content": "### Task:\nGenerate a short title for this chat"}],
            },
        )
        bg_resp = await orchestrator.proxy_ollama(bg_req)
        bg_data = json.loads(bg_resp.body)
        assert bg_data["choices"][0]["message"]["content"] == "Analyzing..."

        # 2. Legitimate non-streaming user multimodal message MUST NOT crash or return "Analyzing..."
        user_req = _make_request(
            "/v1/chat/completions",
            {
                "model": "Bob",
                "stream": False,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "!lock"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                        ],
                    }
                ],
            },
        )
        orig_locked = orchestrator.vram_locked
        try:
            user_resp = await orchestrator.proxy_ollama(user_req)
            user_data = json.loads(user_resp.body)
            assert "VRAM Locked" in user_data["choices"][0]["message"]["content"]
        finally:
            orchestrator.vram_locked = orig_locked
    finally:
        orchestrator.expert_warm_until = orig_warm
        orchestrator.is_comfy_active = orig_comfy_active
        orchestrator.get_comfy_history_count = orig_comfy_count
    print("test_non_streaming_user_request_not_hijacked_when_warm passed!")


async def test_router_wol_lock_prevents_duplicate_wake():
    orig_health = router._check_desktop_health
    orig_wol = router._send_wol
    orig_kill = router._kill_desktop_gui
    orig_ssh = router._start_desktop_services
    orig_boot = router.WOL_BOOT_WAIT
    orig_poll = router.WOL_POLL_INTERVAL
    orig_timeout = router.WOL_HEALTH_TIMEOUT
    orig_lock = router._wake_lock

    state = {"online": False, "wol_calls": 0, "ssh_calls": 0}

    async def fake_health():
        return state["online"]

    async def fake_wol():
        state["wol_calls"] += 1
        return True

    async def fake_kill():
        return None

    async def fake_ssh():
        state["ssh_calls"] += 1
        await asyncio.sleep(0.05)
        state["online"] = True

    try:
        router._wake_lock = None
        router._check_desktop_health = fake_health
        router._send_wol = fake_wol
        router._kill_desktop_gui = fake_kill
        router._start_desktop_services = fake_ssh
        router.WOL_BOOT_WAIT = 0
        router.WOL_POLL_INTERVAL = 0.01
        router.WOL_HEALTH_TIMEOUT = 5

        r1, r2, r3 = await asyncio.gather(
            router.ensure_desktop_ready(),
            router.ensure_desktop_ready(),
            router.ensure_desktop_ready(),
        )
        assert r1 and r2 and r3
        assert state["wol_calls"] == 1, f"Expected 1 WoL call, got {state['wol_calls']}"
        assert state["ssh_calls"] == 1, f"Expected 1 SSH call, got {state['ssh_calls']}"
    finally:
        router._check_desktop_health = orig_health
        router._send_wol = orig_wol
        router._kill_desktop_gui = orig_kill
        router._start_desktop_services = orig_ssh
        router.WOL_BOOT_WAIT = orig_boot
        router.WOL_POLL_INTERVAL = orig_poll
        router.WOL_HEALTH_TIMEOUT = orig_timeout
        router._wake_lock = orig_lock
    print("test_router_wol_lock_prevents_duplicate_wake passed!")


async def test_router_ssh_uses_exec_not_shell():
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate = AsyncMock(return_value=(b"ok", b""))

    with (
        patch.object(router, "DESKTOP_SSH_USER", "mtr"),
        patch.object(router, "DESKTOP_SSH_HOST", "192.168.1.50"),
        patch.object(router, "DESKTOP_WORKSPACE_DIR", "~/br.ai.n"),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)) as mock_exec,
    ):
        await router._start_desktop_services()
        assert mock_exec.await_count == 1
        args = mock_exec.await_args.args
        assert args[0] == "ssh"
        assert "StrictHostKeyChecking=accept-new" in args
        assert "mtr@192.168.1.50" in args
        assert "--" in args
    print("test_router_ssh_uses_exec_not_shell passed!")


def test_embedded_inline_secrets_blocked():
    from cortex.prefrontal.secrets import assert_no_inline_secrets

    for payload in (
        {"header": "Bearer sk-live-1234567890abcdef1234"},
        {"url": "https://user:ghp_1234567890abcdefghij123456@github.com/a/b"},
        {"note": "key=AIzaSyA1234567890abcdefghijklmno"},
    ):
        try:
            assert_no_inline_secrets(payload)
            raise AssertionError(f"Expected embedded secret rejection for {payload}")
        except ValueError:
            pass
    assert_no_inline_secrets({"note": "mentions sk-prefix documentation safely"})
    print("test_embedded_inline_secrets_blocked passed!")


async def test_build_subprocess_strips_secrets_and_blocks_git_escape():
    import os
    import tempfile
    from pathlib import Path

    from cortex.cerebellum.executor import run_safe_project_command

    old_k = os.environ.get("OPENAI_API_KEY")
    old_t = os.environ.get("TELEGRAM_BOT_TOKEN")
    os.environ["OPENAI_API_KEY"] = "sk-test-never-leak-1234567890123456"
    os.environ["TELEGRAM_BOT_TOKEN"] = "12345678:AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPP"
    try:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "probe.py"
            p.write_text("import os\nprint('K=', os.getenv('OPENAI_API_KEY', ''), 'T=', os.getenv('TELEGRAM_BOT_TOKEN', ''))\n")
            res = await run_safe_project_command(td, "python3 probe.py")
            assert res["ok"], f"Probe failed: {res}"
            assert "sk-test-never-leak" not in res["output"]
            assert "AABBCCDDEEFF" not in res["output"]

            for bad_git in ("git -c core.pager=evil status", "git clean -fdx", "git reset --hard HEAD"):
                gres = await run_safe_project_command(td, bad_git)
                assert not gres["ok"], f"Expected {bad_git} to be blocked"
                assert "not permitted" in gres["output"].lower()
    finally:
        if old_k is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = old_k
        if old_t is None:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        else:
            os.environ["TELEGRAM_BOT_TOKEN"] = old_t
    print("test_build_subprocess_strips_secrets_and_blocks_git_escape passed!")


async def test_kb_ingest_blocks_null_byte_symlink_escape_and_ipv6_mapped_ssrf():
    import socket
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from cortex.hippocampus.kb_ingest import (
        _validate_public_url,
        assert_safe_ingest_path,
        ingest_local_directory,
    )
    from cortex.hippocampus.kb_store import KBStore

    try:
        assert_safe_ingest_path(Path("/tmp/ok\x00.txt"))
        raise AssertionError("Expected PermissionError for null byte path")
    except PermissionError:
        pass

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        outside = base / "outside_secret.txt"
        outside.write_text("TOP_SECRET_DATA", encoding="utf-8")
        proj = base / "proj"
        proj.mkdir()
        (proj / "readme.md").write_text("Clean readme", encoding="utf-8")
        (proj / "escape.md").symlink_to(outside)

        kb = KBStore(kb_dir=base / "kb")
        entries = ingest_local_directory(proj, store=kb)
        titles = [e.title for e in entries]
        assert "readme.md" in titles
        assert "escape.md" not in titles

    for mapped_ip in ("::ffff:169.254.169.254", "::ffff:127.0.0.1"):
        fake_info = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (mapped_ip, 80, 0, 0))]
        with patch("socket.getaddrinfo", return_value=fake_info):
            try:
                _validate_public_url("http://rebind.example.invalid/")
                raise AssertionError(f"Expected SSRF block for {mapped_ip}")
            except ValueError:
                pass
    print("test_kb_ingest_blocks_null_byte_symlink_escape_and_ipv6_mapped_ssrf passed!")


def test_adopt_workspace_blocks_home_and_credential_dirs():
    import tempfile
    from pathlib import Path

    from cortex.cerebellum.projects import adopt_workspace_project

    try:
        adopt_workspace_project(Path.home())
        raise AssertionError("Expected PermissionError adopting user home directory")
    except PermissionError:
        pass

    with tempfile.TemporaryDirectory() as td:
        ssh_dir = Path(td) / ".ssh"
        ssh_dir.mkdir()
        try:
            adopt_workspace_project(ssh_dir, projects_dir=Path(td) / "projects")
            raise AssertionError("Expected PermissionError adopting .ssh directory")
        except PermissionError:
            pass
    print("test_adopt_workspace_blocks_home_and_credential_dirs passed!")


async def test_round6_driveby_csrf_dns_rebinding_and_router_malformed_json():
    import httpx

    import router
    from cortex.app import create_app

    desktop_app = create_app()
    for target_app, base_url in ((desktop_app, "http://127.0.0.1:8000"), (router.app, "http://192.168.1.50:8001")):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=target_app), base_url=base_url) as client:
            # 1. DNS Rebinding: public Host header -> 403
            r_host = await client.get("/health", headers={"Host": "evil-rebind.example:8000"})
            assert r_host.status_code == 403, f"DNS rebinding not blocked on {base_url}: {r_host.status_code}"

            # 2. Drive-by CSRF via external Origin on mutating control endpoint -> 403
            r_orig = await client.post(
                "/api/v1/control/host/shutdown",
                headers={"Origin": "https://evil.example"},
                json={"force": True},
            )
            assert r_orig.status_code == 403

            # 3. Drive-by CSRF via Sec-Fetch-Site: cross-site (even with text/plain simple POST!) -> 403
            r_sfs = await client.post(
                "/api/v1/control/host/shutdown",
                headers={"Sec-Fetch-Site": "cross-site", "Content-Type": "text/plain"},
                content='{"force": true}',
            )
            assert r_sfs.status_code == 403

            # 4. Drive-by CSRF via opaque Origin: null -> 403
            r_null = await client.put(
                "/api/v1/control/secrets/OPENAI_API_KEY",
                headers={"Origin": "null"},
                json={"value": "sk-attacker-key-1234567890123456"},
            )
            assert r_null.status_code == 403

            # 5. Legitimate local / LAN origin is allowed through the security guard
            r_ok = await client.get("/health", headers={"Origin": base_url})
            assert r_ok.status_code != 403

    # 6. Sensitive GET /wake-desktop on router.py blocks cross-site browser requests & malformed JSON returns 400
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=router.app), base_url="http://192.168.1.50:8001") as rclient:
        r_wake_csrf = await rclient.get("/wake-desktop", headers={"Sec-Fetch-Site": "cross-site"})
        assert r_wake_csrf.status_code == 403

        r_bad_chat = await rclient.post(
            "/v1/chat/completions",
            headers={"Content-Type": "application/json"},
            content="{malformed-json",
        )
        assert r_bad_chat.status_code == 400

        r_bad_show = await rclient.post(
            "/api/show",
            headers={"Content-Type": "application/json"},
            content="[1, 2, 3]",
        )
        assert r_bad_show.status_code == 400
    print("test_round6_driveby_csrf_dns_rebinding_and_router_malformed_json passed!")


def test_round7_kb_blocks_tailscale_cgnat_ssrf_and_scrubs_embedded_secrets():
    import tempfile
    from pathlib import Path

    from cortex.hippocampus.kb_ingest import (
        _validate_public_url,
        assert_safe_ingest_path,
        ingest_local_file,
        ingest_raw_text,
    )
    from cortex.hippocampus.kb_store import KBStore

    # 1. Tailscale CGNAT (100.64.0.0/10) MUST be blocked by _validate_public_url even though is_private is False!
    for ts_url in ("http://100.64.0.1:7700/health", "http://100.100.100.100:8001/wake-desktop"):
        try:
            _validate_public_url(ts_url)
            raise AssertionError(f"Expected Tailscale CGNAT SSRF to be blocked: {ts_url}")
        except ValueError:
            pass

    # 2. Additional credential files (.netrc, .git-credentials, ~/.config/human/*) rejected
    for bad_path in (
        Path.home() / ".netrc",
        Path.home() / ".git-credentials",
        Path.home() / ".config" / "human" / "local.key",
        Path.home() / ".config" / "human" / "notes.txt",
    ):
        try:
            assert_safe_ingest_path(bad_path)
            raise AssertionError(f"Expected sensitive path to be rejected: {bad_path}")
        except PermissionError:
            pass

    # 3. Embedded raw secrets inside ordinary .txt / raw text KB ingestion are automatically scrubbed!
    with tempfile.TemporaryDirectory() as td:
        store = KBStore(Path(td) / "kb")
        doc = Path(td) / "notes.txt"
        doc.write_text(
            "My notes with sk-ant-api03-SUPERSECRET1234567890 and 987654321:AAHSecretTelegramBotToken123456789\n",
            encoding="utf-8",
        )
        e1 = ingest_local_file(doc, store=store)
        assert "SUPERSECRET" not in e1.content
        assert "AAHSecretTelegram" not in e1.content

        e2 = ingest_raw_text(
            title="pasted",
            content="Header: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
            store=store,
        )
        assert "eyJhbGciOi" not in e2.content
    print("test_round7_kb_blocks_tailscale_cgnat_ssrf_and_scrubs_embedded_secrets passed!")


async def test_round8_edge_traversal_oversize_facade_and_malformed_json():
    """Round 8 red-team: URL-encoded proxy traversal, 2 MiB DoS cap, facade patch.object, malformed JSON."""
    import httpx

    from cortex.app import create_app

    # 1. Router _RouterFacade MUST support patch.object on live runtime state attributes cleanly
    orig_client = router.http_client
    sentinel = object()
    with patch.object(router, "http_client", sentinel):
        assert router.http_client is sentinel
    assert router.http_client is orig_client

    # 2. Router universal control proxy & dashboard fallback block URL-encoded traversal & oversize bodies
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router.app),
        base_url="http://192.168.1.50:8001",
    ) as rclient:
        for bad_path in (
            "/api/v1/control/%2e%2e/health",
            "/api/v1/control/%252e%252e/health",
            "/api/v1/control/config\\..\\secrets",
            "/api/v1/control/config%00x",
        ):
            r_bad = await rclient.get(bad_path)
            assert r_bad.status_code == 400, f"Expected 400 on {bad_path}, got {r_bad.status_code}"

        # Malformed JSON on control_universal_proxy returns 400, oversized >2 MiB returns 413
        with patch.object(router, "http_client", MagicMock()):
            r_mal = await rclient.post(
                "/api/v1/control/routing",
                content=b"{bad-json",
                headers={"Content-Type": "application/json"},
            )
            assert r_mal.status_code == 400

            r_big = await rclient.post(
                "/api/v1/control/routing",
                content=b'{"x":"' + (b"a" * (2 * 1024 * 1024 + 64)) + b'"}',
                headers={"Content-Type": "application/json"},
            )
            assert r_big.status_code == 413

    # 3. Desktop control endpoints return clean 400 (never 500) on malformed JSON
    desktop_app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=desktop_app),
        base_url="http://127.0.0.1:8000",
    ) as dclient:
        for ep in ("/api/v1/control/body/invoke", "/api/v1/control/notify/telegram"):
            r_bad = await dclient.post(ep, content=b"{broken", headers={"Content-Type": "application/json"})
            assert r_bad.status_code == 400, f"{ep} returned {r_bad.status_code} on malformed JSON"

    # 4. Native build executor MUST block destructive inline python/node deletion & git reset --hard
    from cortex.cerebellum.executor import run_safe_project_command

    with tempfile.TemporaryDirectory() as td:
        for bad_cmd in (
            "rm -rf /",
            "python3 -c \"import shutil; shutil.rmtree('/etc')\"",
            "python3 -c \"import os; os.remove('/home/mv/.env')\"",
            "node -e \"require('fs').rmSync('/', {recursive: true, force: true})\"",
            "git reset --hard HEAD~1",
        ):
            res = await run_safe_project_command(td, bad_cmd)
            assert res["ok"] is False, f"Build executor failed to block: {bad_cmd}"
    print("test_round8_edge_traversal_oversize_facade_and_malformed_json passed!")


async def main():
    test_multimodal_extract_text()
    test_symlink_confinement_in_execute_tool()
    test_git_clone_rejects_option_injection()
    test_ssrf_guard_blocks_internal_targets()
    test_embedded_inline_secrets_blocked()
    test_adopt_workspace_blocks_home_and_credential_dirs()
    test_round7_kb_blocks_tailscale_cgnat_ssrf_and_scrubs_embedded_secrets()
    await test_build_subprocess_strips_secrets_and_blocks_git_escape()
    await test_kb_ingest_blocks_null_byte_symlink_escape_and_ipv6_mapped_ssrf()
    await test_non_streaming_user_request_not_hijacked_when_warm()
    await test_router_wol_lock_prevents_duplicate_wake()
    await test_router_ssh_uses_exec_not_shell()
    await test_round6_driveby_csrf_dns_rebinding_and_router_malformed_json()
    await test_round8_edge_traversal_oversize_facade_and_malformed_json()


if __name__ == "__main__":
    asyncio.run(main())
