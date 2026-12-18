#!/bin/bash
set -euo pipefail

# =============================================================================
# br.ai.n — Unified Updater Script (Desktop & Raspberry Pi)
# =============================================================================
# Safely updates all installed components using uv where applicable:
#   1. br.ai.n repository (git pull --ff-only if clean)
#   2. uv + Python virtual environment (.venv via uv sync)
#   3. llama.cpp CUDA build (only rebuilds when new upstream commits exist)
#   4. ComfyUI + custom_nodes + comfy-env (PyTorch CUDA + requirements via uv)
#   5. Docker stack (Open WebUI, SearXNG, and cline-builder on Desktop)
#   6. Ollama version check (upgrades when --ollama is passed)
#   7. Verification (ruff + unit tests)
#
# Usage:
#   ./update.sh                  # Update all detected components
#   ./update.sh --check          # Dry-run: report what is outdated
#   ./update.sh --upgrade-deps   # Also bump uv.lock to latest compatible packages
#   ./update.sh --ollama         # Also upgrade Ollama (requires sudo)
#   ./update.sh --pi             # Force Raspberry Pi mode (docker-compose.pi.yml)
#   ./update.sh --skip-llama --skip-comfy --skip-docker --skip-tests
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/cuda/bin:$PATH"
# Never hang waiting for interactive git/SSH credential prompts
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=8"

CHECK_ONLY=false
UPGRADE_DEPS=false
UPDATE_OLLAMA=false
PI_MODE=false
SKIP_LLAMA=false
SKIP_COMFY=false
SKIP_DOCKER=false
SKIP_TESTS=false
LLAMA_DIR="${LLAMA_CPP_DIR:-$HOME/llama.cpp}"
PYTORCH_CUDA_INDEX="${PYTORCH_CUDA_INDEX:-https://download.pytorch.org/whl/cu132}"

for arg in "$@"; do
    case "$arg" in
        --check)        CHECK_ONLY=true ;;
        --upgrade-deps) UPGRADE_DEPS=true ;;
        --ollama)       UPDATE_OLLAMA=true ;;
        --pi)           PI_MODE=true ;;
        --skip-llama)   SKIP_LLAMA=true ;;
        --skip-comfy)   SKIP_COMFY=true ;;
        --skip-docker)  SKIP_DOCKER=true ;;
        --skip-tests)   SKIP_TESTS=true ;;
        -h|--help)
            sed -n '3,24p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "❌ Unknown option: $arg (use --help for usage)"
            exit 1
            ;;
    esac
done

# Auto-detect Pi / router-only node if no NVIDIA GPU and no ComfyUI directory
if ! $PI_MODE && ! command -v nvidia-smi >/dev/null 2>&1 && [ ! -d "ComfyUI" ]; then
    PI_MODE=true
fi

echo "========================================"
if $CHECK_ONLY; then
    echo "🔎 br.ai.n Update Check (dry-run)"
else
    echo "🚀 br.ai.n Full Updater"
fi
echo "   Mode: $( $PI_MODE && echo 'Raspberry Pi (Router)' || echo 'Desktop (Full/Worker)' )"
echo "========================================"
echo ""

# --- 1. br.ai.n Git Repository ---
echo "📦 [1/7] Checking br.ai.n git repository..."
if [ -d ".git" ]; then
    timeout 15 git fetch --quiet origin 2>/dev/null || echo "   ⚠️  Could not fetch origin (offline or SSH key prompt)."
    LOCAL_REV=$(git rev-parse --short HEAD)
    REMOTE_REV=$(git rev-parse --short @{u} 2>/dev/null || echo "$LOCAL_REV")
    if [ "$LOCAL_REV" = "$REMOTE_REV" ]; then
        echo "   ✅ br.ai.n is up to date ($LOCAL_REV)."
    elif $CHECK_ONLY; then
        echo "   ⬆️  br.ai.n update available: $LOCAL_REV -> $REMOTE_REV"
    elif [ -n "$(git status --porcelain)" ]; then
        echo "   ⚠️  Local uncommitted changes detected; skipping git pull ($LOCAL_REV -> $REMOTE_REV)."
    else
        git pull --ff-only
        echo "   ✅ Updated br.ai.n to $(git rev-parse --short HEAD)."
    fi
else
    echo "   ⏭️  Not a git checkout."
fi
echo ""

# --- 2. uv & Python Environment (.venv) ---
echo "🐍 [2/7] Checking uv & Python environment..."
if ! command -v uv >/dev/null 2>&1; then
    if $CHECK_ONLY; then
        echo "   ⬆️  uv is not installed (would install via astral.sh/uv/install.sh)."
    else
        echo "   Installing uv..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
fi

