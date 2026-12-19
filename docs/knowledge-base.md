# Unified Knowledge Base (`kb/`)

`cortex/hippocampus/` stores reusable `skill`, `tool`, `subagent`, `prompt`, and `doc` entries under `kb/<namespace>/<kind>/<id>.json` indexed by SQLite FTS5 (`kb/.index.sqlite`, WAL mode).

- **Shared Across the Whole System:** Accessible from Open WebUI / Telegram chat (`!kb`), Dashboard, REST API, and directly inside `cline-builder` via MCP (`brain_kb_search` and `brain_kb_save`).
- **SSRF-Safe & Secret-Safe Ingestion:** Web ingestion validates resolved DNS IPs on every redirect hop; file/directory ingestion blocks `.env*`, `*secret*`, `*credential*`, `*.pem`/`*.key`, and restricted system paths (`/etc`, `.ssh`, `.aws`, etc.).
- **Open WebUI Sync & Selective Merge:** Import/export Open WebUI tools and prompts, and merge selected namespaces with `dry_run=true` previews and `skip` / `overwrite` / `rename` conflict strategies.
