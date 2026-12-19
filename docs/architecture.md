# Architecture & Neuroanatomy (`cortex/`)

`br.ai.n` organizes every subsystem by its neuroanatomical counterpart so it integrates cleanly into `hu.ma.n`:

| Module | Role | Files |
| :--- | :--- | :--- |
| `cortex/prefrontal/` | Executive config, `.env` secret guard, VRAM/GGUF auto-scanner, FastAPI app root | `app.py`, `config.py`, `secrets.py`, `scanner.py`, `state.py` |
| `cortex/brainstem/` | Autonomic hardware controls: GPU/VRAM mutex, ComfyUI sweeping, `gdm3` start/stop, safe shutdown, live status | `vram.py`, `host.py`, `status.py` |
| `cortex/synapses/` | Local & paid model adapters and unified catalog | `registry.py`, `llamacpp.py`, `paid.py` |
| `cortex/thalamus/` | Routing policy matrix, triage, automatic escalation, SSE <-> NDJSON stream relay | `policy.py`, `escalation.py`, `triage.py`, `stream.py` |
| `cortex/cerebellum/` | Editable Action Plans, pauseable/checkpointed runner, `projects/` promotion, `uv` templates, swarms | `state.py`, `projects.py`, `planner.py`, `runner.py`, `swarm.py`, `templates.py`, `pipeline.py` |
| `cortex/hippocampus/` | Unified `kb/` (SQLite FTS5), SSRF-safe ingestion, Open WebUI bridge, KB merge, workspace helpers | `kb_store.py`, `kb_ingest.py`, `kb_merge.py`, `openwebui_sync.py`, `workspace.py` |
| `cortex/nerves/` | External HTTP/SSE routers, chat commands, native tools, doctor, Pi Telegram bot | `chat.py`, `control.py`, `internal.py`, `tools.py`, `doctor.py`, `telegram_bot.py` |

## Desktop Source of Truth & Pi Sync
- `brain.toml`, `projects/`, and `kb/` live authoritatively on the Desktop PC.
- The always-on Raspberry Pi (`router.py`) periodically caches a sanitized snapshot from `GET /api/v1/control/sync-snapshot` (zero secrets) to serve model lists, status badges, and offline Wake-on-LAN.
