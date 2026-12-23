"""Phase 4 tests: unified kb/ store + FTS5 search, SSRF-safe ingestion, Open WebUI sync, merge & MCP."""

from __future__ import annotations

import asyncio
import importlib.util
import tempfile
from pathlib import Path
from unittest.mock import patch

import orchestrator
import router
from cortex.hippocampus import kb_ingest, kb_merge, openwebui_sync
from cortex.hippocampus.kb_store import KBStore


def test_kb_store_crud_and_fts5_search():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = KBStore(kb_dir=tmpdir)
        e1 = store.put(
            title="UV Packaging Skill",
            content="Always initialize Python projects using uv and pyproject.toml.",
            kind="skill",
            namespace="core",
            tags=["python", "uv"],
        )
        store.put(
            title="Security Auditor Subagent",
            content="Inspect code for SSRF, path traversal, and hardcoded secrets.",
            kind="subagent",
            namespace="core",
            tags=["security"],
        )

        assert store.get("core", "skill", e1.id) is not None
        hits = store.search("pyproject uv")
        assert len(hits) == 1 and hits[0].id == e1.id

        sec_hits = store.search("SSRF secrets", kind="subagent")
        assert len(sec_hits) == 1 and sec_hits[0].kind == "subagent"

        assert store.delete("core", "skill", e1.id) is True
        assert store.get("core", "skill", e1.id) is None
        assert store.search("pyproject uv") == []
    print("test_kb_store_crud_and_fts5_search passed!")


async def test_kb_ingestion_file_dir_and_ssrf_guard():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = KBStore(kb_dir=Path(tmpdir) / "kb")
        docs_dir = Path(tmpdir) / "docs"
        docs_dir.mkdir()
        (docs_dir / "guide.md").write_text("# FastAPI Guide\nUse APIRouter for modularity.", encoding="utf-8")
        (docs_dir / "page.html").write_text("<html><title>Sample Doc</title><body><p>Hello world</p></body></html>", encoding="utf-8")
        # Sensitive files inside directory MUST be automatically skipped by directory ingestion
        (docs_dir / "secrets.json").write_text('{"key": "top-secret"}', encoding="utf-8")
        (docs_dir / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

        ingested = kb_ingest.ingest_local_directory(docs_dir, namespace="imported", store=store)
        assert len(ingested) == 2
        assert store.search("top-secret", namespace="imported") == []
        assert len(store.search("APIRouter", namespace="imported")) == 1

        # Direct ingestion of sensitive paths MUST raise PermissionError
        for sensitive in (docs_dir / ".env", docs_dir / "secrets.json", Path("/etc/passwd")):
            try:
                kb_ingest.ingest_local_file(sensitive, store=store)
                raise AssertionError(f"Expected PermissionError for {sensitive}")
            except PermissionError:
                pass

        # SSRF protection must block localhost, loopback, link-local metadata, and private IPs
        for bad_url in (
            "http://localhost:8000/health",
            "http://127.0.0.1:8080/",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.1/",
            "file:///etc/passwd",
        ):
            try:
                await kb_ingest.ingest_web_url(bad_url, store=store)
                raise AssertionError(f"Expected SSRF block for {bad_url}")
            except ValueError:
                pass

        # Valid public URL (mocked DNS + streaming HTTP) ingests cleanly
        import httpx

        fake_html = "<html><title>Public Guide</title><body><main>Useful robotics spec</main></body></html>"
        mock_client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    text=fake_html,
                    headers={"content-type": "text/html; charset=utf-8"},
                )
            )
        )
        orchestrator.http_client = mock_client

        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]
        try:
            with patch("cortex.hippocampus.kb_ingest.socket.getaddrinfo", return_value=fake_addrinfo):
                web_entry = await kb_ingest.ingest_web_url("https://example.com/guide", namespace="web", store=store)
                assert web_entry.title == "Public Guide"
                assert "Useful robotics spec" in web_entry.content
        finally:
            await mock_client.aclose()
    print("test_kb_ingestion_file_dir_and_ssrf_guard passed!")


def test_openwebui_sync_and_selective_merge():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = KBStore(kb_dir=tmpdir)
        ow_payload = [
            {
                "id": "weather_tool",
                "name": "Weather Lookup",
                "content": "def get_weather(city: str): return city",
                "meta": {"description": "Fetch weather"},
            },
            {
                "command": "/review",
                "title": "Code Review Prompt",
                "content": "Review this diff for bugs and security issues.",
            },
        ]
        imported = openwebui_sync.import_openwebui_payload(ow_payload, namespace="openwebui", store=store)
        assert len(imported) == 2

        exported = openwebui_sync.export_to_openwebui_format(namespace="openwebui", store=store)
        assert len(exported["tools"]) == 1 and exported["tools"][0]["id"] == "weather_tool"
        assert len(exported["prompts"]) == 1 and exported["prompts"][0]["command"] == "/review"

        # Dry-run selective merge (tools only) from openwebui -> core
        preview = kb_merge.merge_knowledge_bases(
            "openwebui", "core", kinds=["tool"], dry_run=True, store=store
        )
        assert preview["added"] == ["tool/weather_tool"]
        assert store.get("core", "tool", "weather_tool") is None  # dry-run didn't write

        applied = kb_merge.merge_knowledge_bases(
            "openwebui", "core", kinds=["tool"], dry_run=False, store=store
        )
        assert applied["added"] == ["tool/weather_tool"]
        assert store.get("core", "tool", "weather_tool") is not None

        # Conflict policy: modify source and merge with rename
        store.put(
            title="Weather Lookup",
            content="def get_weather(city: str): return f'{city}: sunny'",
            kind="tool",
            namespace="openwebui",
            entry_id="weather_tool",
        )
        renamed = kb_merge.merge_knowledge_bases(
            "openwebui", "core", kinds=["tool"], conflict_policy="rename", store=store
        )
        assert renamed["renamed"] == ["tool/weather_tool-from-openwebui"]
        assert store.get("core", "tool", "weather_tool-from-openwebui") is not None
    print("test_openwebui_sync_and_selective_merge passed!")


def test_mcp_kb_tools_and_phase4_routes():
    # Verify cline-builder/mcp_server.py exposes brain_kb_search & brain_kb_save
    mcp_path = Path(__file__).resolve().parents[1] / "cline-builder" / "mcp_server.py"
    spec = importlib.util.spec_from_file_location("brain_mcp_server", mcp_path)
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)
    tool_names = {t["name"] for t in mcp_mod.TOOLS}
    assert "brain_kb_search" in tool_names
    assert "brain_kb_save" in tool_names

    assert router._classify_request([{"role": "user", "content": "!kb search uv"}]) == "desktop"

    paths = set(orchestrator.app.openapi()["paths"].keys())
    for expected in (
        "/api/v1/control/kb",
        "/api/v1/control/kb/entries",
        "/api/v1/control/kb/entries/{namespace}/{kind}/{entry_id}",
        "/api/v1/control/kb/ingest/url",
        "/api/v1/control/kb/ingest/file",
        "/api/v1/control/kb/merge",
        "/api/v1/control/kb/openwebui/import",
        "/api/v1/control/kb/openwebui/export",
    ):
        assert expected in paths, f"Missing Phase 4 route: {expected}"
    print("test_mcp_kb_tools_and_phase4_routes passed!")


async def main():
    test_kb_store_crud_and_fts5_search()
    await test_kb_ingestion_file_dir_and_ssrf_guard()
    test_openwebui_sync_and_selective_merge()
    test_mcp_kb_tools_and_phase4_routes()


if __name__ == "__main__":
    asyncio.run(main())
