"""Unified Knowledge Base CRUD, FTS5 search, SSRF/secret-safe ingestion, merge & Open WebUI sync."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.hippocampus import kb_ingest, kb_merge, openwebui_sync
from cortex.hippocampus.kb_store import VALID_KB_KINDS, kb_store
from cortex.hippocampus.memory import VALID_MEMORY_CATEGORIES, memory_store

router = APIRouter()


@router.get("/kb")
async def control_kb_list_or_search(
    namespace: str | None = None,
    kind: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    limit: int = 25,
):
    """List or full-text search entries in the unified br.ai.n Knowledge Base."""
    if kind and kind not in VALID_KB_KINDS:
        return JSONResponse(status_code=400, content={"error": f"Invalid kind '{kind}'."})
    if q and q.strip():
        entries = kb_store.search(q, namespace=namespace, kind=kind, limit=limit)
    else:
        entries = kb_store.list_entries(namespace=namespace, kind=kind, tag=tag)[:limit]
    return JSONResponse(content={
        "namespaces": kb_store.list_namespaces(),
        "count": len(entries),
        "entries": [e.model_dump() for e in entries],
    })


@router.post("/kb/entries")
async def control_kb_put_entry(request: Request):
    """Save a skill, tool, subagent, prompt, or document into the unified `kb/` store."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    title = str(body.get("title") or "").strip()
    content = str(body.get("content") or "")
    kind = str(body.get("kind") or "doc").strip()
    if not title or not content:
        return JSONResponse(status_code=400, content={"error": "Fields 'title' and 'content' are required."})
    if kind not in VALID_KB_KINDS:
        return JSONResponse(status_code=400, content={"error": f"Invalid kind '{kind}'. Valid: {sorted(VALID_KB_KINDS)}"})

    try:
        entry = kb_store.put(
            title=title,
            content=content,
            kind=kind,  # type: ignore[arg-type]
            namespace=str(body.get("namespace") or "core"),
            entry_id=body.get("id"),
            summary=str(body.get("summary") or ""),
            tags=list(body.get("tags") or []),
            source=str(body.get("source") or "api"),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        )
        return JSONResponse(content=entry.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.delete("/kb/entries/{namespace}/{kind}/{entry_id}")
async def control_kb_delete_entry(namespace: str, kind: str, entry_id: str):
    """Delete a KB entry by namespace, kind, and ID."""
    try:
        deleted = kb_store.delete(namespace, kind, entry_id)
        if not deleted:
            return JSONResponse(status_code=404, content={"error": "KB entry not found."})
        return JSONResponse(content={"ok": True, "deleted": f"{namespace}/{kind}/{entry_id}"})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/ingest/url")
async def control_kb_ingest_url(request: Request):
    """Fetch a public web page (SSRF-safe) and ingest it into the Knowledge Base."""
    try:
        body = await request.json()
        url = str(body.get("url") or "").strip()
        if not url:
            return JSONResponse(status_code=400, content={"error": "Field 'url' is required."})
        entry = await kb_ingest.ingest_web_url(
            url,
            namespace=str(body.get("namespace") or "web"),
            kind=str(body.get("kind") or "doc"),  # type: ignore[arg-type]
            tags=list(body.get("tags") or []),
            title=body.get("title"),
        )
        return JSONResponse(content=entry.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=502, content={"error": str(e)})


async def _ingest_local_path(request: Request) -> JSONResponse:
    """Shared handler for local file or directory ingestion (blocking `.env` & secret files)."""
    try:
        body = await request.json()
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            return JSONResponse(status_code=400, content={"error": "Field 'path' is required."})

        target = Path(raw_path).expanduser().resolve()
        kb_ingest.assert_safe_ingest_path(target)

        ns = str(body.get("namespace") or "core")
        kind = str(body.get("kind") or "doc")
        tags = list(body.get("tags") or [])
        if target.is_dir():
            entries = await asyncio.to_thread(kb_ingest.ingest_local_directory, target, namespace=ns, kind=kind, tags=tags)  # type: ignore[arg-type]
            return JSONResponse(content={"count": len(entries), "entries": [e.model_dump() for e in entries]})
        entry = await asyncio.to_thread(kb_ingest.ingest_local_file, target, namespace=ns, kind=kind, tags=tags, title=body.get("title"))  # type: ignore[arg-type]
        return JSONResponse(content=entry.model_dump())
    except PermissionError as e:
        return JSONResponse(status_code=403, content={"error": str(e)})
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/ingest/file")
async def control_kb_ingest_file(request: Request):
    """Ingest a local file (or directory) into the Knowledge Base."""
    return await _ingest_local_path(request)


@router.post("/kb/ingest/directory")
async def control_kb_ingest_directory(request: Request):
    """Ingest a local directory (e.g. a cloned repo folder) into the Knowledge Base."""
    return await _ingest_local_path(request)


@router.post("/kb/merge")
async def control_kb_merge(request: Request):
    """Merge or cherry-pick entries from one KB namespace into another (supports dry_run preview)."""
    try:
        body = await request.json()
        src = str(body.get("source_namespace") or "").strip()
        dst = str(body.get("target_namespace") or "").strip()
        if not src or not dst:
            return JSONResponse(status_code=400, content={"error": "'source_namespace' and 'target_namespace' are required."})
        res = kb_merge.merge_knowledge_bases(
            src,
            dst,
            kinds=body.get("kinds"),
            tags=body.get("tags"),
            entry_ids=body.get("entry_ids"),
            conflict_policy=body.get("conflict_policy", "skip"),
            dry_run=bool(body.get("dry_run", False)),
        )
        return JSONResponse(content=res)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/kb/openwebui/import")
async def control_kb_openwebui_import(request: Request):
    """Import Open WebUI tool/function/prompt JSON into the unified KB."""
    try:
        body = await request.json()
        payload = body.get("items", body) if isinstance(body, dict) else body
        ns = str(body.get("namespace", "openwebui")) if isinstance(body, dict) else "openwebui"
        entries = openwebui_sync.import_openwebui_payload(payload, namespace=ns)
        return JSONResponse(content={"imported": len(entries), "entries": [e.model_dump() for e in entries]})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/kb/openwebui/export")
async def control_kb_openwebui_export(namespace: str | None = None):
    """Export br.ai.n skills, tools & prompts in Open WebUI-importable JSON format."""
    return JSONResponse(content=openwebui_sync.export_to_openwebui_format(namespace=namespace))


@router.post("/kb/reindex")
async def control_kb_reindex():
    """Rebuild both SQLite FTS5 and CPU vector semantic indexes from disk."""
    count = await asyncio.to_thread(kb_store.rebuild_index)
    return JSONResponse(content={"ok": True, "reindexed": count})


@router.get("/memory")
async def control_memory_list_or_recall(
    q: str | None = None,
    category: str | None = None,
    include_untrusted: bool = False,
    limit: int = 15,
):
    """List or hybrid-recall personal & episodic memories."""
    if category and category not in VALID_MEMORY_CATEGORIES:
        return JSONResponse(status_code=400, content={"error": f"Invalid category '{category}'."})
    if q and q.strip():
        items = memory_store.recall(q, category=category, limit=limit, include_untrusted=include_untrusted)
    else:
        items = memory_store.list_all(category=category, include_untrusted=include_untrusted)[: max(1, min(limit, 50))]
    return JSONResponse(content={"count": len(items), "memories": [m.model_dump() for m in items]})


@router.post("/memory")
async def control_memory_remember(request: Request):
    """Store a typed personal/episodic memory (secrets automatically redacted)."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    try:
        item = memory_store.remember(
            str(body.get("content") or ""),
            category=str(body.get("category") or "fact"),  # type: ignore[arg-type]
            tags=list(body.get("tags") or []),
            provenance=str(body.get("provenance") or "owner"),  # type: ignore[arg-type]
            confidence=float(body.get("confidence", 1.0)),
            ttl_seconds=body.get("ttl_seconds"),
            memory_id=body.get("id"),
        )
        return JSONResponse(content=item.model_dump())
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})


@router.delete("/memory/{memory_id}")
async def control_memory_forget(memory_id: str):
    """Delete a stored personal/episodic memory by ID."""
    ok = memory_store.forget(memory_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": f"Memory '{memory_id}' not found."})
    return JSONResponse(content={"ok": True, "deleted": memory_id})
