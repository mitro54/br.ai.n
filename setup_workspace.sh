#!/bin/bash
set -euo pipefail

# =============================================================================
# br.ai.n — Unified Desktop Server Bootstrap & Setup Script
# =============================================================================
# Idempotent one-shot installer for a Desktop Standalone or Worker node
# (WSL2 Ubuntu or Native Linux with NVIDIA GPU).
#
# Sets up & updates:
#   1. uv package manager + Python .venv (uv sync)
#   2. Ollama resident router model (qwen2.5:1.5b)
#   3. llama.cpp cloned & compiled with CUDA (auto-detected GPU sm_XX)
#   4. Base Expert model: unsloth/Qwen4-35B-A3B-GGUF (UD-IQ4_XS + mmproj-BF16)
#   5. ComfyUI + ComfyUI-FreeMemory + comfy-env (PyTorch cu132 via uv)
#   6. Docker stack (Open WebUI + SearXNG in standalone, cline-builder)
#   7. Verification tests + service startup
#
# Usage:
#   ./setup_workspace.sh              # Full 1-Device Standalone setup
#   ./setup_workspace.sh --worker     # 2-Device Desktop Worker (Pi runs Open WebUI)
#   ./setup_workspace.sh --no-start   # Install/update everything without starting services
#   ./setup_workspace.sh --skip-models --skip-llama --skip-comfy --skip-docker
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/cuda/bin:$PATH"
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=8"

WORKER_MODE=false
NO_START=false
SKIP_MODELS=false
SKIP_LLAMA=false
SKIP_COMFY=false
SKIP_DOCKER=false

LLAMA_DIR="${LLAMA_CPP_DIR:-$HOME/llama.cpp}"
MODELS_DIR="${BRAIN_MODELS_DIR:-$HOME/models/Qwen4-35B-A3B-GGUF}"
QWEN4_REPO="${QWEN4_HF_REPO:-unsloth/Qwen4-35B-A3B-GGUF}"
QWEN4_QUANT="${QWEN4_QUANT:-UD-IQ4_XS}"
ROUTER_MODEL="${ROUTER_MODEL:-qwen2.5:1.5b}"
PYTORCH_CUDA_INDEX="${PYTORCH_CUDA_INDEX:-https://download.pytorch.org/whl/cu132}"

for arg in "$@"; do
    case "$arg" in
        --worker)      WORKER_MODE=true ;;
        --no-start)    NO_START=true ;;
        --skip-models) SKIP_MODELS=true ;;
        --skip-llama)  SKIP_LLAMA=true ;;
        --skip-comfy)  SKIP_COMFY=true ;;
        --skip-docker) SKIP_DOCKER=true ;;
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

echo "========================================"
echo "🚀 br.ai.n Desktop Server Bootstrap"
echo "   Mode:  $( $WORKER_MODE && echo '2-Device Worker (Pi runs WebUI)' || echo '1-Device Standalone' )"
echo "   Model: ${QWEN4_REPO} (${QWEN4_QUANT})"
echo "========================================"
echo ""

# --- 1. uv & Python Environment (.venv) ---
echo "🐍 [1/7] Setting up uv & Python environment (.venv)..."
if ! command -v uv >/dev/null 2>&1; then
    echo "   Installing uv package manager..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi
uv sync
echo "   ✅ .venv ready ($(uv --version))."
echo ""

# --- 2. Ollama Router Model ---
echo "🤖 [2/7] Setting up Ollama router model (${ROUTER_MODEL})..."
if ! command -v ollama >/dev/null 2>&1; then
    echo "   Installing Ollama..."
    curl -fsSL https://ollama.com/install.sh | sh
fi
if command -v ollama >/dev/null 2>&1; then
    ollama pull "$ROUTER_MODEL"
    echo "   ✅ Router model ${ROUTER_MODEL} ready."
else
    echo "   ⚠️  Ollama not found in PATH; install manually from https://ollama.com"
fi
echo ""

