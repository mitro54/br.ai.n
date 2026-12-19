#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# br.ai.n · Cortex — Standardized Cross-Machine One-Shot Installer
# =============================================================================
# Reproducibly installs & verifies br.ai.n on any new Linux / WSL2 / Raspberry Pi host.
#
# Profiles:
#   standalone  — Full 1-device Desktop (GPU + Orchestrator + Dashboard + Open WebUI + ComfyUI)
#   worker      — 2-device Desktop Worker (GPU + Orchestrator + Dashboard + ComfyUI; Pi runs WebUI)
#   pi          — Always-on Raspberry Pi Router (Router + Open WebUI + Dashboard + optional Telegram)
#   dev         — Lightweight developer/CI setup (Python .venv + Dashboard + VS Code ext + tests only)
#
# Usage:
#   ./installer/install.sh
#   ./installer/install.sh --profile worker --non-interactive
#   ./installer/install.sh --profile dev --non-interactive --skip-node
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/cuda/bin:$PATH"

PROFILE=""
NON_INTERACTIVE=false
SKIP_NODE=false
SKIP_TESTS=false
SKIP_HARDWARE_SETUP=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --profile)
            PROFILE="${2:-}"
            shift 2
            ;;
        --non-interactive)
            NON_INTERACTIVE=true
            shift
            ;;
        --skip-node)
            SKIP_NODE=true
            shift
            ;;
        --skip-tests)
            SKIP_TESTS=true
            shift
            ;;
        --skip-hardware-setup)
            SKIP_HARDWARE_SETUP=true
            shift
            ;;
        -h|--help)
            sed -n '3,22p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "❌ Unknown option: $1 (use --help)"
            exit 1
            ;;
    esac
done

if [[ -z "$PROFILE" ]]; then
    if $NON_INTERACTIVE; then
        PROFILE="dev"
    else
        echo "========================================================"
        echo "🧠 br.ai.n · Cortex — Cross-Machine Installer (hu.ma.n)"
        echo "========================================================"
        echo "Select installation profile:"
        echo "  1) standalone  — Single Desktop PC (GPU + Open WebUI + Dashboard)"
        echo "  2) worker      — 2-Device Desktop GPU Worker (Pi runs Router/WebUI)"
        echo "  3) pi          — Raspberry Pi Always-On Router (+ Telegram Bot)"
        echo "  4) dev         — Developer / Lightweight (venv + UI + Tests only)"
        read -rp "Choice [1-4, default=4]: " choice
        case "${choice:-4}" in
            1) PROFILE="standalone" ;;
            2) PROFILE="worker" ;;
            3) PROFILE="pi" ;;
            *) PROFILE="dev" ;;
        esac
    fi
fi

case "$PROFILE" in
    standalone|worker|pi|dev) ;;
    *)
        echo "❌ Invalid profile '$PROFILE'. Expected: standalone | worker | pi | dev"
        exit 1
        ;;
esac

echo "========================================================"
echo "🚀 Installing br.ai.n · Cortex"
echo "   Profile: $PROFILE"
echo "   Root:    $REPO_ROOT"
echo "========================================================"
echo ""

# --- 1. uv & Python Environment ---
echo "🐍 [1/6] Setting up uv & Python environment (.venv)..."
if ! command -v uv >/dev/null 2>&1; then
    echo "   Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi
uv sync --frozen || uv sync
echo "   ✅ Python .venv ready."
echo ""

# --- 2. Secrets (.env) & Unified Config (brain.toml) ---
echo "🔐 [2/6] Initializing .env (secrets only) & brain.toml..."
if [[ ! -f ".env" && -f ".env_example" ]]; then
    cp .env_example .env
    chmod 600 .env
    echo "   ✅ Created .env from .env_example (chmod 600). Add your API keys/tokens to .env."
elif [[ -f ".env" ]]; then
    chmod 600 .env 2>/dev/null || true
    echo "   ✅ Existing .env preserved (permissions locked to 600)."
