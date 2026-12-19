"""Selective Knowledge Base merge & cherry-pick across namespaces with dry-run diff preview."""

from __future__ import annotations

from typing import Any, Literal

from cortex.hippocampus.kb_store import KBStore, _slug, kb_store

ConflictPolicy = Literal["skip", "overwrite", "rename"]


def merge_knowledge_bases(
    source_namespace: str,
    target_namespace: str,
    *,
    kinds: list[str] | None = None,
    tags: list[str] | None = None,
    entry_ids: list[str] | None = None,
    conflict_policy: ConflictPolicy = "skip",
    dry_run: bool = False,
    store: KBStore | None = None,
) -> dict[str, Any]:
    """Pull or merge selected KB items from `source_namespace` into `target_namespace`.

    Supports filtering by kind, tag, or explicit IDs, plus `dry_run=True` diff previews
    before writing anything to disk.
    """
    target_store = store or kb_store
    src_ns = _slug(source_namespace)
    dst_ns = _slug(target_namespace)
    if src_ns == dst_ns:
        raise ValueError("Source and target namespaces must be different.")

    kind_filter = set(kinds) if kinds else None
    tag_filter = {_slug(t) for t in tags} if tags else None
    id_filter = {_slug(i) for i in entry_ids} if entry_ids else None

    source_entries = target_store.list_entries(namespace=src_ns)
    selected = []
    for entry in source_entries:
        if kind_filter and entry.kind not in kind_filter:
            continue
        if tag_filter and not tag_filter.intersection(entry.tags):
            continue
        if id_filter and entry.id not in id_filter:
            continue
        selected.append(entry)

    added: list[str] = []
    overwritten: list[str] = []
    renamed: list[str] = []
    skipped: list[str] = []
    unchanged: list[str] = []

    for entry in selected:
        existing = target_store.get(dst_ns, entry.kind, entry.id)
        item_ref = f"{entry.kind}/{entry.id}"

        if existing is None:
            added.append(item_ref)
            if not dry_run:
                target_store.put(
                    title=entry.title,
                    content=entry.content,
                    kind=entry.kind,
                    namespace=dst_ns,
                    entry_id=entry.id,
                    summary=entry.summary,
                    tags=entry.tags,
                    source=f"merged:{src_ns}/{entry.kind}/{entry.id}",
                    metadata={**entry.metadata, "merged_from": src_ns},
                )
            continue

        if existing.content_hash == entry.content_hash:
            unchanged.append(item_ref)
            continue

        # Conflict: different content under same kind/id
        if conflict_policy == "skip":
            skipped.append(item_ref)
        elif conflict_policy == "overwrite":
            overwritten.append(item_ref)
            if not dry_run:
                target_store.put(
                    title=entry.title,
                    content=entry.content,
                    kind=entry.kind,
                    namespace=dst_ns,
                    entry_id=entry.id,
                    summary=entry.summary,
                    tags=entry.tags,
                    source=f"merged:{src_ns}/{entry.kind}/{entry.id}",
                    metadata={**entry.metadata, "merged_from": src_ns},
                )
        elif conflict_policy == "rename":
            new_id = f"{entry.id}-from-{src_ns}"
            renamed.append(f"{entry.kind}/{new_id}")
            if not dry_run:
                target_store.put(
                    title=f"{entry.title} ({src_ns})",
                    content=entry.content,
                    kind=entry.kind,
                    namespace=dst_ns,
                    entry_id=new_id,
                    summary=entry.summary,
                    tags=entry.tags,
                    source=f"merged:{src_ns}/{entry.kind}/{entry.id}",
                    metadata={**entry.metadata, "merged_from": src_ns},
                )

    return {
        "source_namespace": src_ns,
        "target_namespace": dst_ns,
        "dry_run": dry_run,
        "conflict_policy": conflict_policy,
        "matched": len(selected),
        "added": added,
        "overwritten": overwritten,
        "renamed": renamed,
        "skipped": skipped,
        "unchanged": unchanged,
    }
