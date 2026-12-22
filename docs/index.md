# br.ai.n · Cortex

**br.ai.n** is a modular local and hybrid AI orchestration system for model routing, hardware management, checkpointed build pipelines, and shared knowledge bases.

## Key Capabilities
- **Neuroanatomical Modularity (`cortex/`):** Cohesive, reusable subsystems (`prefrontal`, `brainstem`, `synapses`, `thalamus`, `cerebellum`, `hippocampus`, `nerves`).
- **Desktop = Source of Truth, `.env` = Secrets Only:** All settings live in `brain.toml`; all API keys and tokens live exclusively in `.env` with active inline-secret rejection.
- **Hybrid Local + Paid Intelligence:** Run local GPU models (`llama.cpp`, Ollama, LM Studio) alongside OpenRouter, Anthropic, OpenAI, Gemini, DeepSeek, DashScope/Qwen, Moonshot/Kimi, and Zhipu/GLM with per-subsystem policy toggles (`local_only` / `auto_escalate` / `paid_only`) and daily USD budget caps.
- **Stateful, Checkpointed Builds:** Editable Action Plans with selectable options, Phase 1 checkpoints, pause/redirect/resume at any moment, standardized `projects/` workspaces, `uv`-first templates, host promotion, and provider-aware sequential/parallel subagent swarms.
- **Unified Knowledge Base & Episodic Memory (`kb/`):** Shared skills, tools, subagents, prompts, ingested docs & secret-scrubbed personal memories with SQLite FTS5 + CPU-only ONNX (`fastembed`) / hash semantic vector search, Open WebUI sync, SSRF-safe web ingestion, and selective namespace merge.
- **Pluggable Interfaces:** Open WebUI, 2026 Vite/React/Tailwind Dashboard (`/dashboard`), Pi-hosted Telegram Bot (text, inbound voice notes, photos & document ingestion, model switching & build notifications), and VS Code Audit Extension.

---

## Quickstart: How to Run Everything

### 1. Browse These Docs Locally (Zensical)
You do not need to install Zensical globally - run it straight through `uvx`:

```bash
uvx zensical serve -a 0.0.0.0:8008
```
Then open **`http://localhost:8008`** (or `http://<your-pc-ip>:8008` from another device).
To build static HTML into `site/`:
```bash
uvx zensical build --strict
```
You can also read any page directly as Markdown in `docs/`, or point an AI coding agent to `AGENTS.md` and `llms.txt`.

### 2. Start Services
| Machine | Command | Access URLs |
| :--- | :--- | :--- |
| **Desktop GPU Worker** | `./start_desktop.sh` | Control API & Dashboard: `http://<desktop-ip>:8000/dashboard` |
| **Desktop Standalone (1-PC)** | `./start_standalone.sh` | Open WebUI: `:3000` · Dashboard: `:8000/dashboard` |
| **Raspberry Pi Router** | `./start_router.sh` | Open WebUI: `http://<pi-ip>:3000` · Dashboard: `http://<pi-ip>:8001/dashboard` |
| **Raspberry Pi Telegram Bot** | `./start_telegram.sh` | See [Telegram Bot Setup](telegram-setup.md) |

### 3. Build / Update the Dashboard on Your Pi
On the Raspberry Pi, `router.py` automatically serves `dashboard/dist/` at **`http://<pi-ip>:8001/dashboard`** (working even while your Desktop PC is asleep so you can click **Wake Desktop**). If `dashboard/dist/` is not built on the Pi yet, `router.py` transparently proxies `/dashboard` from your Desktop when it is online.

To build the static Dashboard directly on the Pi (recommended):
```bash
cd dashboard && npm install && npm run build
./start_router.sh
```
(Or run `./installer/install.sh --profile pi`, which builds it automatically.)