fi
mkdir -p projects kb
uv run python -c "from cortex.prefrontal.config import get_config; cfg = get_config(); print(f'   ✅ brain.toml validated (schema v{cfg.schema_version}, source_of_truth={cfg.node.source_of_truth})')"
echo ""

# --- 3. Node.js Interfaces (Dashboard & VS Code Extension) ---
echo "🖥️  [3/6] Building Web Dashboard & VS Code Extension..."
if $SKIP_NODE; then
    echo "   ⏭️  Skipped (--skip-node)."
elif command -v npm >/dev/null 2>&1; then
    if [[ -d "dashboard" ]]; then
        (cd dashboard && npm ci --no-audit --no-fund 2>/dev/null || npm install --no-audit --no-fund)
        (cd dashboard && npm run build)
        echo "   ✅ Dashboard built (dashboard/dist/ -> served at /dashboard)."
    fi
    if [[ -d "vscode-extension" && "$PROFILE" != "pi" ]]; then
        (cd vscode-extension && npm ci --no-audit --no-fund 2>/dev/null || npm install --no-audit --no-fund)
        (cd vscode-extension && npm run compile)
        echo "   ✅ VS Code extension compiled (vscode-extension/out/)."
    fi
else
    echo "   ⚠️  Node.js / npm not found. Skipping Dashboard & VS Code extension build."
fi
echo ""

# --- 4. Profile-Specific Hardware & Service Bootstrap ---
echo "⚙️  [4/6] Running profile setup ($PROFILE)..."
if $SKIP_HARDWARE_SETUP || [[ "$PROFILE" == "dev" ]]; then
    echo "   ⏭️  Skipped heavy GPU/Docker/Ollama bootstrap (profile=$PROFILE)."
elif [[ "$PROFILE" == "standalone" ]]; then
    bash "$REPO_ROOT/setup_workspace.sh" --no-start
elif [[ "$PROFILE" == "worker" ]]; then
    bash "$REPO_ROOT/setup_workspace.sh" --worker --no-start
elif [[ "$PROFILE" == "pi" ]]; then
    bash "$REPO_ROOT/setup_pi.sh"
fi
echo ""

# --- 5. Hardware & GGUF Context Auto-Scan + Agent Docs ---
echo "🔬 [5/6] Running hardware auto-scanner & syncing agent docs..."
uv run python -c "import asyncio; from cortex.prefrontal.scanner import scan_hardware_and_models, format_scan_markdown; print(format_scan_markdown(asyncio.run(scan_hardware_and_models())))" || true
uv run python scripts/generate_agent_docs.py
echo ""

# --- 6. Verification Suite ---
echo "✅ [6/6] Verifying lint & automated tests..."
chmod +x start_standalone.sh start_desktop.sh start_router.sh start_telegram.sh update.sh installer/install.sh 2>/dev/null || true
if $SKIP_TESTS; then
    echo "   ⏭️  Skipped (--skip-tests)."
else
    uv run ruff check .
    uv run python -m tests.run_all >/dev/null
    echo "   ✅ Ruff lint and all automated test suites passed!"
fi

echo ""
echo "========================================================"
echo "🎉 br.ai.n · Cortex Installation Complete ($PROFILE)"
echo "========================================================"
echo "  Dashboard:  http://localhost:8000/dashboard (Desktop) or :8001/dashboard (Pi)"
echo "  Docs/Agent: AGENTS.md | llms.txt | mkdocs serve"
echo "  Telegram:   ./start_telegram.sh (after setting TELEGRAM_BOT_TOKEN & TELEGRAM_ALLOWED_USER_IDS in .env)"
if [[ "$PROFILE" == "worker" || "$PROFILE" == "standalone" ]]; then
    echo ""
    echo "  Optional headless screen/power sudoers rule (/etc/sudoers.d/brain-host):"
    echo "    $USER ALL=(ALL) NOPASSWD: /usr/bin/systemctl start gdm3, /usr/bin/systemctl stop gdm3, /usr/sbin/poweroff"
fi
echo "========================================================"