# --- 3. llama.cpp (CUDA build) ---
echo "🦙 [3/7] Setting up llama.cpp (CUDA)..."
if $SKIP_LLAMA; then
    echo "   ⏭️  Skipped (--skip-llama)."
else
    NEED_BUILD=false
    if [ ! -d "$LLAMA_DIR/.git" ]; then
        echo "   Cloning ggml-org/llama.cpp into $LLAMA_DIR..."
        git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "$LLAMA_DIR"
        NEED_BUILD=true
    else
        CUR_COMMIT=$(git -C "$LLAMA_DIR" rev-parse --short HEAD)
        timeout 20 git -C "$LLAMA_DIR" fetch --quiet https://github.com/ggml-org/llama.cpp.git master 2>/dev/null || true
        UPSTREAM_COMMIT=$(git -C "$LLAMA_DIR" rev-parse --short FETCH_HEAD 2>/dev/null || echo "$CUR_COMMIT")
        if [ "$CUR_COMMIT" != "$UPSTREAM_COMMIT" ]; then
            echo "   Updating llama.cpp ($CUR_COMMIT -> $UPSTREAM_COMMIT)..."
            git -C "$LLAMA_DIR" checkout -B master FETCH_HEAD
            NEED_BUILD=true
        elif [ ! -x "$LLAMA_DIR/build/bin/llama-server" ]; then
            NEED_BUILD=true
        else
            echo "   ✅ llama.cpp already up to date ($CUR_COMMIT)."
        fi
    fi

    if $NEED_BUILD; then
        CUDA_ARCH_FLAG=""
        if command -v nvidia-smi >/dev/null 2>&1; then
            CAP=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 | tr -d '. ')
            if [ -n "$CAP" ]; then
                CUDA_ARCH_FLAG="-DCMAKE_CUDA_ARCHITECTURES=${CAP}"
                echo "   Compiling llama-server for GPU sm_${CAP}..."
            fi
        fi
        cmake -S "$LLAMA_DIR" -B "$LLAMA_DIR/build" -DGGML_CUDA=ON $CUDA_ARCH_FLAG -DCMAKE_BUILD_TYPE=Release
        cmake --build "$LLAMA_DIR/build" --target llama-server -j"$(nproc)"
        echo "   ✅ Built llama-server: $("$LLAMA_DIR/build/bin/llama-server" --version 2>&1 | grep -m1 version || true)"
    fi
fi
echo ""

# --- 4. Base Expert Model (Qwen4-35B-A3B UD-IQ4_XS + Vision mmproj) ---
echo "📥 [4/7] Checking base Qwen4 model files..."
if $SKIP_MODELS; then
    echo "   ⏭️  Skipped (--skip-models)."
else
    mkdir -p "$MODELS_DIR"
    SHARD1="$MODELS_DIR/$QWEN4_QUANT/Qwen4-35B-A3B-${QWEN4_QUANT}-00001-of-00002.gguf"
    SHARD2="$MODELS_DIR/$QWEN4_QUANT/Qwen4-35B-A3B-${QWEN4_QUANT}-00002-of-00002.gguf"
    MMPROJ="$MODELS_DIR/mmproj-BF16.gguf"

    if [ -f "$SHARD1" ] && [ -f "$SHARD2" ]; then
        echo "   ✅ ${QWEN4_QUANT} weights + engram already present."
    else
        echo "   Downloading ${QWEN4_REPO} (${QWEN4_QUANT}/*) into ${MODELS_DIR}..."
        uvx --from "huggingface_hub[hf_xet]" hf download "$QWEN4_REPO" \
            --include "${QWEN4_QUANT}/*" \
            --local-dir "$MODELS_DIR"
        echo "   ✅ ${QWEN4_QUANT} downloaded."
    fi

    if [ -f "$MMPROJ" ]; then
        echo "   ✅ mmproj-BF16.gguf already present."
    else
        echo "   Downloading mmproj-BF16.gguf..."
        uvx --from "huggingface_hub[hf_xet]" hf download "$QWEN4_REPO" \
            "mmproj-BF16.gguf" \
            --local-dir "$MODELS_DIR"
        echo "   ✅ mmproj-BF16.gguf downloaded."
    fi
