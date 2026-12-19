# br.ai.n · Cortex

**br.ai.n** is a modular, frontend-agnostic Personal AI Control Plane and the cognitive core organ of the larger **`hu.ma.n`** platform.

## Key Capabilities
- **Neuroanatomical Modularity (`cortex/`):** Cohesive, reusable subsystems (`prefrontal`, `brainstem`, `synapses`, `thalamus`, `cerebellum`, `hippocampus`, `nerves`).
- **Desktop = Source of Truth, `.env` = Secrets Only:** All settings live in `brain.toml`; all API keys and tokens live exclusively in `.env` with active inline-secret rejection.
- **Hybrid Local + Paid Intelligence:** Run local GPU models (`llama.cpp`, Ollama, LM Studio) alongside OpenRouter, Anthropic, OpenAI, Gemini, DeepSeek, DashScope/Qwen, Moonshot/Kimi, and Zhipu/GLM with per-subsystem policy toggles (`local_only` / `auto_escalate` / `paid_only`) and daily USD budget caps.
- **Stateful, Checkpointed Builds:** Editable Action Plans with selectable options, Phase 1 checkpoints, pause/redirect/resume at any moment, standardized `projects/` workspaces, `uv`-first templates, host promotion, and provider-aware sequential/parallel subagent swarms.
- **Unified Knowledge Base (`kb/`):** Shared skills, tools, subagents, prompts & ingested docs with SQLite FTS5, Open WebUI sync, SSRF-safe web ingestion, and selective namespace merge.
- **Pluggable Interfaces:** Open WebUI, 2026 Vite/React/Tailwind Dashboard (`/dashboard`), Pi-hosted Telegram Bot (with model switching & build notifications), and VS Code Audit Extension.
