# Architecture & Neuroanatomy (`cortex/`)

`br.ai.n` organizes its core backend under `cortex/` using neuroanatomical module boundaries. Each folder maps to a clear responsibility in a **strict 7-layer acyclic dependency graph (DAG)** - lower layers never import higher layers, so you can read, test, or extend any part in isolation.

---

## 1. The Neuroanatomy Map (Plain-English Guide)

| Layer | Folder | Brain Analogy | Plain-English Role |
| :---: | :--- | :--- | :--- |
| **Root** | `cortex/app.py` | **Cortex Assembly** | FastAPI composition root that wires all routers, startup/shutdown lifecycle, and serves `/dashboard`. |
| **L0** | `cortex/prefrontal/` | **Prefrontal Cortex** *(executive control)* | Leaf config (`brain.toml`), strict `.env`-only secret isolation, and shared runtime state (`gpu_lock`, clients). Zero imports from other `cortex` layers. |
| **L1** | `cortex/brainstem/` | **Brainstem** *(autonomic body functions)* | Hardware & host survival: GPU/VRAM mutex, ComfyUI VRAM handoff, GGUF context scanner, display manager (`gdm3`), safe shutdown, live telemetry badge. |
| **L2** | `cortex/synapses/` | **Synapses** *(neural connections)* | Connections to every AI backend: local `llama.cpp` subprocesses, Ollama models, 8 paid cloud APIs, budget tracking, and dynamic model/pricing catalogs. |
| **L3** | `cortex/thalamus/` | **Thalamus** *(sensory relay & gatekeeper)* | Decides *where* every request goes: triage, per-subsystem routing policies (`local_only` / `auto_escalate` / `paid_only`), automatic escalation, and SSE ↔ NDJSON streaming relay. |
| **L4** | `cortex/hippocampus/` | **Hippocampus** *(memory & indexing)* | Long-term memory & workspace indexing: unified `kb/` + SQLite FTS5, SSRF-safe web & folder ingestion, selective KB merge, Open WebUI KB & chat sync, confined file access. |
| **L5** | `cortex/cerebellum/` | **Cerebellum** *(motor coordination & execution)* | Structured multi-step action: editable Action Plans, pauseable/checkpointed `BuildRunner`, LLM tool-calling step executor, pluggable `ToolRegistry`, sequential/parallel swarms, live SSE activity telemetry, `projects/` workspace adoption & promotion. |
| **L6** | `cortex/nerves/` | **Nerves** *(external I/O & interfaces)* | Everything facing the outside world: OpenAI/Ollama chat API, modular `/api/v1/control/*` domain routers, native chat tools, `!doctor`, internal hooks, and the Pi-hosted Telegram bot. |

---

## 2. Layer Dependency Diagram

```mermaid
flowchart TD
    subgraph Frontends["External Interfaces"]
        OWUI["Open WebUI"]
        DASH["Web Dashboard (/dashboard)"]
        VSC["VS Code Extension"]
        TG["Telegram Bot (Pi)"]
    end

    PI["router.py (Always-On Raspberry Pi)<br/>WoL · Triage · Universal /api/v1/control/* Proxy"]
    APP["cortex/app.py (FastAPI Composition Root)"]

    subgraph Cortex["cortex/ (Strict 7-Layer DAG)"]
        L6["L6 · nerves/<br/>HTTP/SSE Routers · Chat · Tools · Telegram"]
        L5["L5 · cerebellum/<br/>Action Plans · BuildRunner · Executor · Swarms · ToolRegistry"]
        L4["L4 · hippocampus/<br/>Unified KB (FTS5) · Ingestion · Merge · Open WebUI Bridge"]
        L3["L3 · thalamus/<br/>Routing Policy · Triage · Escalation · Stream Relay"]
        L2["L2 · synapses/<br/>Registry · llama.cpp · Paid Adapters · Dynamic Catalog"]
        L1["L1 · brainstem/<br/>VRAM Lock · Host gdm3/Shutdown · Scanner · Status"]
        L0["L0 · prefrontal/<br/>brain.toml Config · .env Secrets Guard · Runtime State"]
    end

    Frontends --> PI
    Frontends --> APP
    PI --> APP
    APP --> L6
    L6 --> L5
    L6 --> L4
    L6 --> L3
    L5 --> L4
    L5 --> L3
    L5 --> L2
    L3 --> L2
    L2 --> L1
    L4 --> L0
    L1 --> L0
```