fi
echo ""

# --- 5. ComfyUI + FreeMemory + comfy-env ---
echo "🎨 [5/7] Setting up ComfyUI & comfy-env..."
if $SKIP_COMFY; then
    echo "   ⏭️  Skipped (--skip-comfy)."
else
    if [ ! -d "comfy-env" ]; then
        uv venv --python python3 comfy-env
    fi
    if [ ! -d "ComfyUI/.git" ]; then
        git clone https://github.com/comfyanonymous/ComfyUI.git ComfyUI
    else
        timeout 20 git -C ComfyUI pull --ff-only 2>/dev/null || true
    fi
    if [ ! -d "ComfyUI/custom_nodes/ComfyUI-FreeMemory/.git" ]; then
        git clone https://github.com/ShmuelRonen/ComfyUI-FreeMemory ComfyUI/custom_nodes/ComfyUI-FreeMemory
    else
        timeout 15 git -C ComfyUI/custom_nodes/ComfyUI-FreeMemory pull --ff-only 2>/dev/null || true
    fi
    echo "   Installing/upgrading PyTorch CUDA + ComfyUI requirements via uv..."
    uv pip install --python comfy-env/bin/python3 --upgrade \
        torch torchvision torchaudio \
        --index-url "$PYTORCH_CUDA_INDEX" \
        --extra-index-url https://pypi.org/simple \
        --index-strategy unsafe-best-match
    uv pip install --python comfy-env/bin/python3 --upgrade -r ComfyUI/requirements.txt
    echo "   ✅ ComfyUI & comfy-env ready."
fi
echo ""

# --- 6. Docker Stack ---
echo "🐳 [6/7] Setting up Docker stack..."
if $SKIP_DOCKER; then
    echo "   ⏭️  Skipped (--skip-docker)."
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    if ! $WORKER_MODE; then
        docker compose pull
        docker compose up -d
        echo "   ✅ Open WebUI & SearXNG running."
    else
        echo "   ℹ️  Worker mode: skipping Open WebUI & SearXNG (running on Pi)."
    fi
    docker compose --profile build build cline-builder
    echo "   ✅ cline-builder image ready."
else
    echo "   ⚠️  Docker daemon not reachable; start Docker Desktop / dockerd and run 'docker compose up -d'."
fi
echo ""

# --- 7. Verification & Launch ---
echo "✅ [7/7] Verifying installation..."
chmod +x start_standalone.sh start_desktop.sh start_router.sh update.sh 2>/dev/null || true
uv run ruff check .
uv run python test_advanced_mover.py >/dev/null
uv run python test_context_compactor.py >/dev/null
uv run python test_model_registry.py >/dev/null
uv run python test_router.py >/dev/null
echo "   ✅ Ruff and all unit tests passed!"
echo ""

if ! $NO_START; then
    if $WORKER_MODE; then
        bash "$SCRIPT_DIR/start_desktop.sh"
    else
        bash "$SCRIPT_DIR/start_standalone.sh"
    fi
fi

echo "--------------------------------------------------------"
echo "🎉 Desktop Bootstrap Complete!"
echo "--------------------------------------------------------"
if $WORKER_MODE; then
    echo "🖥️  Worker API:    http://localhost:8000/health"
    echo "🎨 ComfyUI API:   http://localhost:8188"
    echo "⚠️  REMINDER: Allow inbound LAN ports 8000 & 8188 for your Pi."
else
    echo "🌐 Open WebUI:    http://localhost:3000"
    echo "🛡️  Orchestrator:  tail -f orchestrator.log"
    echo "🎨 ComfyUI Log:   tail -f comfyui.log"
fi
echo "🔄 Future updates: ./update.sh"
echo "--------------------------------------------------------"
