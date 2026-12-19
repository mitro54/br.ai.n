#!/usr/bin/env bash
set -euo pipefail

# br.ai.n Telegram Bot Launcher (typically run on the always-on Raspberry Pi)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "🤖 Starting br.ai.n Telegram Bot..."
pkill -f "cortex.nerves.telegram_bot" >/dev/null 2>&1 || true
sleep 1

if [ -d ".venv" ]; then
    nohup ./.venv/bin/python3 -m cortex.nerves.telegram_bot > telegram.log 2>&1 < /dev/null &
    echo "✅ Telegram bot started (PID: $!, see telegram.log)"
else
    echo "❌ .venv not found. Run ./installer/install.sh first."
    exit 1
fi
