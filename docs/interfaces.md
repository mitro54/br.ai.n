# Interfaces

Open WebUI is just one interface into `br.ai.n`. All interfaces talk to the same Desktop source of truth:

1. **Open WebUI** — Rich chat, RAG, voice, and ComfyUI image generation via `/api/chat` and `/v1/chat/completions`.
2. **Web Dashboard (`/dashboard`)** — Built with Vite + React 19 + TypeScript + Tailwind v4, served statically by FastAPI (`http://<desktop>:8000/dashboard` or `http://<pi>:8001/dashboard`). Manages host power/screen, routing policies, directories, VRAM auto-scanning, checkpointed builds, and KB operations.
3. **Telegram Bot (Pi-Hosted)** — Run `uv run python -m cortex.nerves.telegram_bot` (or `./start_telegram.sh`) on the always-on Pi. Supports multi-turn chat, `/models` & `/model <number|name>` model switching (Qwen4, Paid models, or Bob), host controls, and proactive build/checkpoint notifications.
4. **VS Code Extension (`vscode-extension/`)** — Watches `.brain/state.json` live to show verified/audited vs needs-work components with click-to-open files, Action Plan step status, and one-click build automation commands.