---

## 3. File-by-File Breakdown

### Root - `cortex/app.py`
| File | What it does |
| :--- | :--- |
| `cortex/app.py` | Creates the FastAPI `app`, manages startup/shutdown (`lifespan`: HTTP clients, VRAM idle sweeper, catalog sync, clean subprocess teardown), mounts all `cortex.nerves` routers, and serves the built React SPA (`dashboard/dist/`) at `/dashboard`. |

---

### L0 - `cortex/prefrontal/` *(Executive Config, Secrets & Shared State)*
Leaf package - never imports from any other `cortex.*` layer.

| File | What it does |
| :--- | :--- |
| `config.py` | Defines the typed `BrainConfig` schema (`node`, `paths`, `hardware`, `models`, `routing`, `builder`, `paid_providers`), loads/validates `brain.toml`, merges legacy `models.json`, and persists config updates atomically. |
| `secrets.py` | Enforces the **zero-secrets-in-config** invariant (`assert_no_inline_secrets()`), reads API keys strictly from `.env`, redacts leaked secret patterns (`redact_secrets_in_text()`), and provides write-only `set_env_secret()` / `clear_env_secret()` (`chmod 600`) so secrets never leave `.env`. |
| `http_guard.py` | Drive-by browser CSRF (`Origin` / `Sec-Fetch-Site`) and DNS-rebinding (`Host`) middleware + LAN/Tailscale CORS regex mounted on both Desktop (`cortex/app.py`) and Pi (`cortex/edge/routes.py`). |
| `state.py` | Holds shared runtime singletons (`gpu_lock` mutex, shared `httpx.AsyncClient`, active inference counters, and live state references) used across layers. |

---

### L1 - `cortex/brainstem/` *(Hardware, VRAM & Host Autonomics)*
Controls physical Desktop resources safely so single-GPU VRAM and live desktop sessions are protected.

| File | What it does |
| :--- | :--- |
| `vram.py` | Coordinates exclusive single-GPU access (`gpu_lock`), unloads Ollama / `llama.cpp` models before ComfyUI or heavy switches, and runs periodic idle VRAM sweeps. |
| `host.py` | Controls Ubuntu's display manager (`start_gui` / `stop_gui` for `gdm3`) with an active-session `loginctl` guard (`stop_gui(force=False)` refuses to kill an active local Wayland/X11 session), plus busy-guarded safe `shutdown_host`. |
| `scanner.py` | Reads live `nvidia-smi` telemetry and parses local `.gguf` binary headers (layers, heads, KV sizes, CPU-offloaded tensors) to calculate safe context sizes (`q8_0` and `q4_0`) for Desktop GUI vs Headless modes. |
| `status.py` | Aggregates live Desktop reachability (`online_idle` / `busy` / `building`), active model, GPU temperature/VRAM, and GUI mode for Dashboard badges, Telegram `/status`, and Pi sync snapshots. |

---

### L2 - `cortex/synapses/` *(Model Backends & Dynamic Catalogs)*
Uniform interface to every local and cloud model.

