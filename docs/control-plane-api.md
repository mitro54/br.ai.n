# Control Plane API (`/api/v1/control/*`)

All interfaces (Dashboard, Telegram, VS Code, and Pi Router) communicate through the same versioned Control Plane API.

## Node Status, Config & Hardware
- `GET /api/v1/control/status` — Online/Busy/Offline badge, active model, GPU VRAM/temp, `gdm3` mode
- `GET /api/v1/control/events` — Server-Sent Events (SSE) live status stream
- `GET /api/v1/control/config` — Sanitized `brain.toml` (boolean `secret_configured` flags only)
- `PATCH /api/v1/control/config` — Update `paths`, `hardware`, or `builder` (rejects inline secrets)
- `GET /api/v1/control/sync-snapshot` — Sanitized Desktop snapshot cached by the Pi Router
- `GET /api/v1/control/hardware/scan` — Live GPU + GGUF tensor/KV scan with Desktop GUI vs Headless `ctx_size` recommendations
- `GET /api/v1/control/host/gui` — Inspect `gdm3` & active graphical sessions
- `POST /api/v1/control/host/gui/start` — Start `gdm3` (turn screen back on)
- `POST /api/v1/control/host/gui/stop` — Stop `gdm3` (returns `409` if human desktop session is open unless `{"force": true}`)
- `POST /api/v1/control/host/shutdown` — Cleanly unload models and power off (returns `409` if building/busy unless `{"force": true}`)

## Routing, Paid Models & Escalation
- `GET /api/v1/control/routing` — Subsystem policy matrix & paid provider status
- `PATCH /api/v1/control/routing` — Update policy tiers or enable/disable paid providers
- `GET /api/v1/control/spend` — Daily token & USD spend vs daily budget caps
- `POST /api/v1/control/escalate` — Escalate a blocker to a paid model for a concise fix plan

## Projects, Action Plans, Checkpoints & Promotion
- `GET /api/v1/control/projects` — List managed projects under `projects/`
- `GET /api/v1/control/projects/{name}/state` — Full `.brain/state.json`
- `POST /api/v1/control/projects/{name}/plan` — Generate editable Action Plan + user options
- `PATCH /api/v1/control/projects/{name}/plan` — Modify plan options, steps, phase checkpoint, or steering notes
- `POST /api/v1/control/projects/{name}/approve` — Approve & run up to checkpoint (`{"run_all": false}`)
- `POST /api/v1/control/projects/{name}/pause` — Pause cleanly & return state insights
- `POST /api/v1/control/projects/{name}/resume` — Resume paused/checkpointed build
- `POST /api/v1/control/projects/{name}/redirect` — Steer build direction at any moment
- `POST /api/v1/control/projects/{name}/promote` — Export verified project out of isolation to main PC
- `POST /api/v1/control/projects/{name}/test` — Execute out-of-isolation `uv run pytest`

## Unified Knowledge Base
- `GET /api/v1/control/kb` — List or SQLite FTS5 full-text search (`?q=&namespace=&kind=&tag=`)
- `POST /api/v1/control/kb/entries` — Create/update a `skill`, `tool`, `subagent`, `prompt`, or `doc`
- `DELETE /api/v1/control/kb/entries/{namespace}/{kind}/{entry_id}` — Remove entry
- `POST /api/v1/control/kb/ingest/url` — SSRF-safe web page ingestion
- `POST /api/v1/control/kb/ingest/file` — Local file/directory ingestion (blocks secrets & restricted dirs)
- `POST /api/v1/control/kb/merge` — Selective namespace merge with `dry_run` preview
- `POST /api/v1/control/kb/openwebui/import` & `GET /api/v1/control/kb/openwebui/export` — Open WebUI tools/prompts bridge
