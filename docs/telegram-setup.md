# Telegram Bot Setup Guide (Pi-Hosted)

The `br.ai.n` Telegram bot runs on your **always-on Raspberry Pi** alongside `router.py` (port `8001`). It gives you mobile access to **any model** (Bob auto-routing, local Qwen4 / Ollama models, or paid frontier models), host controls (Wake, Screen On/Off, Shutdown), checkpointed build controls, and **proactive notifications** whenever a build pauses at a checkpoint, fails, or finishes.

---

## 1. Create Your Bot with `@BotFather`

1. Open Telegram and start a chat with **[@BotFather](https://t.me/BotFather)**.
2. Send `/newbot`.
3. Choose a display name (for example: `My Brain Assistant`).
4. Choose a username ending in `bot` (for example: `mv_brain_cortex_bot`).
5. BotFather replies with your **HTTP API token**, looking like:
   ```text
   123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ```
   Keep this secret - it goes **only** into `.env` on the Raspberry Pi.

---

## 2. Find Your Numeric Telegram User ID

For security, the bot ignores every message unless the sender's numeric Telegram user ID is listed in `TELEGRAM_ALLOWED_USER_IDS`.

1. Open Telegram and message **[@userinfobot](https://t.me/userinfobot)** (or **[@RawDataBot](https://t.me/RawDataBot)**).
2. Send `/start`.
3. Copy your numeric **Id** (e.g. `123456789`).
   - Multiple users can be comma-separated: `123456789,987654321`.

---

## 3. Configure `.env` on the Raspberry Pi

SSH into your Raspberry Pi, open `.env` in your `br.ai.n` repo directory, and add:

```dotenv
# Telegram Bot (Pi-hosted - secrets live ONLY in .env)
TELEGRAM_BOT_TOKEN=123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TELEGRAM_ALLOWED_USER_IDS=123456789

# Point the bot to your local Pi Router (default)
BRAIN_API_URL=http://localhost:8001

# Optional: Sync Telegram chats with Open WebUI & use Open WebUI Tools/RAG/ComfyUI
# First enable API Keys in Open WebUI: Admin Panel -> Settings -> Authentication -> Enable API Keys -> Save
# Then generate key in Open WebUI -> Profile (bottom-left) -> Settings -> Account -> API Keys -> Show -> Create new secret key
OPENWEBUI_URL=http://localhost:3000
OPENWEBUI_API_KEY=sk-your-openwebui-key
```

Lock file permissions so only your user can read `.env`:

```bash
chmod 600 .env
```

> **Note:** Never put `TELEGRAM_BOT_TOKEN` in `brain.toml`. `cortex.prefrontal.secrets` blocks inline secrets.

---

## 4. Start the Telegram Bot

Make sure the Pi Router (`./start_router.sh`) is running first, then launch the bot:

```bash
./start_telegram.sh
```

Or run it in the foreground for debugging:

```bash
uv run python -m cortex.nerves.telegram_bot
```

Logs are written to `telegram_bot.log` when launched via `./start_telegram.sh`.

---

## 5. (Optional) Auto-Start on Raspberry Pi Boot (`systemd`)

Create `/etc/systemd/system/brain-telegram.service` (replace `<user>` and `/home/<user>/br.ai.n` with your actual Pi username and repo path):

```ini
[Unit]
Description=br.ai.n Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=<user>
WorkingDirectory=/home/<user>/br.ai.n
ExecStart=/home/<user>/br.ai.n/.venv/bin/python -m cortex.nerves.telegram_bot
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now brain-telegram.service
sudo systemctl status brain-telegram.service
```

---

## 6. Available Commands & Model Switching

Send any plain text message to chat with your currently selected model (defaults to `Bob`).

### Model Selection
| Command | Action |
| :--- | :--- |
| `/models` | List every available model (Bob, local Qwen4 / Ollama presets, local GGUFs, and enabled Paid providers) |
| `/model 2` | Switch to model `#2` from `/models` |
| `/model Qwen4-35B (llama.cpp)` | Switch by exact or partial name (case-insensitive) |
| `/model Paid: anthropic/claude-sonnet-5-5` | Switch directly to a paid provider model |
| `/model Bob` | Switch back to Bob auto-routing |
| `/chats` | List recent Open WebUI sidebar chats |
| `/chat <number\|id>` | Attach Telegram to an existing Open WebUI chat thread |
| `/new [title]` | Start a fresh synced Open WebUI chat thread |
| `/owui` | Check Open WebUI bridge status & link to active thread |
| `/clear` | Reset your chat conversation history |

### Host & Hardware Control
| Command | Action |
| :--- | :--- |
| `/status` | Desktop Online / Busy / Offline badge, GPU VRAM, temperature, and active model |
| `/wake` | Wake the Desktop PC via Wake-on-LAN and start AI services |
| `/screen on` | Turn the Ubuntu Desktop GUI (`gdm3`) back on |
| `/screen off` | Switch Desktop to headless mode (guarded if a graphical user session is active) |
| `/shutdown` | Cleanly unload models and power off the Desktop PC (blocked while busy/building) |
| `/routing` | Show current subsystem routing tiers & today's paid API spend |

### Checkpointed Builds & Knowledge Base
| Command | Action |
| :--- | :--- |
| `/projects` | List all projects in `projects/` with progress & lifecycle state |
| `/plan <name> <goal>` | Generate an editable Action Plan for a project |
| `/approve <name> [all]` | Approve & run Phase 1 (checkpoint) or all phases (`all`) |
| `/pause <name>` | Pause an active build after the current step |
| `/resume <name> [all]` | Resume a paused/checkpointed build |
| `/redirect <name> <instruction>` | Steer a paused or active build mid-flight |
| `/promote <name>` | Export/copy a verified project to the host PC |
| `/kb <query>` | Search the unified Knowledge Base (`kb/`) |

### Inbound Multimodal Support (`telegram_media.py`)
Authorized users can send more than plain text directly in Telegram:
- **Voice Notes & Audio:** Automatically transcribed through `vo.ic.e` (`audio.listen`), processed by your selected model, and answered with both text and an optional synthesized voice note (`audio.speak` -> Telegram `sendVoice`).
- **Photos & Screenshots:** Automatically routed to a vision-capable model (local Qwen4 Vision or configured paid vision model) with your caption as the prompt.
- **Documents (`.pdf`, `.md`, `.txt`, `.py`, `.json`, `.csv`, etc.):** Secret-scanned and ingested into `kb/` (with strict size caps and inline-secret blocking) before answering your question about the file.

### Proactive Build Notifications & Seamless Approval Resume
While the bot is running, it polls `/api/v1/control/projects` every ~15 seconds and automatically messages all authorized `TELEGRAM_ALLOWED_USER_IDS` when any project transitions to:
- `awaiting_approval` (Action Plan ready for review)
- `paused` (Phase checkpoint reached - ready for testing/steering)
- `failed` (Step error with blocker summary)
- `completed` (Build finished & ready for `/promote`)

---

## Troubleshooting

- **Bot ignores my messages:** Double-check your numeric ID in `TELEGRAM_ALLOWED_USER_IDS` (no `@username`, digits only) and restart `./start_telegram.sh`.
- **`Missing TELEGRAM_BOT_TOKEN` on startup:** Ensure `.env` exists in the repo root where `./start_telegram.sh` is run.
- **`/models` only shows `Bob`:** Make sure the Desktop PC is reachable over Tailscale/LAN at least once so `router.py` caches the Desktop's model catalog, or send `/wake`.