if command -v uv >/dev/null 2>&1; then
    echo "   uv version: $(uv --version)"
    if $CHECK_ONLY; then
        if [ -d ".venv" ]; then
            OUTDATED=$(uv pip list --python .venv/bin/python3 --outdated 2>/dev/null || true)
            if [ -n "$OUTDATED" ]; then
                echo "   ⬆️  Outdated .venv packages:"
                echo "$OUTDATED" | sed 's/^/      /'
            else
                echo "   ✅ .venv packages are up to date."
            fi
        else
            echo "   ⬆️  .venv not created yet (would run uv sync)."
        fi
    else
        uv self update >/dev/null 2>&1 || true
        if $UPGRADE_DEPS; then
            echo "   Upgrading uv.lock and syncing .venv..."
            uv lock --upgrade
        fi
        uv sync
        echo "   ✅ .venv synced ($(uv --version))."
    fi
fi
echo ""

# --- 3. llama.cpp (Desktop only) ---
echo "🦙 [3/7] Checking llama.cpp..."
if $PI_MODE || $SKIP_LLAMA; then
    echo "   ⏭️  Skipped."
elif [ -d "$LLAMA_DIR/.git" ]; then
    CUR_BRANCH=$(git -C "$LLAMA_DIR" rev-parse --abbrev-ref HEAD)
    CUR_COMMIT=$(git -C "$LLAMA_DIR" rev-parse --short HEAD)
    timeout 20 git -C "$LLAMA_DIR" fetch --quiet https://github.com/ggml-org/llama.cpp.git master 2>/dev/null || true
    UPSTREAM_COMMIT=$(git -C "$LLAMA_DIR" rev-parse --short FETCH_HEAD 2>/dev/null || echo "$CUR_COMMIT")

    if [ "$CUR_COMMIT" = "$UPSTREAM_COMMIT" ]; then
        echo "   ✅ llama.cpp ($CUR_BRANCH) is up to date ($CUR_COMMIT)."
    elif $CHECK_ONLY; then
        echo "   ⬆️  llama.cpp update available: $CUR_COMMIT -> $UPSTREAM_COMMIT"
    else
        echo "   Updating llama.cpp ($CUR_COMMIT -> $UPSTREAM_COMMIT) and rebuilding llama-server..."
        if [ "$CUR_BRANCH" != "master" ]; then
            git -C "$LLAMA_DIR" checkout -B master FETCH_HEAD
        else
            git -C "$LLAMA_DIR" merge --ff-only FETCH_HEAD
        fi

        CUDA_ARCH_FLAG=""
        if command -v nvidia-smi >/dev/null 2>&1; then
            CAP=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 | tr -d '. ')
            if [ -n "$CAP" ]; then
                CUDA_ARCH_FLAG="-DCMAKE_CUDA_ARCHITECTURES=${CAP}"
                echo "   Targeting GPU compute capability sm_${CAP}"
            fi
        fi

        cmake -S "$LLAMA_DIR" -B "$LLAMA_DIR/build" -DGGML_CUDA=ON $CUDA_ARCH_FLAG -DCMAKE_BUILD_TYPE=Release
        cmake --build "$LLAMA_DIR/build" --target llama-server -j"$(nproc)"
        echo "   ✅ Rebuilt llama-server: $("$LLAMA_DIR/build/bin/llama-server" --version 2>&1 | grep -m1 version || true)"
    fi
else
    echo "   ⏭️  $LLAMA_DIR not found."
fi
echo ""

# --- 4. ComfyUI & comfy-env (Desktop only) ---
echo "🎨 [4/7] Checking ComfyUI & custom nodes..."
if $PI_MODE || $SKIP_COMFY; then
    echo "   ⏭️  Skipped."
