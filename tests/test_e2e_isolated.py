"""Isolated End-to-End HTTP (ASGI) test suite exercising all Control Plane flows hermetically.

Runs with zero GPU, zero Ollama/Docker daemon, and zero mutations to the real workspace
by pointing `brain.toml`, `projects/`, `kb/`, `export_dir`, and spend ledger to a temp dir.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx

import orchestrator
from cortex.prefrontal.app import create_app
from cortex.prefrontal.config import BrainConfig, invalidate_config_cache, save_config


async def test_full_isolated_asgi_e2e_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg_path = tmp / "brain.toml"
        spend_path = tmp / "spend.json"

        cfg = BrainConfig()
        cfg.paths.projects_dir = str(tmp / "projects")
        cfg.paths.kb_dir = str(tmp / "kb")
        cfg.paths.export_dir = str(tmp / "exported")
        save_config(cfg, config_path=cfg_path)

        orig_cfg = os.environ.get("BRAIN_CONFIG_PATH")
        orig_spend = os.environ.get("BRAIN_SPEND_PATH")
        orig_cat = os.environ.get("BRAIN_PAID_CATALOG_CACHE")
        orig_dis = os.environ.get("BRAIN_DISABLE_REMOTE_CATALOG")
        os.environ["BRAIN_CONFIG_PATH"] = str(cfg_path)
        os.environ["BRAIN_SPEND_PATH"] = str(spend_path)
        os.environ["BRAIN_PAID_CATALOG_CACHE"] = str(tmp / "catalog.json")
        os.environ["BRAIN_DISABLE_REMOTE_CATALOG"] = "1"
        invalidate_config_cache()

        # Mock outbound HTTP client (Ollama/ComfyUI) so E2E never hits external ports
        mock_http = MagicMock()
        ok_empty = MagicMock(status_code=200)
        ok_empty.json.return_value = {"models": [], "queue_running": [], "queue_pending": []}
        mock_http.get = AsyncMock(return_value=ok_empty)
        mock_http.post = AsyncMock(return_value=ok_empty)
        orchestrator.http_client = mock_http

        try:
            test_app = create_app()
            transport = httpx.ASGITransport(app=test_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 1. Health, Status & Sync Snapshot
                assert (await client.get("/health")).status_code == 200
                st_resp = await client.get("/api/v1/control/status")
                assert st_resp.status_code == 200
                assert st_resp.json()["node"] == "desktop"

                snap_resp = await client.get("/api/v1/control/sync-snapshot")
                assert snap_resp.status_code == 200
                assert snap_resp.json()["source_of_truth"] == "desktop"

                # 2. Config GET/PATCH + inline-secret rejection
                c_resp = await client.patch(
                    "/api/v1/control/config",
                    json={"hardware": {"expert_ctx": 131072}},
                )
                assert c_resp.status_code == 200
                assert c_resp.json()["hardware"]["expert_ctx"] == 131072

                bad_c = await client.patch(
                    "/api/v1/control/config",
                    json={"paths": {"projects_dir": "sk-ant-api03-leakedsecret1234567890"}},
                )
                assert bad_c.status_code == 400

                # 3. Routing policy matrix & Spend
                r_resp = await client.patch(
                    "/api/v1/control/routing",
                    json={"policies": {"builder_architect": "paid_only", "chat_general": "local_only"}},
                )
                assert r_resp.status_code == 200
                assert r_resp.json()["policies"]["builder_architect"] == "paid_only"
                assert (await client.get("/api/v1/control/spend")).status_code == 200

                # 4. Project Action Plan -> Modify -> Pause -> Redirect -> Promote
                p_resp = await client.post(
                    "/api/v1/control/projects/e2e-app/plan",
                    json={"goal": "Build an isolated E2E test utility"},
                )
                assert p_resp.status_code == 200
                assert p_resp.json()["lifecycle"] == "awaiting_plan_approval"

                mod_resp = await client.patch(
                    "/api/v1/control/projects/e2e-app/plan",
                    json={"options": {"swarm_mode": "parallel"}, "steering_note": "Use dataclasses"},
                )
                assert mod_resp.status_code == 200

                pause_resp = await client.post("/api/v1/control/projects/e2e-app/pause")
                assert pause_resp.status_code == 200
                assert pause_resp.json()["lifecycle"] == "paused"

                redir_resp = await client.post(
                    "/api/v1/control/projects/e2e-app/redirect",
                    json={"instruction": "Prefer stdlib json"},
                )
                assert redir_resp.status_code == 200

                promo_resp = await client.post("/api/v1/control/projects/e2e-app/promote", json={})
                assert promo_resp.status_code == 200
                assert Path(promo_resp.json()["exported_path"]).is_dir()

                plist = (await client.get("/api/v1/control/projects")).json()["projects"]
                assert any(p["name"] == "e2e-app" for p in plist)

                # 5. Unified Knowledge Base CRUD, Open WebUI sync, Merge & Secret-file block
                put_kb = await client.post(
                    "/api/v1/control/kb/entries",
                    json={"title": "E2E Skill", "content": "Always run isolated tests.", "kind": "skill", "namespace": "dev"},
                )
                assert put_kb.status_code == 200
                kb_id = put_kb.json()["id"]

                search_kb = await client.get("/api/v1/control/kb", params={"q": "isolated tests"})
                assert search_kb.status_code == 200
                assert search_kb.json()["count"] >= 1

                merge_kb = await client.post(
                    "/api/v1/control/kb/merge",
                    json={"source_namespace": "dev", "target_namespace": "prod", "dry_run": False},
                )
                assert merge_kb.status_code == 200
                assert f"skill/{kb_id}" in merge_kb.json()["added"]

                # Sensitive file ingestion blocked with 403
                secret_file = tmp / ".env"
                secret_file.write_text("SECRET=123\n", encoding="utf-8")
                blk_resp = await client.post("/api/v1/control/kb/ingest/file", json={"path": str(secret_file)})
                assert blk_resp.status_code == 403

                del_kb = await client.delete(f"/api/v1/control/kb/entries/dev/skill/{kb_id}")
                assert del_kb.status_code == 200

                # 6. Dashboard static mount check (when built)
                dash_dist = Path(__file__).resolve().parents[1] / "dashboard" / "dist" / "index.html"
                if dash_dist.is_file():
                    dash_resp = await client.get("/dashboard/")
                    assert dash_resp.status_code == 200
                    assert "br.ai.n" in dash_resp.text
        finally:
            if orig_cfg is None:
                os.environ.pop("BRAIN_CONFIG_PATH", None)
            else:
                os.environ["BRAIN_CONFIG_PATH"] = orig_cfg
            if orig_spend is None:
                os.environ.pop("BRAIN_SPEND_PATH", None)
            else:
                os.environ["BRAIN_SPEND_PATH"] = orig_spend
            if orig_cat is None:
                os.environ.pop("BRAIN_PAID_CATALOG_CACHE", None)
            else:
                os.environ["BRAIN_PAID_CATALOG_CACHE"] = orig_cat
            if orig_dis is None:
                os.environ.pop("BRAIN_DISABLE_REMOTE_CATALOG", None)
            else:
                os.environ["BRAIN_DISABLE_REMOTE_CATALOG"] = orig_dis
            invalidate_config_cache()
    print("test_full_isolated_asgi_e2e_lifecycle passed!")


if __name__ == "__main__":
    asyncio.run(test_full_isolated_asgi_e2e_lifecycle())
