"""Structured Episodic & Personal Fact Memory (`cortex.hippocampus.memory`).

Stores typed user preferences, facts, decisions, project notes, and episodes inside
the unified `kb/` (`namespace="memory"`) with:
  - Provenance tracking (`owner` | `inferred` | `untrusted_external`)
  - Confidence scores & optional TTL expiry (`expires_at`)
  - Automatic secret redaction before persistence
  - Hybrid FTS5 + semantic vector recall strictly excluding `untrusted_external` items from system prompts
"""

from __future__ import annotations

import math
import secrets
import time
from typing import Literal

from pydantic import BaseModel, Field

from cortex.hippocampus.kb_store import KBEntry, KBStore, kb_store
from cortex.prefrontal.secrets import redact_secrets_in_text

MemoryCategory = Literal["preference", "fact", "decision", "project_note", "episode"]
MemoryProvenance = Literal["owner", "inferred", "untrusted_external"]

VALID_MEMORY_CATEGORIES = frozenset({"preference", "fact", "decision", "project_note", "episode"})
VALID_MEMORY_PROVENANCE = frozenset({"owner", "inferred", "untrusted_external"})
MEMORY_NAMESPACE = "memory"
DEFAULT_EPISODE_TTL_SECONDS = 30 * 86400  # 30-day automatic rolling expiry for short-term episodes
MAX_EPISODE_COUNT = 200
MAX_DURABLE_COUNT = 500


def _normalized_token_set(text: str) -> set[str]:
    return {t for t in "".join(c if c.isalnum() else " " for c in text.lower()).split() if len(t) > 2}


def _jaccard_similarity(a: str, b: str) -> float:
    sa, sb = _normalized_token_set(a), _normalized_token_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


class MemoryItem(BaseModel):
    """One structured personal/episodic memory record."""

    id: str
    category: MemoryCategory = "fact"
    content: str
    tags: list[str] = Field(default_factory=list)
    provenance: MemoryProvenance = "owner"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    created_at: int = Field(default_factory=lambda: int(time.time()))
    updated_at: int = Field(default_factory=lambda: int(time.time()))
    expires_at: int | None = None

    def is_expired(self, *, now: int | None = None) -> bool:
        if self.expires_at is None:
            return False
        ts = int(time.time()) if now is None else now
        return ts >= self.expires_at


