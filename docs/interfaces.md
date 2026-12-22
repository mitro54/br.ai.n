# Interfaces

Open WebUI is just one interface into `br.ai.n`. All interfaces talk to the same Desktop source of truth:

1. **Open WebUI** - Rich chat, RAG, voice, and ComfyUI image generation via `/api/chat` and `/v1/chat/completions`.
2. **Web Dashboard (`/dashboard`)** - Built with Vite + React 19 + TypeScript + Tailwind v4, served statically by FastAPI:
   - **On Raspberry Pi (recommended):** `http://<pi-ip>:8001/dashboard` - served directly from `dashboard/dist/` even when the Desktop is asleep (with automatic proxy fallback to Desktop if not built locally on the Pi).
   - **On Desktop:** `http://<desktop-ip>:8000/dashboard`.
   - Manages host power/screen/VRAM free, per-subsystem routing policies & local/paid model selections, live paid provider model catalogs (`supports_vision` metadata included), drag-and-drop `hu.ma.n` Action Policy Board & live approvals, **Automation & Mind** (`he.ar.t` schedules & watchers, compiled muscle-memory skills & Idle Reflection proposals, and non-secret MCP connectors), checkpointed builds, and **KB & Personal/Episodic Memory**.
3. **Telegram Bot (Pi-Hosted)** - Run `./start_telegram.sh` (or `uv run python -m cortex.nerves.telegram_bot`) on the always-on Pi. Supports multi-turn chat, `/models` & `/model <number|name>` model switching (Qwen4, Paid models, or Bob), host controls, and proactive build/checkpoint notifications. See the full [Telegram Bot Setup Guide](telegram-setup.md).
4. **VS Code Extension (`vscode-extension/`)** - Watches `.brain/state.json` live to show verified/audited vs needs-work components with click-to-open files, Action Plan step status, and one-click build automation commands. See the full [VS Code Extension Setup & Usage Guide](vscode-extension.md).
