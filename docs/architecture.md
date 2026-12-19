# Architecture & Neuroanatomy (`cortex/`)

`br.ai.n` organizes every subsystem under `cortex/` using neuroanatomical module boundaries:

| Module | Role | Files |
| :--- | :--- | :--- |
| `cortex/app.py` | FastAPI composition root mounting routers and `/dashboard` | `app.py` |
| `cortex/prefrontal/` | Leaf executive config, `.env` secret guard & write-only manager, runtime state | `config.py`, `secrets.py`, `state.py` |
| `cortex/brainstem/` | Autonomic hardware controls: GPU/VRAM mutex, GGUF/VRAM auto-scanner, ComfyUI sweeping, `gdm3` start/stop, safe shutdown, live status | `vram.py`, `host.py`, `status.py`, `scanner.py` |
| `cortex/synapses/` | Local & paid model adapters and dynamic catalog/pricing engine | `registry.py`, `llamacpp.py`, `paid.py`, `catalog.py` |
| `cortex/thalamus/` | Routing policy matrix, triage, automatic escalation, SSE <-> NDJSON stream relay | `policy.py`, `escalation.py`, `triage.py`, `stream.py` |
| `cortex/cerebellum/` | Editable Action Plans, pauseable/checkpointed runner, LLM step executor, pluggable tool registry, live swarm telemetry, `projects/` adoption & promotion | `state.py`, `projects.py`, `planner.py`, `runner.py`, `executor.py`, `tools_registry.py`, `swarm.py`, `telemetry.py`, `templates.py`, `pipeline.py` |
| `cortex/hippocampus/` | Unified `kb/` (SQLite FTS5), SSRF-safe ingestion, Open WebUI KB & chat bridges, KB merge, workspace helpers | `kb_store.py`, `kb_ingest.py`, `kb_merge.py`, `openwebui_sync.py`, `openwebui_chats.py`, `workspace.py` |
| `cortex/nerves/` | External HTTP/SSE domain routers, chat commands, native tools, doctor, Pi Telegram bot | `chat.py`, `control/{host,routing,projects,kb,owui,swarm}.py`, `internal.py`, `tools.py`, `doctor.py`, `telegram_bot.py` |

## Desktop Source of Truth & Pi Sync
- `brain.toml`, `projects/`, and `kb/` live authoritatively on the Desktop PC.
- The always-on Raspberry Pi (`router.py`) periodically caches a sanitized snapshot from `GET /api/v1/control/sync-snapshot` (zero secrets) to serve model lists, status badges, and offline Wake-on-LAN.
