# br.ai.n

[![CI](https://github.com/mitro54/br.ai.n/actions/workflows/ci.yml/badge.svg)](https://github.com/mitro54/br.ai.n/actions/workflows/ci.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)

Bob the Builder, Bob Ross or even Uncle Bob, any way works. If you truly want to, Bob can also be your br.ai.n; a fully autonomous software factory just from a conversation, all locally.

**br.ai.n** is a modular local and hybrid AI orchestration system built around **Bob** (`cortex/`). It runs on a single NVIDIA GPU (24 GB+ VRAM) with an optional always-on Raspberry Pi edge router, combining local inference (`llama.cpp`, Ollama, LM Studio) with dynamically synced paid cloud providers, checkpointed software build pipelines, a shared Knowledge Base, and multiple interfaces.

---

## Key Capabilities

- **Modular Core (`cortex/`):** Strict acyclic 7-layer architecture (`prefrontal`, `brainstem`, `synapses`, `thalamus`, `cerebellum`, `hippocampus`, `nerves`) with `cortex/app.py` as composition root.
- **Desktop Source of Truth & `.env`-Only Secrets:** All settings live in [`brain.toml`](brain.toml); all API keys and tokens live strictly in `.env` (`chmod 600`) with active inline-secret rejection and write-only Dashboard key entry.
- **Hybrid Local + Dynamic Paid Routing:** Single-GPU mutex safety (`gpu_lock`), KV-cache-preserving context compaction, VRAM/GGUF context auto-scanner, and per-subsystem routing (`local_only` / `auto_escalate` / `paid_only`) with zero hardcoded cloud model lists (live provider `/models` API -> `models.dev` -> local cache).
- **Checkpointed Builds & Subagent Swarms:** Editable Action Plans with selectable options, Phase 1 checkpoints, pause/redirect/resume at any moment, live SSE agent activity feed, pluggable `ToolRegistry`, provider-aware sequential/parallel swarms, external git repo adoption, and host promotion.
- **Unified Knowledge Base & Semantic/Episodic Memory (`kb/`):** Shared skills, tools, subagents, prompts, docs, and personal episodic memories backed by SQLite FTS5 + hybrid CPU-only ONNX (`fastembed`) / hash vector search, SSRF/secret-safe web & local folder ingestion, selective namespace merge with dry-run diff previews, and Open WebUI tool/prompt sync.
- **Multiple Interfaces:**
  - **Web Dashboard (`/dashboard`)** - Vite + React 19 + TypeScript + Tailwind v4 (Routing & Paid Models, drag-and-drop `hu.ma.n` Permissions Board & live approvals, Automation & Mind for `he.ar.t` / Skills / Reflection / MCP Connectors, Checkpointed Builds, KB & Personal/Episodic Memory, Settings & Hardware)
  - **Open WebUI** - Full chat, web search (SearXNG), RAG, and ComfyUI image generation
  - **Telegram Bot (Pi-hosted)** - Multi-model text + inbound multimodal chat (voice notes via `vo.ic.e` STT/TTS, photos via vision model, PDF/text/code document ingestion to `kb/`), host/build controls, proactive alerts, and optional Open WebUI chat/tool sync
  - **VS Code Extension (`vscode-extension/`)** - Live `.brain/state.json` audit tree, Action Plan controls, arbitrary repo adoption, and Open WebUI-synced Project Chat sidebar

---

## Quick Start

### 1. One-Shot Cross-Machine Installer
```bash
./installer/install.sh
# Or non-interactive profiles:
./installer/install.sh --profile standalone --non-interactive
./installer/install.sh --profile worker --non-interactive
./installer/install.sh --profile pi --non-interactive
./installer/install.sh --profile dev --non-interactive
```

### 2. Launch Services
| Deployment | Command | Access URLs |
| :--- | :--- | :--- |
| **Desktop GPU Worker** | `./start_desktop.sh` | Dashboard: `http://<desktop-ip>:8000/dashboard` |
| **Standalone (1-PC)** | `./start_standalone.sh` | Open WebUI: `:3000` · Dashboard: `:8000/dashboard` |
| **Raspberry Pi Router** | `./start_router.sh` | Open WebUI: `http://<pi-ip>:3000` · Dashboard: `http://<pi-ip>:8001/dashboard` |
| **Raspberry Pi Telegram Bot** | `./start_telegram.sh` | See [Telegram Bot Setup](docs/telegram-setup.md) |

---

## Repository Map

```text
br.ai.n/
├── brain.toml             # Unified non-secret configuration (Desktop = source of truth)
├── .env                   # ALL secrets only (gitignored, chmod 600)
├── orchestrator.py        # Thin Desktop ASGI entrypoint (facade over cortex/)
├── router.py              # Thin Pi Edge Router entrypoint (facade over cortex/edge/)
├── cortex/                # Modular 7-layer backend core (strict DAG) + Pi edge package
│   ├── app.py             # FastAPI composition root
│   ├── edge/              # Pi edge router: state.py, wol.py, triage.py, forwarding.py, routes.py
│   ├── prefrontal/        # config.py, secrets.py, http_guard.py, state.py
│   ├── brainstem/         # vram.py, host.py, status.py, scanner.py
│   ├── synapses/          # registry.py, llamacpp.py, paid.py, catalog.py, model_bench.py
│   ├── thalamus/          # policy.py, escalation.py, triage.py, stream.py
│   ├── cerebellum/        # state.py, projects.py, planner.py, runner.py, executor.py, tools_registry.py, swarm.py, telemetry.py, templates.py, pipeline.py
│   ├── hippocampus/       # kb_store.py, embeddings.py, memory.py, kb_ingest.py, kb_merge.py, openwebui_sync.py, openwebui_chats.py, workspace.py
│   └── nerves/            # chat.py, control/{host,routing,projects,kb,owui,swarm}.py, internal.py, tools.py, doctor.py, telegram_bot.py, telegram_media.py
├── dashboard/             # Vite + React 19 + TS + Tailwind v4 SPA (/dashboard)
├── vscode-extension/      # VS Code Activity Bar extension (audit, automations & Project Chat)
├── cline-builder/         # Docker-sandboxed autonomous builder + MCP server
├── installer/install.sh   # Standardized cross-machine installer
├── docs/                  # Zensical documentation site (zensical.toml)
└── tests/                 # Automated unit & isolated ASGI E2E test suites
```

---

## Documentation

Full guides, API references, and setup walkthroughs live in **`docs/`** (built with **Zensical**):

```bash
uvx zensical serve -a 0.0.0.0:8008
```

- [Overview & Quickstart](docs/index.md)
- [Architecture (`cortex/`)](docs/architecture.md)
- [Control API Reference](docs/control-plane-api.md)
- [Routing, Dynamic Paid Models & Budgets](docs/routing-and-paid.md)
- [Checkpointed Builds, Projects & Swarms](docs/builds-and-swarms.md)
- [Unified Knowledge Base (`kb/`)](docs/knowledge-base.md)
- [Interfaces (Open WebUI, Dashboard, Telegram, VS Code)](docs/interfaces.md)
- [Telegram Bot Setup & Open WebUI Sync](docs/telegram-setup.md)
- [VS Code Extension Setup & Usage](docs/vscode-extension.md)
- [Installation & Isolated Testing](docs/installation-and-testing.md)
- **For AI Coding Agents:** [`AGENTS.md`](AGENTS.md) · [`llms.txt`](llms.txt) · [`docs/schemas/`](docs/schemas/)

---

## Verification & Testing

```bash
uv run ruff check .
uv run python -m tests.run_all
uvx zensical build --clean --strict
docker compose -f docker-compose.test.yml run --rm brain-test
```

## License

Licensed under the [GNU General Public License v3.0](LICENSE).
