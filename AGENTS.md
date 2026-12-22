# AGENTS.md - Agent-Optimized Guide to `br.ai.n` (`cortex/`)

> Machine-first architecture contract for coding agents working on `br.ai.n` (`cortex/`).
> Companion index: `llms.txt` | Schemas: `docs/schemas/brain_config.schema.json`, `docs/schemas/project_state.schema.json`.

## 1. Repository Map (Neuroanatomical Layout)

| Path | Role | Key Exports / Entrypoints |
| :--- | :--- | :--- |
| `brain.toml` | Single non-secret settings file (Desktop = source of truth) | `[node]`, `[paths]`, `[hardware]`, `[models]`, `[routing]`, `[builder]`, `[paid_providers]` |
| `.env` | **ALL secrets only** (gitignored, `chmod 600`) | `*_API_KEY`, `WAKER_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS` |
| `orchestrator.py` | Thin backward-compatible Desktop ASGI shim | `app`, `create_app`, facade over `cortex.*` |
| `router.py` | Thin backward-compatible Pi Edge Router shim | `app`, `create_app`, facade over `cortex.edge.*` |
| `cortex/edge/` | Modular Pi always-on edge router: state/caches, WoL/SSH, triage, paid-on-Pi, routes | `state.py`, `wol.py`, `triage.py`, `forwarding.py`, `routes.py` |
| `cortex/app.py` | FastAPI composition root mounting routers + `/dashboard` | `app`, `create_app`, `lifespan` |
| `cortex/prefrontal/` | Leaf executive config, `.env` secret guard & write-only manager, runtime state | `config.py`, `secrets.py`, `state.py` |
| `cortex/brainstem/` | Hardware/autonomic controls: VRAM mutex, GGUF/VRAM scanner, ComfyUI, `gdm3`, `poweroff`, status | `vram.py`, `host.py`, `status.py`, `scanner.py` |
| `cortex/synapses/` | Local & paid model adapters, dynamic `models.dev`/API catalog & pricing | `registry.py`, `llamacpp.py`, `paid.py`, `catalog.py` |
| `cortex/thalamus/` | Routing policy matrix, triage, auto-escalation, SSE/NDJSON stream relay | `policy.py`, `escalation.py`, `triage.py`, `stream.py` |
| `cortex/cerebellum/` | Action Plans, checkpoints, LLM step executor, pluggable tool registry, swarms, live telemetry | `state.py`, `projects.py`, `planner.py`, `runner.py`, `executor.py`, `tools_registry.py`, `swarm.py`, `telemetry.py`, `templates.py`, `pipeline.py` |
| `cortex/hippocampus/` | Unified `kb/` + SQLite FTS5 & CPU ONNX/hash semantic vectors, episodic memory, SSRF-safe ingestion, Open WebUI KB & chat bridges, merge | `kb_store.py`, `embeddings.py`, `memory.py`, `kb_ingest.py`, `kb_merge.py`, `openwebui_sync.py`, `openwebui_chats.py`, `workspace.py` |
| `cortex/nerves/` | HTTP routers (`chat`, `control/*`, `internal`), tools + seamless approval resume, doctor, multimodal Pi Telegram bot | `chat.py`, `control/{host,routing,projects,kb,owui,swarm}.py`, `internal.py`, `tools.py`, `doctor.py`, `telegram_bot.py`, `telegram_media.py` |
| `dashboard/` | Modern 2026 Vite + React 19 + TS + Tailwind v4 SPA (served at `/dashboard`) | `npm run build` -> `dashboard/dist/` |
| `vscode-extension/` | VS Code sidebar visualizing `.brain/state.json` audits & controlling automations | `npm run compile` -> `vscode-extension/out/` |
| `installer/install.sh` | Cross-machine one-shot installer (`standalone`, `worker`, `pi`, `dev`) | `./installer/install.sh --help` |
| `tests/` | Automated unit + isolated E2E suites | `uv run python -m tests.run_all` |

## 2. Hard Invariants (Never Violate)

1. **Zero secrets in `brain.toml` or KB:** Every secret lives in `.env` and is referenced only by `*_env` name. `assert_no_inline_secrets()` and `assert_safe_ingest_path()` enforce this - never weaken them.
2. **Desktop is Source of Truth:** Pi Router only pulls sanitized read-only snapshots (`/api/v1/control/sync-snapshot`) and proxies mutations to Desktop.
3. **Single-GPU Safety:** Local GPU inference is serialized via `state.gpu_lock` and `swarm_local_concurrency=1`. Paid API calls bypass `gpu_lock` so they never thrash local VRAM.
4. **Active-Session Display Guard:** `stop_gui(force=False)` MUST check `loginctl` and refuse to kill `gdm3` if a real graphical user session (`Type=wayland|x11`, `Class=user`) is active.
5. **Path & SSRF Confinement:** All project file reads use `resolve_confined_path()`; all web fetches validate resolved DNS IPs on every redirect hop against private/loopback/link-local ranges.
6. **Backward Compatibility:** Keep `orchestrator.py` facade attributes aligned with `cortex.*` so all legacy scripts and tests stay green.

## 3. Verification Commands

```bash
uv run ruff check .
uv run python -m tests.run_all
uv run python scripts/generate_agent_docs.py
cd dashboard && npm run build
cd vscode-extension && npm run compile
```
