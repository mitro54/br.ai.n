"""Open WebUI <-> br.ai.n Knowledge Base import/export bridge for tools, functions & prompts."""

from __future__ import annotations

from typing import Any

from cortex.hippocampus.kb_store import KBEntry, KBStore, kb_store


def import_openwebui_payload(
    payload: dict[str, Any] | list[dict[str, Any]],
    *,
    namespace: str = "openwebui",
    store: KBStore | None = None,
) -> list[KBEntry]:
    """Import Open WebUI tool/function/prompt JSON objects into the unified `kb/` store.

    Accepts either a single object or a list of Open WebUI export objects.
    """
    target_store = store or kb_store
    items = payload if isinstance(payload, list) else [payload]
    imported: list[KBEntry] = []

    for item in items:
        if not isinstance(item, dict):
            continue

        # Detect Open WebUI prompt format (has `command` + `content`) vs tool/function (has `content` Python code)
        if "command" in item and "content" in item and "specs" not in item:
            cmd = str(item.get("command", "")).lstrip("/")
            title = str(item.get("title") or cmd or "Open WebUI Prompt")
            entry = target_store.put(
                title=title,
                content=str(item.get("content", "")),
                kind="prompt",
                namespace=namespace,
                entry_id=cmd or title,
                summary=f"Open WebUI prompt /{cmd}" if cmd else title,
                tags=["openwebui", "prompt"],
                source="openwebui:prompt",
                metadata={"command": item.get("command", "")},
            )
            imported.append(entry)
            continue

        # Open WebUI Tool / Function format
        tool_id = str(item.get("id") or item.get("name") or "openwebui_tool")
        title = str(item.get("name") or tool_id)
        code = str(item.get("content") or "")
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        desc = str(meta.get("description") or item.get("description") or f"Imported Open WebUI tool {title}")
        entry = target_store.put(
            title=title,
            content=code,
            kind="tool",
            namespace=namespace,
            entry_id=tool_id,
            summary=desc,
            tags=["openwebui", "tool"],
            source="openwebui:tool",
            metadata={
                "openwebui_id": tool_id,
                "specs": item.get("specs", []),
                "manifest": meta.get("manifest", {}),
            },
        )
        imported.append(entry)

    return imported


def export_to_openwebui_format(
    *,
    namespace: str | None = None,
    store: KBStore | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Export br.ai.n tools, skills, and prompts in Open WebUI-importable JSON format."""
    target_store = store or kb_store
    tools_out: list[dict[str, Any]] = []
    prompts_out: list[dict[str, Any]] = []

    for entry in target_store.list_entries(namespace=namespace):
        if entry.kind == "tool":
            tools_out.append({
                "id": entry.id,
                "name": entry.title,
                "content": entry.content,
                "meta": {
                    "description": entry.summary,
                    "manifest": entry.metadata.get("manifest", {"title": entry.title}),
                },
                "specs": entry.metadata.get("specs", []),
            })
        elif entry.kind in ("prompt", "skill"):
            prompts_out.append({
                "command": entry.metadata.get("command") or f"/{entry.id}",
                "title": entry.title,
                "content": entry.content,
            })

    return {"tools": tools_out, "prompts": prompts_out}
