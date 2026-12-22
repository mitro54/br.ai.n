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

from cortex.hippocampus.embeddings import (
    EmbeddingBackend,
    cosine_similarity,
    get_embedder,
    pack_vector,
    unpack_vector,
)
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
    """Filesystem + SQLite FTS5 + CPU-only Vector Hybrid Knowledge Base store."""

    def __init__(self, kb_dir: str | Path | None = None, *, embedder: EmbeddingBackend | None = None) -> None:
        self._explicit_dir = Path(os.path.expanduser(str(kb_dir))).resolve() if kb_dir is not None else None
        self._embedder = embedder

    def _active_embedder(self) -> EmbeddingBackend:
        return self._embedder if self._embedder is not None else get_embedder()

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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS kb_vectors (
                entry_key TEXT PRIMARY KEY,
                namespace TEXT NOT NULL,
                kind TEXT NOT NULL,
                backend TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vec BLOB NOT NULL
            )
            """
        )
        return conn

    @staticmethod
    def _entry_key(namespace: str, kind: str, entry_id: str) -> str:
        return f"{_slug(namespace, 'core')}/{kind}/{_slug(entry_id, 'entry')}"

    @staticmethod
    def _embed_text_for_entry(entry: KBEntry) -> str:
        tags_txt = " ".join(entry.tags)
        return f"{entry.title}\n{tags_txt}\n{entry.content[:2500]}".strip()

    def _index_entry(self, entry: KBEntry) -> None:
        key = self._entry_key(entry.namespace, entry.kind, entry.id)
        emb = self._active_embedder()
        vec = emb.embed(self._embed_text_for_entry(entry), is_query=False)
        blob = pack_vector(vec)
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts WHERE entry_key = ?", (key,))
            conn.execute(
                "INSERT INTO kb_fts (entry_key, namespace, kind, title, summary, tags, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, entry.namespace, entry.kind, entry.title, entry.summary, " ".join(entry.tags), entry.content),
            )
            conn.execute(
                """
                INSERT INTO kb_vectors (entry_key, namespace, kind, backend, dim, vec)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_key) DO UPDATE SET
                    namespace = excluded.namespace,
                    kind = excluded.kind,
                    backend = excluded.backend,
                    dim = excluded.dim,
                    vec = excluded.vec
                """,
                (key, entry.namespace, entry.kind, emb.name, len(vec), blob),
            )

    def _unindex_key(self, key: str) -> None:
        if not self.db_path.is_file():
            return
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts WHERE entry_key = ?", (key,))
            conn.execute("DELETE FROM kb_vectors WHERE entry_key = ?", (key,))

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
        """Rebuild the SQLite FTS5 + vector index from all JSON files on disk."""
        entries = self.list_entries()
        emb = self._active_embedder()
        with contextlib.closing(self._connect_db()) as conn, conn:
            conn.execute("DELETE FROM kb_fts")
            conn.execute("DELETE FROM kb_vectors")
            for entry in entries:
                key = self._entry_key(entry.namespace, entry.kind, entry.id)
                vec = emb.embed(self._embed_text_for_entry(entry), is_query=False)
                conn.execute(
                    "INSERT INTO kb_fts (entry_key, namespace, kind, title, summary, tags, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (key, entry.namespace, entry.kind, entry.title, entry.summary, " ".join(entry.tags), entry.content),
                )
                conn.execute(
                    "INSERT INTO kb_vectors (entry_key, namespace, kind, backend, dim, vec) VALUES (?, ?, ?, ?, ?, ?)",
                    (key, entry.namespace, entry.kind, emb.name, len(vec), pack_vector(vec)),
                )
        return len(entries)

    def search(
        self,
        query: str,
        *,
        namespace: str | None = None,
        kind: str | None = None,
        limit: int = 10,
        hybrid: bool = True,
    ) -> list[KBEntry]:
        """Hybrid SQLite FTS5 + CPU-vector Reciprocal Rank Fusion search across the KB."""
        clean_q = (query or "").strip()
        if not clean_q:
            return self.list_entries(namespace=namespace, kind=kind)[:limit]

        if not self.db_path.is_file():
            self.rebuild_index()

        cap = max(1, min(limit, 50))
        tokens = re.findall(r"\w+", clean_q, re.UNICODE)
        fts_keys: list[str] = []
        if tokens:
            fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:12])
            clauses = ["kb_fts MATCH ?"]
            params: list[Any] = [fts_expr]
            if namespace:
                clauses.append("namespace = ?")
                params.append(_slug(namespace))
            if kind:
                clauses.append("kind = ?")
                params.append(kind)
            params.append(cap * 2)
            sql = f"SELECT entry_key FROM kb_fts WHERE {' AND '.join(clauses)} ORDER BY rank LIMIT ?"
            with contextlib.closing(self._connect_db()) as conn:
                fts_keys = [r[0] for r in conn.execute(sql, params).fetchall()]

        vec_keys: list[str] = []
        if hybrid:
            emb = self._active_embedder()
            q_vec = emb.embed(clean_q, is_query=True)
            v_clauses: list[str] = ["backend = ?"]
            v_params: list[Any] = [emb.name]
            if namespace:
                v_clauses.append("namespace = ?")
                v_params.append(_slug(namespace))
            if kind:
                v_clauses.append("kind = ?")
                v_params.append(kind)
            v_sql = f"SELECT entry_key, vec FROM kb_vectors WHERE {' AND '.join(v_clauses)}"
            scored: list[tuple[float, str]] = []
            with contextlib.closing(self._connect_db()) as conn:
                for key, blob in conn.execute(v_sql, v_params).fetchall():
                    sim = cosine_similarity(q_vec, unpack_vector(blob))
                    if sim >= 0.14:
                        scored.append((sim, key))
            scored.sort(key=lambda item: item[0], reverse=True)
            vec_keys = [k for _, k in scored[: cap * 2]]

        # Reciprocal Rank Fusion (RRF) merges exact keyword hits and semantic hits smoothly
        rrf_scores: dict[str, float] = {}
        k_rrf = 60.0
        for rank, key in enumerate(fts_keys, start=1):
            rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (k_rrf + rank)
        for rank, key in enumerate(vec_keys, start=1):
            rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (k_rrf + rank)

        ranked_keys = [k for k, _ in sorted(rrf_scores.items(), key=lambda kv: kv[1], reverse=True)[:cap]]
        found: list[KBEntry] = []
        for key in ranked_keys:
            parts = key.split("/", 2)
            if len(parts) == 3:
                entry = self.get(parts[0], parts[1], parts[2])
                if entry is not None:
                    found.append(entry)
        return found


kb_store = KBStore()
