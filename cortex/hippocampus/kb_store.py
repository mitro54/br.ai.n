"""Unified `kb/` Knowledge Base & Capability Registry with SQLite FTS5 indexing.

Stores skills, tools, subagents, prompts, and ingested reference documents in a
Git-friendly, path-confined filesystem hierarchy:

    kb/
      .index.sqlite           # Rebuilt/updated automatically (gitignored)
      <namespace>/
        skill/<id>.json
        tool/<id>.json
        subagent/<id>.json
        prompt/<id>.json
        doc/<id>.json
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from cortex.prefrontal.config import get_config

KBKind = Literal["skill", "tool", "subagent", "prompt", "doc"]
VALID_KB_KINDS = frozenset({"skill", "tool", "subagent", "prompt", "doc"})


def _slug(val: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", (val or "").strip().lower()).strip(".-_")
    return (cleaned or fallback)[:80]


class KBEntry(BaseModel):
    """Canonical record stored in the unified br.ai.n Knowledge Base."""

    id: str
    namespace: str = "core"
    kind: KBKind = "doc"
    title: str
    summary: str = ""
    content: str
    tags: list[str] = Field(default_factory=list)
    source: str = "manual"
    metadata: dict[str, Any] = Field(default_factory=dict)
    content_hash: str = ""
    created_at: int = Field(default_factory=lambda: int(time.time()))
    updated_at: int = Field(default_factory=lambda: int(time.time()))

    def compute_hash(self) -> str:
        payload = f"{self.kind}:{self.title}:{self.content}".encode("utf-8", errors="replace")
        return hashlib.sha256(payload).hexdigest()[:16]


class KBStore:
    """Filesystem + SQLite FTS5 backed Knowledge Base store."""

    def __init__(self, kb_dir: str | Path | None = None) -> None:
        self._explicit_dir = Path(os.path.expanduser(str(kb_dir))).resolve() if kb_dir is not None else None

    @property
    def root(self) -> Path:
        if self._explicit_dir is not None:
            r = self._explicit_dir
        else:
            cfg = get_config()
            r = Path(os.path.expanduser(cfg.paths.kb_dir)).resolve()
        r.mkdir(parents=True, exist_ok=True)
        return r

    @property
    def db_path(self) -> Path:
        return self.root / ".index.sqlite"

    def _entry_path(self, namespace: str, kind: str, entry_id: str) -> Path:
        ns = _slug(namespace, "core")
        if kind not in VALID_KB_KINDS:
            raise ValueError(f"Invalid KB kind '{kind}'. Valid: {sorted(VALID_KB_KINDS)}")
        eid = _slug(entry_id, "entry")
        target = (self.root / ns / kind / f"{eid}.json").resolve()
        if os.path.commonpath([str(self.root), str(target)]) != str(self.root):
            raise ValueError("KB entry path escapes KB root.")
        return target

    def _connect_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                entry_key UNINDEXED,
                namespace,
                kind,
                title,
                summary,
                tags,
                content
            )
            """
        )
        return conn

    @staticmethod
    def _entry_key(namespace: str, kind: str, entry_id: str) -> str:
        return f"{_slug(namespace, 'core')}/{kind}/{_slug(entry_id, 'entry')}"

    def _index_entry(self, entry: KBEntry) -> None:
        key = self._entry_key(entry.namespace, entry.kind, entry.id)
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts WHERE entry_key = ?", (key,))
            conn.execute(
                "INSERT INTO kb_fts (entry_key, namespace, kind, title, summary, tags, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, entry.namespace, entry.kind, entry.title, entry.summary, " ".join(entry.tags), entry.content),
            )

    def _unindex_key(self, key: str) -> None:
        if not self.db_path.is_file():
            return
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts WHERE entry_key = ?", (key,))

    def put(
        self,
        *,
        title: str,
        content: str,
        kind: KBKind = "doc",
        namespace: str = "core",
        entry_id: str | None = None,
        summary: str = "",
        tags: list[str] | None = None,
        source: str = "manual",
        metadata: dict[str, Any] | None = None,
    ) -> KBEntry:
        """Create or update a KB entry atomically and refresh the FTS5 index."""
        ns = _slug(namespace, "core")
        eid = _slug(entry_id or title, "entry")
        path = self._entry_path(ns, kind, eid)
        path.parent.mkdir(parents=True, exist_ok=True)

        now = int(time.time())
        created_at = now
        if path.is_file():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                created_at = int(existing.get("created_at", now))
            except (OSError, ValueError):
                pass

        entry = KBEntry(
            id=eid,
            namespace=ns,
            kind=kind,
            title=title.strip(),
            summary=(summary or content[:200]).strip(),
            content=content,
            tags=sorted({_slug(t) for t in (tags or []) if t.strip()}),
            source=source,
            metadata=metadata or {},
            created_at=created_at,
            updated_at=now,
        )
        entry.content_hash = entry.compute_hash()

        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entry.model_dump(), indent=2), encoding="utf-8")
        tmp.replace(path)

        self._index_entry(entry)
        return entry

    def get(self, namespace: str, kind: str, entry_id: str) -> KBEntry | None:
        path = self._entry_path(namespace, kind, entry_id)
        if not path.is_file():
            return None
        try:
            return KBEntry.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def delete(self, namespace: str, kind: str, entry_id: str) -> bool:
        path = self._entry_path(namespace, kind, entry_id)
        key = self._entry_key(namespace, kind, entry_id)
        self._unindex_key(key)
        if path.is_file():
            path.unlink()
            return True
        return False

    def list_namespaces(self) -> list[str]:
        namespaces: list[str] = []
        for child in sorted(self.root.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                namespaces.append(child.name)
        return namespaces

    def list_entries(
        self,
        *,
        namespace: str | None = None,
        kind: str | None = None,
        tag: str | None = None,
    ) -> list[KBEntry]:
        """List KB entries optionally filtered by namespace, kind, and/or tag."""
        results: list[KBEntry] = []
        ns_dirs = [self.root / _slug(namespace)] if namespace else [
            d for d in sorted(self.root.iterdir()) if d.is_dir() and not d.name.startswith(".")
        ]
        target_tag = _slug(tag) if tag else None

        for ns_dir in ns_dirs:
            if not ns_dir.is_dir():
                continue
            kind_dirs = [ns_dir / kind] if kind else [d for d in sorted(ns_dir.iterdir()) if d.is_dir()]
            for k_dir in kind_dirs:
                if not k_dir.is_dir() or k_dir.name not in VALID_KB_KINDS:
                    continue
                for fpath in sorted(k_dir.glob("*.json")):
                    try:
                        entry = KBEntry.model_validate(json.loads(fpath.read_text(encoding="utf-8")))
                        if target_tag and target_tag not in entry.tags:
                            continue
                        results.append(entry)
                    except (OSError, ValueError):
                        continue
        return results

    def rebuild_index(self) -> int:
        """Rebuild the SQLite FTS5 index from all JSON files on disk."""
        entries = self.list_entries()
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts")
            for entry in entries:
                key = self._entry_key(entry.namespace, entry.kind, entry.id)
                conn.execute(
                    "INSERT INTO kb_fts (entry_key, namespace, kind, title, summary, tags, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (key, entry.namespace, entry.kind, entry.title, entry.summary, " ".join(entry.tags), entry.content),
                )
        return len(entries)

    def search(
        self,
        query: str,
        *,
        namespace: str | None = None,
        kind: str | None = None,
        limit: int = 10,
    ) -> list[KBEntry]:
        """Full-text search across the KB using SQLite FTS5 (safe tokenization)."""
        tokens = re.findall(r"[a-zA-Z0-9_]+", query or "")
        if not tokens:
            return self.list_entries(namespace=namespace, kind=kind)[:limit]

        if not self.db_path.is_file():
            self.rebuild_index()

        fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:12])
        clauses = ["kb_fts MATCH ?"]
        params: list[Any] = [fts_expr]
        if namespace:
            clauses.append("namespace = ?")
            params.append(_slug(namespace))
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        params.append(max(1, min(limit, 50)))

        sql = f"SELECT entry_key FROM kb_fts WHERE {' AND '.join(clauses)} ORDER BY rank LIMIT ?"
        keys: list[str] = []
        with contextlib.closing(self._connect_db()) as conn:
            rows = conn.execute(sql, params).fetchall()
            keys = [r[0] for r in rows]

        found: list[KBEntry] = []
        for key in keys:
            parts = key.split("/", 2)
            if len(parts) == 3:
                entry = self.get(parts[0], parts[1], parts[2])
                if entry is not None:
                    found.append(entry)
        return found


kb_store = KBStore()