| File | What it does |
| :--- | :--- |
| `registry.py` | Unified model registry advertising `Bob`, local Ollama / `llama.cpp` presets, and enabled paid models; resolves dropdown selections and normalizes OpenAI/Ollama message payloads. |
| `llamacpp.py` | Manages the local `llama-server` subprocess lifecycle (startup arguments, KV cache quantization, context sizing, crash detection, and clean VRAM unload). |
| `paid.py` | Universal adapters for 8 cloud providers (`openrouter`, `anthropic`, `openai`, `gemini`, `deepseek`, `dashscope`, `moonshot`, `zhipu`) handling protocol differences (e.g., OpenAI `max_completion_tokens`, Anthropic tool-calling translation, Gemini endpoint formatting) plus per-provider daily USD spend/budget enforcement. |
| `catalog.py` | 3-tier dynamic model & pricing discovery engine (live provider `/models` API → `models.dev` catalog → local `.paid_models_cache.json`) with zero hardcoded model lists or price tables. |

---

### L3 - `cortex/thalamus/` *(Routing, Triage, Escalation & Streaming)*
Sits between incoming requests and model backends to route each task to the right local or paid model.

| File | What it does |
| :--- | :--- |
| `policy.py` | Evaluates the per-subsystem routing matrix (`local_only`, `auto_escalate`, `paid_only`) plus per-subsystem local/paid model overrides (`[routing.subsystem_models]`) and daily budget checks. |
| `triage.py` | Uses the lightweight router model to classify incoming requests (`chat_general`, `chat_coding`, `chat_vision`, etc.) and decide whether local inference suffices or heavier expert/escalation handling is needed. |
| `escalation.py` | Handles automatic escalation when a local model hits a complex blocker or error, plus the hybrid *"Paid Architect → Local Grunt Work"* escalation workflow. |
| `stream.py` | Translates and relays streaming responses cleanly between OpenAI SSE (`data: ...`), Ollama NDJSON, `<think>` reasoning blocks, and tool-call deltas. |

---

### L4 - `cortex/hippocampus/` *(Knowledge Base, Ingestion & Open WebUI Memory)*
Persistent knowledge storage, safe content ingestion, and cross-interface conversation memory.

| File | What it does |
| :--- | :--- |
| `kb_store.py` | Manages the unified `kb/` store (`skill`, `tool`, `subagent`, `prompt`, `doc` across namespaces) backed by Markdown files + SQLite FTS5 full-text search. |
| `kb_ingest.py` | Ingests single files, local repo folders, and web pages into `kb/` with strict secret-file exclusion (`assert_safe_ingest_path()`, auto-skipping `.env`/keys) and DNS-validated SSRF protection on every HTTP redirect hop. |
| `kb_merge.py` | Performs selective merges between KB namespaces (filtering by kind or cherry-picked entry IDs) with `skip` / `overwrite` / `rename` conflict policies and dry-run diff previews. |
| `openwebui_sync.py` | Imports and exports tools, functions, and prompts between Open WebUI and the unified `kb/`. |
| `openwebui_chats.py` | Shared Open WebUI Chat Bridge allowing Telegram and the VS Code extension to list, attach to, create, and continue live Open WebUI conversations (including Open WebUI tools, RAG, and ComfyUI image outputs). |
| `workspace.py` | Safe file/repo utilities: symlink-confined path resolution (`resolve_confined_path()`), code symbol skeletons, and option-injection-safe `git clone`. |

---

### L5 - `cortex/cerebellum/` *(Action Plans, Checkpointed Builds & Agent Swarms)*
Turns goals into structured plans, executes code changes with real tools, tracks per-file audits, and coordinates multi-agent swarms.

