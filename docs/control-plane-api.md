# Control API (`/api/v1/control/*`)

All interfaces (Dashboard, Telegram, VS Code, and Pi Router) communicate through the same versioned Control API organized under `cortex/nerves/control/`. On the Raspberry Pi, `router.py` exposes a universal `/api/v1/control/{subpath:path}` REST + SSE reverse proxy so every Desktop endpoint automatically works via the Pi.

## Node Status, Config & Hardware (`control/host.py`)
- `GET /api/v1/control/status` - Online/Busy/Offline badge, active model, GPU VRAM/temp, `gdm3` mode
- `GET /api/v1/control/events` - Server-Sent Events (SSE) live status stream
- `GET /api/v1/control/config` - Sanitized `brain.toml` (boolean `secret_configured` flags only)
- `PATCH /api/v1/control/config` - Update `paths`, `hardware`, or `builder` (rejects inline secrets)
- `GET /api/v1/control/sync-snapshot` - Sanitized Desktop snapshot cached by the Pi Router
- `GET /api/v1/control/hardware/scan` - Live GPU + GGUF tensor/KV scan with Desktop GUI vs Headless `ctx_size` recommendations
- `GET /api/v1/control/host/gui` - Inspect `gdm3` & active graphical sessions
- `POST /api/v1/control/host/gui/start` - Start `gdm3` (turn screen back on)
- `POST /api/v1/control/host/gui/stop` - Stop `gdm3` (returns `409` if human desktop session is open unless `{"force": true}`)
- `POST /api/v1/control/host/vram/free` - Immediately unload active local LLM models and release ComfyUI GPU cache
- `POST /api/v1/control/host/shutdown` - Cleanly unload models and power off (returns `409` if building/busy unless `{"force": true}`)
- `GET /api/v1/control/body` & `POST /api/v1/control/body/invoke` - Inspect `hu.ma.n` Body attachment status and invoke attached organ capabilities via RPC
- `GET/POST/PUT /api/v1/control/human/{subpath}` - Allowlisted 24/7 proxy to `hu.ma.n` Action Policies, Approvals, Audit, and Organs (on Pi Hub or Desktop)
- `POST /api/v1/control/notify/telegram` - Send proactive owner text or `vo.ic.e` synthesized voice notes (auto-relays via Pi `POST /api/v1/relay/telegram` when Telegram secrets live on Pi)

## Routing, Dynamic Paid Catalogs & Write-Only Secrets (`control/routing.py`)
- `GET /api/v1/control/routing` - Subsystem policy matrix, per-subsystem model overrides, local & dynamically synced paid catalogs
- `PATCH /api/v1/control/routing` - Update policy tiers, per-subsystem local/paid models, provider base URLs, default models, or daily caps
- `POST /api/v1/control/providers/sync-all` - Force-refresh live model catalogs & pricing for all paid providers (`provider /models` -> `models.dev`)
- `GET /api/v1/control/providers/{provider_name}/models` - Fetch live model IDs for one provider
- `PUT /api/v1/control/secrets/{env_name}` - Write-only endpoint saving an allowlisted API key strictly to Desktop `.env` (`chmod 600`) and refreshing that provider's live catalog (never echoes key back)
- `DELETE /api/v1/control/secrets/{env_name}` - Clear an allowlisted API key from Desktop `.env`
- `GET /api/v1/control/spend` - Daily token & estimated USD spend vs daily budget caps
- `POST /api/v1/control/escalate` - Escalate a blocker to a paid model for a concise fix plan

## Projects, Workspace Adoption, Checkpoints & Promotion (`control/projects.py`)
- `GET /api/v1/control/projects` - List managed projects under `projects/` plus adopted external repositories
- `POST /api/v1/control/projects/adopt` - Adopt any existing local repository/workspace in place (creates `.brain/state.json` and links it)
- `GET /api/v1/control/projects/{name}/state` - Full `.brain/state.json`
- `GET /api/v1/control/projects/{name}/review` - Generate `CHECKPOINT_REVIEW.md` summarizing built files, next phase, and exact test command
- `POST /api/v1/control/projects/{name}/plan` - Generate editable Action Plan + selectable options
- `PATCH /api/v1/control/projects/{name}/plan` - Modify plan options, steps, phase checkpoint, or steering notes
- `POST /api/v1/control/projects/{name}/approve` - Approve & run up to checkpoint (`{"run_all": false}`)
- `POST /api/v1/control/projects/{name}/pause` - Pause cleanly & return exact state insights
- `POST /api/v1/control/projects/{name}/resume` - Resume paused/checkpointed build
- `POST /api/v1/control/projects/{name}/redirect` - Steer build direction at any moment
- `POST /api/v1/control/projects/{name}/promote` - Export verified project to host `export_dir`
- `POST /api/v1/control/projects/{name}/test` - Execute out-of-isolation tests (`uv run pytest`)

## Live Agent & Swarm Activity (`control/swarm.py`)
- `GET /api/v1/control/swarm/activity` - Instant JSON checkpoint snapshot of all active/recent agents & events (`?project=&limit=`)
- `GET /api/v1/control/swarm/events` - Live SSE stream pushing per-agent status cards & tool-call events (`?project=`)

## Unified Knowledge Base (`control/kb.py`)
- `GET /api/v1/control/kb` - List or SQLite FTS5 full-text search (`?q=&namespace=&kind=&tag=`)
- `POST /api/v1/control/kb/entries` - Create/update a `skill`, `tool`, `subagent`, `prompt`, or `doc`
- `DELETE /api/v1/control/kb/entries/{namespace}/{kind}/{entry_id}` - Remove entry
- `POST /api/v1/control/kb/ingest/url` - SSRF-safe web page ingestion
- `POST /api/v1/control/kb/ingest/file` & `POST /api/v1/control/kb/ingest/directory` - Local file or folder ingestion (blocks `.env` & secrets)
- `POST /api/v1/control/kb/merge` - Selective namespace merge (`kinds`, `tags`, `entry_ids`, `conflict_policy`, `dry_run`)
- `POST /api/v1/control/kb/openwebui/import` & `GET /api/v1/control/kb/openwebui/export` - Open WebUI tools/prompts bridge
- `POST /api/v1/control/kb/reindex` - Rebuild SQLite FTS5 + CPU vector semantic index
- `GET /api/v1/control/memory` - List or hybrid semantic recall over episodic & personal memories (`?q=&category=`)
- `POST /api/v1/control/memory` - Persist a secret-scrubbed personal/episodic memory with provenance and optional TTL
- `DELETE /api/v1/control/memory/{memory_id}` - Forget one stored memory by ID

## Open WebUI Chat Bridge (`control/owui.py`)
- `GET /api/v1/control/owui/status` - Bridge configuration status (`configured`, `openwebui_url`)
- `GET /api/v1/control/owui/chats` - List recent Open WebUI sidebar chats
- `GET /api/v1/control/owui/chats/{chat_id}` - Fetch ordered messages from an Open WebUI chat thread
- `POST /api/v1/control/owui/chat` - Send a project-aware chat turn synced to Open WebUI (with direct local fallback when `OPENWEBUI_API_KEY` is unset)