class MemoryStore:
    """High-level episodic and personal fact memory backed by `KBStore` hybrid FTS5 + vector search."""

    def __init__(self, store: KBStore | None = None) -> None:
        self._store = store or kb_store

    @staticmethod
    def _entry_to_memory(entry: KBEntry) -> MemoryItem:
        meta = entry.metadata or {}
        cat = str(meta.get("category", "fact"))
        if cat not in VALID_MEMORY_CATEGORIES:
            cat = "fact"
        prov = str(meta.get("provenance", "owner"))
        if prov not in VALID_MEMORY_PROVENANCE:
            prov = "owner"
        exp_raw = meta.get("expires_at")
        expires_at = int(exp_raw) if isinstance(exp_raw, (int, float)) else None
        user_tags = [t for t in entry.tags if not t.startswith(("mem-", "prov-"))]
        return MemoryItem(
            id=entry.id,
            category=cat,  # type: ignore[arg-type]
            content=entry.content,
            tags=user_tags,
            provenance=prov,  # type: ignore[arg-type]
            confidence=max(0.0, min(1.0, float(meta.get("confidence", 1.0)))),
            created_at=entry.created_at,
            updated_at=entry.updated_at,
            expires_at=expires_at,
        )

    def remember(
        self,
        content: str,
        *,
        category: MemoryCategory = "fact",
        tags: list[str] | None = None,
        provenance: MemoryProvenance = "owner",
        confidence: float = 1.0,
        ttl_seconds: int | None = None,
        memory_id: str | None = None,
        dedup: bool = True,
    ) -> MemoryItem:
        """Persist a secret-scrubbed personal/episodic memory with provenance, auto-TTL rotation & dedup."""
        if category not in VALID_MEMORY_CATEGORIES:
            raise ValueError(f"Invalid memory category '{category}'.")
        if provenance not in VALID_MEMORY_PROVENANCE:
            raise ValueError(f"Invalid memory provenance '{provenance}'.")
        cleaned = redact_secrets_in_text((content or "").strip())
        if not cleaned:
            raise ValueError("Memory content must not be empty.")
        if len(cleaned) > 4000:
            cleaned = cleaned[:4000]

        if not math.isfinite(float(confidence)):
            raise ValueError("Memory confidence must be a finite number.")
        if ttl_seconds is not None and int(ttl_seconds) < 0:
            raise ValueError("Memory ttl_seconds must be non-negative.")

        now = int(time.time())
        effective_ttl = ttl_seconds
        if effective_ttl is None and category == "episode":
            effective_ttl = DEFAULT_EPISODE_TTL_SECONDS
        expires_at = (now + int(effective_ttl)) if (effective_ttl is not None and int(effective_ttl) > 0) else None

        # Contradiction/duplicate supersede on trusted durable memories ONLY!
        # CRITICAL SECURITY INVARIANT: untrusted_external MUST NEVER overwrite an owner/inferred memory via dedup!
        mid = memory_id
        if mid is None and dedup and provenance != "untrusted_external" and category in ("preference", "fact", "decision"):
            existing = self.list_all(category=category, include_untrusted=False, now=now)
            for item in existing:
                if _jaccard_similarity(item.content, cleaned) >= 0.72:
                    mid = item.id
                    break
        mid = mid or f"mem-{secrets.token_hex(5)}"

        all_tags = [*(tags or []), f"mem-{category}", f"prov-{provenance}"]
        entry = self._store.put(
            title=f"[{category}] {cleaned[:72]}",
            content=cleaned,
            kind="doc",
            namespace=MEMORY_NAMESPACE,
            entry_id=mid,
            summary=cleaned[:180],
            tags=all_tags,
            source=f"memory:{provenance}",
            metadata={
                "category": category,
                "provenance": provenance,
                "confidence": round(max(0.0, min(1.0, float(confidence))), 3),
                "expires_at": expires_at,
            },
        )
        self.enforce_retention_caps(now=now)
        return self._entry_to_memory(entry)

    def enforce_retention_caps(
        self,
        *,
        max_episodes: int = MAX_EPISODE_COUNT,
        max_durable: int = MAX_DURABLE_COUNT,
        now: int | None = None,
    ) -> int:
        """Deterministically prune expired TTL items and rotate oldest memories past rolling caps."""
        ts = int(time.time()) if now is None else now
        removed = self.prune_expired(now=ts)
        episodes = self.list_all(category="episode", include_untrusted=True, now=ts)
        if len(episodes) > max_episodes:
            for old in episodes[max_episodes:]:
                if self.forget(old.id):
                    removed += 1
        durable = [
            m for m in self.list_all(include_untrusted=True, now=ts)
            if m.category != "episode"
        ]
        if len(durable) > max_durable:
            for old in durable[max_durable:]:
                if self.forget(old.id):
                    removed += 1
        return removed

    def consolidate_episodes(self, *, min_repeats: int = 2, now: int | None = None) -> list[dict[str, object]]:
        """Identify recurring episode clusters suitable for durable memory promotion or `he.ar.t` scheduling."""
        episodes = self.list_all(category="episode", include_untrusted=False, now=now)
        clusters: list[list[MemoryItem]] = []
        for ep in episodes:
            placed = False
            for cl in clusters:
                if _jaccard_similarity(ep.content, cl[0].content) >= 0.45:
                    cl.append(ep)
                    placed = True
                    break
            if not placed:
                clusters.append([ep])
        proposals: list[dict[str, object]] = []
        for cl in clusters:
            if len(cl) >= min_repeats:
                proposals.append(
                    {
                        "count": len(cl),
                        "representative": cl[0].content,
                        "episode_ids": [m.id for m in cl],
                        "suggestion": f"Repeated {len(cl)}x recently - consider saving as a durable preference or adding a he.ar.t schedule/watcher.",
                    }
                )
        return proposals

    def forget(self, memory_id: str) -> bool:
        """Delete a memory record by ID."""
        return self._store.delete(MEMORY_NAMESPACE, "doc", memory_id)

    def list_all(
        self,
        *,
        category: str | None = None,
        include_expired: bool = False,
        include_untrusted: bool = True,
        now: int | None = None,
    ) -> list[MemoryItem]:
        entries = self._store.list_entries(namespace=MEMORY_NAMESPACE, kind="doc")
        items: list[MemoryItem] = []
        for entry in entries:
            item = self._entry_to_memory(entry)
            if not include_expired and item.is_expired(now=now):
                continue
            if not include_untrusted and item.provenance == "untrusted_external":
                continue
            if category and item.category != category:
                continue
            items.append(item)
        items.sort(key=lambda m: m.updated_at, reverse=True)
        return items

    def prune_expired(self, *, now: int | None = None) -> int:
        """Delete expired TTL memories from disk and index."""
        removed = 0
        for item in self.list_all(include_expired=True, include_untrusted=True):
            if item.is_expired(now=now) and self.forget(item.id):
                removed += 1
        return removed

    def recall(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = 6,
        include_untrusted: bool = False,
        now: int | None = None,
    ) -> list[MemoryItem]:
        """Hybrid semantic + keyword recall over personal memories (excludes expired & untrusted by default)."""
        cap = max(1, min(limit, 30))
        if not (query or "").strip():
            return self.list_all(category=category, include_untrusted=include_untrusted, now=now)[:cap]

        hits = self._store.search(query, namespace=MEMORY_NAMESPACE, kind="doc", limit=cap * 3, hybrid=True)
        out: list[MemoryItem] = []
        for entry in hits:
            item = self._entry_to_memory(entry)
            if item.is_expired(now=now):
                continue
            if not include_untrusted and item.provenance == "untrusted_external":
                continue
            if category and item.category != category:
                continue
            out.append(item)
            if len(out) >= cap:
                break
        return out

    def build_recall_prompt_block(
        self,
        query: str,
        *,
        limit: int = 5,
        max_chars: int = 1200,
    ) -> str:
        """Build a compact, trusted-only `[br.ai.n MEMORY]` block safe for system prompt injection."""
        import re

        items = self.recall(query, limit=limit, include_untrusted=False)
        if not items:
            return ""
        lines = ["[br.ai.n MEMORY]"]
        used = len(lines[0]) + 20
        for item in items:
            # Flatten control chars/newlines and neutralize system prompt delimiter tags
            safe_content = re.sub(r"[\x00-\x1f\x7f]+", " ", item.content)
            safe_content = re.sub(
                r"\[/?(?:br\.ai\.n|hu\.ma\.n|system)[^\]]*\]",
                "[redacted-tag]",
                safe_content,
                flags=re.IGNORECASE,
            ).strip()
            line = f"- ({item.category}, {item.provenance}) {safe_content}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if len(lines) == 1:
            return ""
        lines.append("[/br.ai.n MEMORY]")
        return "\n".join(lines)


memory_store = MemoryStore()