| File | What it does |
| :--- | :--- |
| `state.py` | Canonical `.brain/state.json` data models for projects, editable Action Plans, user options, phase checkpoints, redirect history, and per-file audit statuses (`verified`, `needs_work`, `in_progress`, `untracked`). |
| `projects.py` | Manages standardized workspaces under `projects/`, supports reusing existing projects, adopts arbitrary external local git repositories (`adopt_workspace_project()`), and promotes verified outputs to the host PC. |
| `planner.py` | Generates structured, editable Action Plans with selectable user options (including `execution_env`: `native_host` vs `docker_sandbox`) before any code runs. |
| `runner.py` | Pauseable, checkpointed, mid-flight redirectable build state machine (`BuildRunner`) supporting single-phase checkpoints (`approve(run_all=False)`), full runs, and parallel swarm phase batching. |
| `executor.py` | Real LLM tool-calling coding step executor that reads/writes project files, searches/saves reusable KB entries, runs `uv`/test commands, and records component audit results. |
| `tools_registry.py` | Pluggable `ToolRegistry` where built-in and future custom tools register schemas and async handlers for coding and automation agents. |
| `swarm.py` | Provider-aware sequential and parallel subagent `SwarmRunner` - enforces `swarm_local_concurrency=1` for single-GPU safety while allowing parallel cloud calls (`swarm_cloud_concurrency`). |
| `telemetry.py` | Real-time pub/sub telemetry hub publishing per-agent status cards (`thinking`, `tool_call`, `verifying`, `completed`) and chronological activity events over SSE. |
| `templates.py` | `uv`-first modular Python project scaffolding and out-of-isolation test verification helpers. |
| `pipeline.py` | Legacy/Docker-isolated `cline-builder` pipeline coordination, safety checks, and container monitoring. |

---

### L6 - `cortex/nerves/` *(External HTTP/SSE APIs, Chat Tools & Telegram Bot)*
Thin boundary layer translating HTTP, SSE, and Telegram messages into calls against `cortex` layers.

| File | What it does |
| :--- | :--- |
| `chat.py` | OpenAI (`/v1/chat/completions`, `/v1/models`) and Ollama (`/api/chat`, `/api/tags`, `/api/show`) endpoints, plus inline chat slash/bang commands (`!build`, `!doctor`, etc.). |
| `tools.py` | Native chat tool definitions and multi-hop tool execution loop (workspace reads, web/KB lookups, image generation handoff to ComfyUI). |
| `doctor.py` | `!doctor` diagnostic command inspecting GPU, VRAM, services, and workspace health. |
| `human_adapter.py` | Optional zero-config `hu.ma.n` Organ Protocol adapter (runs silently standalone when absent; auto-attaches over `body.sock` / loopback HTTP when active, caches Live Proprioception & Resource Profiles). |
| `internal.py` | Internal lifecycle endpoints (`/health`, `/v1/shutdown_expert`, `/internal/model/*`). |
| `telegram_bot.py` | Always-on Pi-hosted Telegram bot with strict numeric user-ID allowlist, model switching (`/models`, `/model`), Open WebUI synced chats (`/chats`, `/chat`, `/new`), host controls (`/wake`, `/screen`, `/shutdown`), build controls, and proactive checkpoint notifications. |
| `control/__init__.py` | Composes the `/api/v1/control/*` API from 6 focused domain sub-routers: |
| `control/host.py` | Host status, live SSE status stream, `brain.toml` config patch, hardware/GGUF scan, `gdm3` screen on/off, Free VRAM sweep, safe shutdown, Pi `sync-snapshot`, Telegram notifications, and allowlisted `/control/human/*` Body proxy. |
| `control/routing.py` | Routing matrix inspection/updates, per-subsystem model overrides, dynamic paid catalog sync (`sync-all`), write-only `.env` secret updates, spend tracking, and manual escalation. |
| `control/projects.py` | Project listing, external repo adoption, Action Plan generation/editing, checkpoint review (`CHECKPOINT_REVIEW.md`), approve/pause/resume/redirect, and explicit host promotion. |
| `control/kb.py` | KB CRUD, FTS5 search, local file/directory & SSRF-safe URL ingestion, selective namespace merge, and Open WebUI tool/prompt sync. |
| `control/owui.py` | Open WebUI Chat Bridge HTTP routes used by the VS Code `Project Chat` panel and external clients. |
| `control/swarm.py` | Live agent/swarm activity snapshot (`GET /swarm/activity`) and real-time SSE stream (`GET /swarm/events`). |

