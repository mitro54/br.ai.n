# Unified Knowledge Base (`kb/`) & Semantic / Episodic Memory

`cortex/hippocampus/` stores reusable `skill`, `tool`, `subagent`, `prompt`, and `doc` entries under `kb/<namespace>/<kind>/<id>.json` indexed by SQLite FTS5 + CPU-only semantic vectors (`kb/.index.sqlite`, WAL mode), alongside a dedicated secret-scrubbed episodic memory store (`memory.py`).

- **Hybrid FTS5 + Semantic Vector Search (`embeddings.py`):** Combines BM25 full-text matching with cosine vector similarity using either the optional local CPU-only ONNX embedder (`fastembed`, `0 MiB` GPU VRAM, installable via `uv sync --extra semantic` or the checkbox in `uv run human install`) or an automatic zero-dependency deterministic hash vector fallback.
- **Episodic & Personal Memory (`memory.py` & `/api/v1/control/memory`):** Stores preferences, decisions, and recurring facts with provenance, optional TTL expiration, and automatic secret redaction before saving. Accessible via REST (`GET/POST/DELETE /api/v1/control/memory`) and agent tools (`memory_save` / `memory_search`).
- **Shared Across the Whole System:** Accessible from Open WebUI / Telegram chat (`!kb`), the Web Dashboard, REST API, `BuildRunner` (`kb_search` / `kb_save` tools in `tools_registry.py`), and `cline-builder` via MCP (`brain_kb_search` / `brain_kb_save`).
- **SSRF-Safe & Secret-Safe Ingestion:**
  - **Web URLs (`POST /api/v1/control/kb/ingest/url`):** Validates resolved DNS IPs on every redirect hop against private, loopback, and link-local ranges.
  - **Local Files & Folders (`POST /api/v1/control/kb/ingest/file` or `/ingest/directory`):** Point to any local file or cloned repository subfolder directly from the Dashboard; automatically blocks `.env*`, `*secret*`, `*credential*`, `*.pem`/`*.key`, and restricted system paths (`/etc`, `.ssh`, `.aws`, etc.).
- **Selective Namespace Merge:** Pick source/target namespaces, filter by kind (`skill`, `tool`, `subagent`, `prompt`, `doc`) or cherry-pick individual entries, choose a conflict policy (`skip` / `overwrite` / `rename`), and inspect a `dry_run` preview diff before applying.
- **Open WebUI Sync:** Import/export Open WebUI tools, functions, and prompts (`POST /api/v1/control/kb/openwebui/import`, `GET /api/v1/control/kb/openwebui/export`).