elif [ -d "ComfyUI/.git" ]; then
    timeout 20 git -C ComfyUI fetch --quiet origin 2>/dev/null || true
    COMFY_LOCAL=$(git -C ComfyUI rev-parse --short HEAD)
    COMFY_REMOTE=$(git -C ComfyUI rev-parse --short @{u} 2>/dev/null || echo "$COMFY_LOCAL")

    if [ "$COMFY_LOCAL" = "$COMFY_REMOTE" ]; then
        echo "   ✅ ComfyUI repo is up to date ($COMFY_LOCAL)."
    elif $CHECK_ONLY; then
        echo "   ⬆️  ComfyUI update available: $COMFY_LOCAL -> $COMFY_REMOTE"
    else
        git -C ComfyUI pull --ff-only
        echo "   ✅ Updated ComfyUI to $(git -C ComfyUI rev-parse --short HEAD)."
    fi

    # Check/update custom nodes
    for node_dir in ComfyUI/custom_nodes/*/; do
        if [ -d "${node_dir}.git" ]; then
            node_name=$(basename "$node_dir")
            timeout 15 git -C "$node_dir" fetch --quiet origin 2>/dev/null || true
            nl=$(git -C "$node_dir" rev-parse --short HEAD)
            nr=$(git -C "$node_dir" rev-parse --short @{u} 2>/dev/null || echo "$nl")
            if [ "$nl" = "$nr" ]; then
                echo "   ✅ Custom node $node_name is up to date ($nl)."
            elif $CHECK_ONLY; then
                echo "   ⬆️  Custom node $node_name update available: $nl -> $nr"
            else
                git -C "$node_dir" pull --ff-only || echo "   ⚠️  Could not fast-forward $node_name."
            fi
        fi
    done

    # Upgrade comfy-env packages via uv
    if [ -d "comfy-env" ] && command -v uv >/dev/null 2>&1; then
        if $CHECK_ONLY; then
            TORCH_VER=$(./comfy-env/bin/python3 -c "import torch; print(torch.__version__)" 2>/dev/null || echo "unknown")
            echo "   ℹ️  comfy-env PyTorch: $TORCH_VER"
        else
            echo "   Upgrading comfy-env PyTorch + ComfyUI requirements via uv..."
            uv pip install --python comfy-env/bin/python3 --upgrade \
                torch torchvision torchaudio \
                --index-url "$PYTORCH_CUDA_INDEX" \
                --extra-index-url https://pypi.org/simple \
                --index-strategy unsafe-best-match
            uv pip install --python comfy-env/bin/python3 --upgrade -r ComfyUI/requirements.txt
            echo "   ✅ comfy-env updated."
        fi
    fi
else
    echo "   ⏭️  ComfyUI directory not found."
fi
echo ""

# --- 5. Docker Stack ---
echo "🐳 [5/7] Checking Docker stack..."
COMPOSE_FILE=$( $PI_MODE && echo "docker-compose.pi.yml" || echo "docker-compose.yml" )
if $SKIP_DOCKER; then
    echo "   ⏭️  Skipped."
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    if $CHECK_ONLY; then
        echo "   ℹ️  Docker daemon is online (would pull images from $COMPOSE_FILE)."
    else
        docker compose -f "$COMPOSE_FILE" pull
        if ! $PI_MODE; then
            docker compose -f "$COMPOSE_FILE" --profile build build cline-builder
        fi
        echo "   ✅ Docker images updated ($COMPOSE_FILE). Run 'docker compose -f $COMPOSE_FILE up -d' to recreate containers."
    fi
else
    echo "   ⚠️  Docker daemon not reachable (start Docker Desktop / dockerd to update containers)."
fi
echo ""

# --- 6. Ollama ---
echo "🤖 [6/7] Checking Ollama..."
if command -v ollama >/dev/null 2>&1; then
    LOCAL_OLLAMA=$(ollama --version 2>&1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || echo "unknown")
    LATEST_OLLAMA=$(curl -sf https://api.github.com/repos/ollama/ollama/releases/latest 2>/dev/null | grep -oE '"tag_name"\s*:\s*"v?[^"]+"' | head -n 1 | sed -E 's/.*"v?([^"]+)"/\1/' || echo "unknown")
    if [ "$LOCAL_OLLAMA" = "$LATEST_OLLAMA" ]; then
        echo "   ✅ Ollama is up to date ($LOCAL_OLLAMA)."
    elif $UPDATE_OLLAMA && ! $CHECK_ONLY; then
        echo "   Upgrading Ollama ($LOCAL_OLLAMA -> $LATEST_OLLAMA)..."
        curl -fsSL https://ollama.com/install.sh | sh
    else
        echo "   ⬆️  Ollama update available: $LOCAL_OLLAMA -> $LATEST_OLLAMA (re-run with --ollama to install, requires sudo)."
    fi
else
    echo "   ⏭️  Ollama not installed."
fi
echo ""

# --- 7. Lint & Unit Tests ---
echo "✅ [7/7] Running verification checks..."
if $SKIP_TESTS || $CHECK_ONLY; then
    echo "   ⏭️  Skipped."
elif command -v uv >/dev/null 2>&1 && [ -d ".venv" ]; then
    uv run ruff check .
    uv run python test_advanced_mover.py >/dev/null
    uv run python test_context_compactor.py >/dev/null
    uv run python test_model_registry.py >/dev/null
    [ -f "test_router.py" ] && uv run python test_router.py >/dev/null
    [ -f "test_security.py" ] && uv run python test_security.py >/dev/null
    echo "   ✅ Ruff and all unit tests passed!"
else
    echo "   ⚠️  Skipping tests (.venv or uv not available)."
fi

echo ""
echo "========================================"
if $CHECK_ONLY; then
    echo "🔎 Check complete (no changes made)."
else
    echo "🎉 Update complete!"
fi
echo "========================================"