---

## 4. Companion Files Outside `cortex/`

| Path | Role |
| :--- | :--- |
| `orchestrator.py` | Thin backward-compatible Desktop ASGI shim re-exporting `cortex.app` so legacy scripts and tests keep working. |
| `router.py` & `cortex/edge/` | Always-on Raspberry Pi edge node (`router.py` facade over `cortex/edge/{state,wol,triage,forwarding,routes}.py`): local lightweight chat, 24/7 paid cloud dispatch without GPU, permission-gated Desktop Wake-on-LAN (`edge.wake_desktop`), SSH startup, offline model cache, authenticated `/api/v1/relay/telegram`, allowlisted `/api/v1/control/human/*`, and universal `/api/v1/control/*` REST + SSE reverse proxy. |
| `brain.toml` | Single non-secret configuration file (Desktop = authoritative source of truth). |
| `.env` | **All secrets only** (gitignored, `chmod 600`), referenced in `brain.toml` strictly by env var name (`*_env`). |
| `dashboard/` | Mobile-responsive Vite + React 19 + TypeScript + Tailwind v4 SPA served at `/dashboard`. |
| `vscode-extension/` | VS Code sidebar showing `.brain/state.json` component audits, build controls, one-click workspace adoption, and Open WebUI-synced `Project Chat`. |
| `cline-builder/` | Optional Docker-sandboxed autonomous builder + MCP KB server (`mcp_server.py`). |
| `installer/install.sh` | Cross-machine one-shot installer (`standalone`, `worker`, `pi`, `dev`). |

---

## 5. Extension Guide - Where to Put New Things

| What you want to add | Where it goes |
| :--- | :--- |
| **New tool for build/automation agents** | Register in `cortex/cerebellum/tools_registry.py` (or save reusable skills/tools in `kb/`). |
| **New chat / Open WebUI / MCP tool** | Add to `cortex/nerves/tools.py` and/or `cline-builder/mcp_server.py`. |
| **New local or cloud model adapter** | Add under `cortex/synapses/` (e.g., `paid.py` or a new adapter module) and wire into `registry.py` / `catalog.py`. |
| **New automation, scheduler, or agent workflow** | Add a module under `cortex/cerebellum/`, emit progress via `telemetry.py`, and expose routes under `cortex/nerves/control/`. |
| **New Control API endpoint** | Add to an existing `cortex/nerves/control/*.py` file or mount a new sub-router in `cortex/nerves/control/__init__.py` - `router.py` proxies it from the Pi automatically. |
| **New external client / frontend** | Talk to `/v1/chat/completions`, `/api/v1/control/*`, and `/api/v1/control/swarm/events` over your trusted LAN/Tailscale. |

---

## 6. Desktop Source of Truth & Hard Invariants

1. **Desktop is authoritative:** `brain.toml`, `.env`, `projects/`, and `kb/` live on the Desktop PC. The Pi (`router.py`) only caches sanitized read-only snapshots (`/api/v1/control/sync-snapshot`, zero secrets) and proxies all mutations back to Desktop.
2. **Zero secrets in `brain.toml` or `kb/`:** Enforced by `assert_no_inline_secrets()` and `assert_safe_ingest_path()`.
3. **Single-GPU safety:** Local GPU inference is serialized via `state.gpu_lock` and `swarm_local_concurrency=1`; paid cloud calls bypass `gpu_lock`.
4. **Active-session display guard:** `stop_gui(force=False)` checks `loginctl` and refuses to kill `gdm3` while a real graphical user session is logged in.
5. **Path & SSRF confinement:** All project file access uses `resolve_confined_path()`; all web ingestion validates resolved DNS IPs on every redirect hop against private/loopback/link-local ranges.
