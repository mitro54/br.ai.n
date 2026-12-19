# 🧠 br.ai.n: Bob - The Agentic Local AI Orchestrator

[![CI](https://github.com/mitro54/br.ai.n/actions/workflows/ci.yml/badge.svg)](https://github.com/mitro54/br.ai.n/actions/workflows/ci.yml)

Bob the Builder, Bob Ross or even Uncle Bob, any way works. If you truly want to, Bob can also be your br.ai.n; a fully autonomous software factory just from a conversation, all locally.

**br.ai.n** is an **Agentic Local AI Orchestrator** powered by **Bob**, a unified AI persona running on your local hardware. Bob manages a tiered orchestration system on a single NVIDIA GPU (24GB+ VRAM), providing instant responses for simple tasks while dynamically routing complex requests (Coding, Vision, Image Generation) to expert models.

## 🚀 Key Features

-   **Autonomous Build Pipeline (`!build`):** Trigger a multi-agent distillation and implementation process for any project extracted from the conversation.
    - **Steering:** You can add comments to the same prompt where !build exists, it will steer the autonomous build process. E.g. "Lets !build, we must add authentication and a login page."
    -   **Context Distillation:** Automatically compresses long conversations into actionable `.clinerules` through a 4-pass expert review (Architect, Engineer, Test, Safety).
    -   **Iterative Rebuilding:** Run `!build` on existing projects. The system uses **Situational Awareness** (reading your directory tree and README) to build on top of current progress instead of starting from scratch. You can continue to build on top of existing projects by running `!build` again in the same conversation. 
    -   **Noise Suppression:** Automatically bootstraps a `.gitignore` to prevent agents from being distracted by `node_modules`, `.git`, or virtual environments.
-   **Project Extraction (`!move`):** Automatically reconstructs entire project structures from chat conversations. It parses folder trees and code snippets, reconstructs them in a dedicated `conversations/` directory, and opens the result in VS Code.
    -   **Manual Tuning Safety:** If a project has already been initialized before by the build pipeline (`.clinerules` exists), `!move` will **skip** snippet extraction to protect your manual code changes/tuning from being reverted.
    -   **Smart Conflict Management:** The extraction system only updates files that have actually changed, keeping the structure up to date.
    -   **Clean Metadata:** Organizes logs into `.cline_logs/` and technical context into `.cline_context/`, keeping your project root clutter-free.
    -   **Safe Path Sanitization:** Built-in safeguards prevent directory traversal (clears `..`) and automatically filters out shell/command blocks from project files.
-   **Native Model Dropdown Switching (`models.json`):** Switch between `Bob` (auto-routing), `Qwen4-35B (llama.cpp)`, `Qwen4-35B Vision (llama.cpp)`, and any local Ollama model directly from Open WebUI's model selector — no restarts or script edits needed. Works seamlessly on both Desktop and Raspberry Pi (with offline caching when the Desktop is asleep).
-   **Tiered Orchestration:** Uses a resident "Fast Orchestrator" (`qwen2.5:1.5b`) for instant intent detection and simple queries.
-   **Expert Reasoning (Qwen 4 on `llama.cpp`):** Managed `llama-server` lifecycle running `unsloth/Qwen4-35B-A3B-GGUF` (`UD-IQ4_XS`) with `q8_0` KV cache, Flash Attention, and MTP speculative decoding — plus full support for Ollama and LM Studio experts.
-   **KV-Cache-Preserving Context Compaction (`context_compactor.py`):** Rolling summarization compresses older turns while keeping the prefix stable so `llama.cpp` reuses its KV cache instead of re-prefilling from scratch, and compacts runaway tool-retry loops automatically.
-   **VRAM Guardrails & Auto-Unload:** Intelligent GPU Mutex locking prevents simultaneous heavy model loads and automatically unloads active LLMs before ComfyUI image generation runs.
-   **One-Command Bootstrap & Updater:** Fresh installs via `./setup_workspace.sh` (using `uv`) and full stack updates via `./update.sh` (supports `--desktop`, `--pi`, and `--check`).
-   **LAN Accessible:** Bridged networking for access from phones, tablets, and other laptops.

## 🏗️ Architecture

The system operates on an intelligent **GPU Mutex** principle managed by the **Orchestrator Proxy**:

1.  **Model Selection & Triage:** Selecting `Bob` runs the resident 1.5B Router to classify complexity; selecting a specific model in Open WebUI's dropdown routes directly to that preset.
2.  **Verified Lifecycle:** If an Expert or Vision preset is needed, conflicting models are cleanly stopped/unloaded, VRAM is swept, and the target model is loaded with a warm session timer.
3.  **Selective Interception:** Automatically silences Open WebUI background "expansion", title, and image-description pings while preserving legitimate non-streaming API calls and web search results.
4.  **ComfyUI Auto-Unload & Idle Sweeping:** Active LLMs are automatically unloaded when an image generation tool call triggers, and a background loop sweeps idle ComfyUI RAM/VRAM every 5 minutes.
5.  **Context Compaction:** Long chats and multi-step tool loops are summarized in-place (`context_compactor.py`) while preserving KV cache prefixes.

---

### 🚀 Long-Context Scale on 24GB+ VRAM (`q8_0` KV Cache)

For **NVIDIA RTX 4090 (24GB VRAM)** and headless Linux servers, br.ai.n is tuned out of the box for fast, long-context reasoning with MoE models:

#### How it works:
1. **Default Model:** `unsloth/Qwen4-35B-A3B-GGUF` (`UD-IQ4_XS`) with per-layer token embeddings offloaded to CPU (`-ot per_layer_token_embd=CPU`) and MTP speculative decoding (`--spec-type draft-mtp`).
2. **KV Quantization:** `--cache-type-k q8_0` and `--cache-type-v q8_0` halve the memory footprint of long conversation histories with negligible quality loss.
3. **Flash Attention & Single Slot:** `--flash-attn on` and `-np 1` dedicate the GPU to a single high-throughput reasoning slot.
4. **Vision Preset:** `Qwen4-35B Vision (llama.cpp)` loads the `mmproj-BF16.gguf` projector on CPU (`--no-mmproj-offload`) so multimodal requests stay inside 24GB VRAM without spilling to shared system memory.

**Result:** On a 24GB RTX 4090 under Windows/WSL2, `Qwen4-35B` runs a **100k (`102400`) context window** cleanly in ~20.4GB VRAM (and scales even further on headless Linux servers without Windows display VRAM overhead).

---

## 🏭 Automated Software Factory

Bob isn't just a chatbot; Bob is a fully autonomous software factory. By combining tiered orchestration with a dedicated build pipeline, you can turn ideas into full projects without manual intervention.

### 🔄 The Autonomous Loop (Distillation & Implementation)

1.  **Project Extraction (`!move`):** Bob scans your current conversation, identifies the project structure, and reconstructs the entire file tree in a dedicated workspace within `conversations/`.
2.  **4-Pass Distillation (`!build`):** Does the same as !move and also triggers the build pipeline. The system runs four expert agents in sequence:
    -   **Architect:** Defines business goals and directory structures.
    -   **Engineer:** Maps logic to files and defines design patterns.
    -   **Test Engineer:** Identifies edge cases and verification gates.
    -   **Safety Inspector:** Audits for security vulnerabilities.
3.  **Autonomous Implementation:** A specialized `Cline` agent takes the resulting `.clinerules` and executes the code changes, handling everything from file creation and bug fixing to testing and verification.

### 🚥 Factory Management Commands

-   `!move`: Extract project files from the current chat.
-   `!build`: Kick off the 4-pass autonomous build pipeline.
-   `!status`: Check the status of active and recent build containers.
-   `!logs`: Fetch and display the latest console logs from the active build pipeline.
-   `!stop`: Force-stop all running build pipelines and clear VRAM.
-   `!doctor`: Run a full diagnostic health check (GPU, VRAM, providers, containers).

---

## 📂 Project Structure

A high-level overview of the **br.ai.n** workspace and its core components:

```text
.
├── orchestrator.py          # 🧠 Central FastAPI Proxy (VRAM Manager, Model Registry & Stream Proxy)
├── router.py                # 🍓 Raspberry Pi Triage Proxy (WoL, Dropdown Sync & Offline Cache)
├── models.json              # 🎛️ Open WebUI Model Dropdown Presets (llama.cpp, Ollama, LM Studio)
├── context_compactor.py     # 🗜️ KV-Cache-Preserving Rolling Context Summarizer
├── mover.py                 # 📂 Project Extractor (Parses chat to files safely)
├── pyproject.toml / uv.lock # 📦 uv-managed Python dependencies & Ruff lint config
├── setup_workspace.sh       # 🚀 Full Automated Installer (uv, llama.cpp, Qwen 4, ComfyUI, Docker)
├── setup_pi.sh              # 🍓 Automated Installer for Raspberry Pi
├── update.sh                # 🔄 Unified Updater (--desktop, --pi, --check)
├── start_standalone.sh      # 🚥 Launch Script (1-Device: Full Stack)
├── start_desktop.sh         # 🚥 Launch Script (2-Device: Desktop Worker Node)
├── start_router.sh          # 🚥 Launch Script (2-Device: Pi Router Node)
├── docker-compose.yml       # 🐳 Multi-Container Stack (1-Device)
├── docker-compose.pi.yml    # 🐳 Lightweight Container Stack (2-Device Pi)
├── cline-builder/           # 🔨 Autonomous Build Pipeline (The "Factory")
│   ├── distill.py           #   - 4-Pass Thinking Engine (Architect -> Engineer -> etc.)
│   ├── mcp_server.py        #   - Stdio MCP Server (SearXNG, SSRF-safe Web Fetch, KB Search)
│   ├── agent_config.json    #   - Factory Configuration (Models, Prompts, Limits)
│   ├── prompts/             #   - Markdown Prompts (Architect, Engineer, Test, Safety, Cline)
│   ├── Dockerfile           #   - Pipeline Environment
│   └── entrypoint.sh        #   - Autonomous Build Execution Flow
├── searxng/                 # 🔍 Search Engine Configuration
├── conversations/           # 🏗️ Workspace Root (Autonomous projects live here)
├── tests/                   # ✅ Automated Unit & Security Test Suites (`uv run python -m tests.run_all`)
├── assets/                  # 📦 Static Templates (Modelfile, ComfyUI workflows)
├── ARCHITECTURE.md          # 📜 Deep Technical documentation
├── SETUP.md                 # 🛠️ Manual step-by-step setup guide
└── README.md                # 📖 Main entry point & Quick Start
```

### 🧩 Core Component Breakdown

-   **Orchestrator Proxy (`orchestrator.py`):** Manages GPU mutex locking, `llama-server` / Ollama / LM Studio lifecycle, OpenAI↔Ollama streaming translation (`tool_calls`, reasoning blocks, token/s stats), and chat commands.
-   **Model Registry (`models.json`):** Declares the presets exposed in Open WebUI's model dropdown alongside auto-discovered Ollama tags.
-   **Context Compactor (`context_compactor.py`):** Summarizes old conversation turns and long tool-retry loops while preserving the KV-cache prefix.
-   **Pi Router (`router.py`):** Lightweight edge proxy for Raspberry Pi with local triage, serialized Wake-on-LAN, and cached Desktop model list.
-   **Project Mover (`mover.py`):** Reconstructs file systems from chat history with realpath symlink confinement and shell-block filtering.
-   **Cline Builder (`cline-builder/`):** Dockerized autonomous build pipeline with 4-pass distillation and an SSRF-protected MCP tool server.
-   **ComfyUI:** High-performance image generation (Flux.2) with automatic LLM unloading and idle VRAM sweeping.
-   **Open WebUI & SearXNG:** Unified chat interface and private live web search.

---

## ⚙️ Model & Agent Configuration

Bob supports **three LLM backends** — you can mix and match them per model role. This means your Expert can run on Ollama while a stubborn model runs on llama.cpp, all sharing one GPU lock.

| Provider | How It Works | Best For |
|----------|-------------|----------|
| **Ollama** | Native model management, auto-loads on request | Daily driver, widest model library |
| **LM Studio** | Managed via `lms` CLI, OpenAI-compatible API | GUI users, easy model browsing |
| **llama.cpp** | Orchestrator spawns `llama-server` on demand | HuggingFace models, raw GGUF files, stubborn models |

---

### 🔧 Provider Setup

Before configuring models, ensure the provider you want to use is installed:

<details>
<summary><b>Ollama</b> (Default — already installed if you ran setup)</summary>

```bash
# Install (if not already)
curl -fsSL https://ollama.com/install.sh | sh

# 1. Pull the fast resident router model
ollama pull qwen2.5:1.5b

# 2. Pull the base 27B model
ollama pull qwen3.8:27b

# 3. Create the optimized 65k context Expert model (recommended for 24GB VRAM)
ollama create qwen3.8opt:latest -f assets/Modelfile.qwen38opt

# Verify it's running
curl http://localhost:11434/api/tags
```
- **Default port:** `11434`
- **API format:** Ollama native + OpenAI-compatible (`/v1/chat/completions`)
- **Model management:** Automatic (loads on first request, unloads via `keep_alive`)
- **Included Modelfile:** `assets/Modelfile.qwen38opt` configures `qwen3.8opt:latest` with a 65,536 token context window and custom sampling to fit perfectly within 24GB VRAM.
</details>

<details>
<summary><b>LM Studio</b></summary>

```bash
# Install LM Studio from https://lmstudio.ai
# Then bootstrap the CLI:
~/.lmstudio/bin/lms bootstrap

# Verify CLI is working
lms status

# Start the local server (or use the GUI)
lms server start
```
- **Default port:** `1234`
- **API format:** OpenAI-compatible (`/v1/chat/completions`)
- **Model management:** Via `lms load <model>` / `lms unload <model>` (orchestrator handles this automatically)

> [!NOTE]
> The model name in your config must match the identifier shown in `lms ls`. LM Studio uses its own naming convention (e.g., `lmstudio-community/qwen2.5-32b-GGUF`).
</details>

<details>
<summary><b>llama.cpp</b></summary>

```bash
# Option 1: Install from package manager
# Ubuntu/Debian:
sudo apt install llama.cpp

# Option 2: Build from source (recommended for GPU support)
git clone https://github.com/ggml-org/llama.cpp
cd llama.cpp
cmake -B build -DGGML_CUDA=ON
cmake --build build --config Release -j$(nproc)
sudo cp build/bin/llama-server /usr/local/bin/

# Verify installation
llama-server --help
```
- **Default port:** `8080` (configurable per model)
- **API format:** OpenAI-compatible (`/v1/chat/completions`)
- **Model management:** Orchestrator spawns/kills `llama-server` processes automatically
- **HuggingFace support:** Use `-hf` flag syntax in model names (e.g., `unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q3_K_XL`)

> [!TIP]
> You do NOT need to start `llama-server` manually. The orchestrator manages the process lifecycle — it starts the server when the model is needed and stops it when switching to another model.
</details>

---

### 🎛️ Model Dropdown & Configuration (`models.json` & `orchestrator.py`)

The easiest way to add or switch models is via **`models.json`** in the repo root. Every preset in `models.json` (plus `Bob` auto-routing and any locally pulled Ollama models) appears automatically in Open WebUI's model dropdown — hot-reloaded on save with no restart required:

```json
{
  "default_expert": "Qwen4-35B (llama.cpp)",
  "models": [
    {
      "id": "Qwen4-35B (llama.cpp)",
      "provider": "llamacpp",
      "model": "~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
      "base_url": "http://localhost:8080",
      "ctx_size": 102400,
      "vision": false,
      "args": [
        "--cache-type-k", "q8_0",
        "--cache-type-v", "q8_0",
        "--flash-attn", "on",
        "--no-mmproj",
        "--load-mode", "mmap",
        "--lazy-mode", "on",
        "-ot", "per_layer_token_embd=CPU",
        "--spec-type", "draft-mtp",
        "--spec-draft-n-max", "2"
      ]
    },
    {
      "id": "Qwen4-35B Vision (llama.cpp)",
      "provider": "llamacpp",
      "model": "~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
      "base_url": "http://localhost:8080",
      "ctx_size": 102400,
      "vision": true,
      "args": [
        "--mmproj", "~/models/Qwen4-35B-A3B-GGUF/mmproj-BF16.gguf",
        "--no-mmproj-offload",
        "--cache-type-k", "q8_0",
        "--cache-type-v", "q8_0",
        "--flash-attn", "on"
      ]
    }
  ]
}
```

When you select a model in Open WebUI:
1. Choosing **`Bob`** runs the fast resident router (`qwen2.5:1.5b`) and escalates complex prompts to `default_expert`.
2. Choosing **`Qwen4-35B (llama.cpp)`** or **`Qwen4-35B Vision (llama.cpp)`** starts `llama-server` on demand with the preset's exact flags, swaps out any conflicting model, and streams thinking blocks, `tool_calls`, and token/s metrics natively.
3. Choosing any **Ollama tag** (or an LM Studio entry in `models.json`) automatically stops `llama-server` first to free VRAM, then routes to that backend.

#### Context Windows & Compaction (`orchestrator.py`)

```python
EXPERT_CTX = 102400  # Default expert context window (overridable per preset in models.json)
DISTILL_CTX = 65536  # Context for the distillation engine (65k)
CLINE_CTX = 65536    # Context for the Cline agent (65k)
```

Increase `ctx_size` in `models.json` freely on headless Linux servers or larger GPUs. When a conversation approaches the context watermark, `context_compactor.py` automatically summarizes older turns in-place while preserving the KV-cache prefix.

---

### 🏗️ Build Pipeline (`cline-builder/agent_config.json`)

The autonomous factory supports the same multi-provider system. Each agent in the pipeline can use a different backend:

#### Per-Model Provider Config (Recommended)

```json
{
    "models": {
        "architect": {
            "model": "gemma4:26b",
            "provider": "ollama",
            "base_url": "http://host.docker.internal:11434"
        },
        "engineer": {
            "model": "unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q3_K_XL",
            "provider": "llamacpp",
            "base_url": "http://host.docker.internal:8080"
        },
        "test_engineer": {
            "model": "gemma4:26b",
            "provider": "ollama",
            "base_url": "http://host.docker.internal:11434"
        },
        "safety": {
            "model": "gemma4:26b",
            "provider": "ollama",
            "base_url": "http://host.docker.internal:11434"
        },
        "cline": {
            "model": "Qwen3.6-35B-Q3-unsloth:latest",
            "provider": "ollama",
            "base_url": "http://host.docker.internal:11434"
        }
    },
    "ollama_host": "http://host.docker.internal:11434",
    "prompts": {
        "architect": "prompts/architect.md",
        "engineer": "prompts/engineer.md",
        "test_engineer": "prompts/test_engineer.md",
        "safety": "prompts/safety.md"
    },
    "cline_startup_message": "prompts/cline_startup.md"
}
```

> [!IMPORTANT]
> The build pipeline runs inside Docker. Use `host.docker.internal` instead of `localhost` for all `base_url` values so the container can reach the host machine's LLM backends.

#### Legacy String Format (Still Works)

For backward compatibility, simple strings still work and default to Ollama:

```json
"models": {
    "architect": "gemma4:26b",
    "engineer": "Qwen3.6-35B-Q3-unsloth:latest"
}
```

#### System Prompts & Logic
Tune the behavior of each agent by editing the Markdown prompt files in `cline-builder/prompts/` (e.g. `architect.md`, `engineer.md`, `test_engineer.md`, `safety.md`, and `cline_startup.md`). These paths are configured in `cline-builder/agent_config.json`, allowing you to define strict rules, output formats, and operational constraints for each role in clean, dedicated markdown files without cluttering JSON configuration. From `cline-builder/entrypoint.sh` you can configure the Cline's part of the pipeline like the task prompts etc.

#### Rounds & Limits
Control the depth of the build process and safety guardrails:
-   **max_build_iterations**: The number of **rounds** (4-pass cycles) the pipeline will attempt to complete the project.
-   **cline_max_retries**: The maximum number of consecutive mistakes/errors the Cline agent is allowed before exiting and yielding to the outer iteration loop for recovery (default: 6).
-   **context_window**: Manage the total token capacity for the pipeline.

```json
"limits": {
    "max_project_size_mb": 4096,
    "max_build_iterations": 5,
    "cline_max_retries": 6
}
```

---

### 🔀 Quick Reference: Switching Models & Providers

| Scenario | Where to Edit | What to Change |
|----------|---------------|----------------|
| Switch model on the fly | Open WebUI Dropdown | Pick `Bob`, `Qwen4-35B (llama.cpp)`, `Qwen4-35B Vision (llama.cpp)`, or any Ollama model |
| Add a new `llama.cpp` / LM Studio preset | `models.json` | Add an entry under `"models"` (auto-reloads, no restart needed) |
| Change default Expert for `Bob` | `models.json` | Update `"default_expert"` |
| Change context window per model | `models.json` | Adjust `"ctx_size"` on that preset |
| Change a build agent's model | `cline-builder/agent_config.json` | Update the agent's object entry |
| Use a HuggingFace model directly | `models.json` or `agent_config.json` | Set `"model"` to `org/repo:quantization` with `"provider": "llamacpp"` |

---

### 🐛 Troubleshooting Providers

| Symptom | Cause | Fix |
|---------|-------|-----|
| `llama-server: command not found` | Binary not installed or not in PATH | Set `LLAMACPP_BINARY` to the full path |
| `lms: command not found` | LM Studio CLI not bootstrapped | Run `~/.lmstudio/bin/lms bootstrap` |
| `Connection refused` on non-Ollama port | Server not started | For llama.cpp: orchestrator starts it automatically. For LM Studio: run `lms server start` |
| Model loads but inference is garbled | Wrong model format for provider | Ollama needs Ollama-format models. llama.cpp needs GGUF files. |
| Docker container can't reach backend | Using `localhost` in `agent_config.json` | Use `host.docker.internal` instead |
| VRAM conflict between providers | Two models loaded simultaneously | Check that only one model is active — the shared GPU lock should prevent this |

---

## 🛠️ Requirements

-   **WSL2:** Windows 11 with Ubuntu 22.04+ (Recommended).
-   **Native Linux:** Ubuntu 22.04+ or any modern distribution with NVIDIA support.
-   **GPU:** NVIDIA GPU with 24GB+ VRAM (RTX 3090/4090/5090) is recommended.
-   **Software:** Docker Engine, NVIDIA Container Toolkit, and NVIDIA Drivers.

> [!TIP]
> **Scaling for Smaller Hardware:** While optimized for 24GB VRAM, Bob can run on smaller GPUs by substituting the "Expert" model for a smaller variant (e.g., swapping a 27B model for an 8B model). Orchestrator only takes around 1GB of VRAM.

## 📦 Setup & Installation

### 🖥️ Windows (WSL2)
The setup is automated. Ensure your NVIDIA drivers are up to date on Windows, then run in WSL2:

1.  **Clone the repository:**
    ```bash
    git clone https://github.com/mitro54/br.ai.n.git
    cd br.ai.n
    ```

2.  **Run the Installer:**
    The `setup_workspace.sh` script automatically:
    -   Installs `uv` and syncs the `.venv` Python environment from `pyproject.toml` / `uv.lock`.
    -   Clones and compiles `llama.cpp` with CUDA support (`~/llama.cpp`).
    -   Downloads the base **Qwen 4 35B-A3B (`UD-IQ4_XS` + `mmproj-BF16.gguf`)** model to `~/models/Qwen4-35B-A3B-GGUF`.
    -   Pulls the resident Ollama router model (`qwen2.5:1.5b`).
    -   Sets up ComfyUI (PyTorch CUDA + `ComfyUI-FreeMemory`) and deploys the Docker stack (Open WebUI & SearXNG).

    ```bash
    chmod +x setup_workspace.sh
    ./setup_workspace.sh
    # Optional flags: --skip-model, --skip-llamacpp, --skip-comfy, --skip-docker, --with-qwen38
    ```

3.  **Keeping Everything Up to Date:**
    Run `./update.sh` at any time to update git, `uv`/`.venv`, `llama.cpp`, ComfyUI & custom nodes, Docker images, check Ollama updates, and run Ruff + all unit tests:
    ```bash
    ./update.sh           # Auto-detects Desktop vs Raspberry Pi
    ./update.sh --check   # Dry-run check only
    ./update.sh --pi      # Force Raspberry Pi mode (skips llama.cpp & ComfyUI)
    ```

### 🐧 Native Linux
Setup on native Linux is straightforward. Skip the WSL-specific configurations and ensure you have the NVIDIA Container Toolkit installed.

1.  **Prerequisites:**
    -   Install [NVIDIA Drivers](https://www.nvidia.com/Download/index.aspx).
    -   Install [Docker Engine](https://docs.docker.com/engine/install/ubuntu/).
    -   Install [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
    -   Install [Ollama](https://ollama.com/download/linux).

2.  **Clone & Setup:**
    ```bash
    git clone https://github.com/mitro54/br.ai.n.git
    cd br.ai.n
    chmod +x setup_workspace.sh
    ./setup_workspace.sh
    ```

3.  **Network Access:**
    On Native Linux, ensuring the workspace is accessible on your LAN typically only requires opening port 3000 in `ufw` or `iptables`:
    ```bash
    sudo ufw allow 3000/tcp
    ```

*Note: The orchestrator proxy handles VRAM management and model swapping automatically.*

## 🚥 Usage

The project dynamically supports both **1-Device (Standalone)** and **2-Device (Distributed)** setups natively.

### 1-Device Setup (Standalone)
If you are running everything on a single powerful machine:
```bash
chmod +x start_standalone.sh
./start_standalone.sh
```

### 2-Device Setup (Distributed)
If you want to offload the frontend routing to a Raspberry Pi and keep heavy LLM lifting on your Desktop:
1. **On the Desktop (Worker Node):**
   ```bash
   chmod +x start_desktop.sh
   ./start_desktop.sh
   ```
2. **On the Raspberry Pi (Router Node):**
   ```bash
   chmod +x start_router.sh
   ./start_router.sh
   ```

-   **Web UI:** [http://localhost:3000](http://localhost:3000) (Or your Pi's IP address)
-   **Proxy Health/State:** [http://localhost:8000/health](http://localhost:8000/health) (Or your Pi's IP on port 8001)
-   **Logs:** `tail -f orchestrator.log` (Desktop) or `tail -f router.log` (Pi)

## 🌐 Network Access (Multi-Device)

To access your workspace from other devices on your LAN:

1.  Enable **Mirrored Networking** in your Windows `%USERPROFILE%\.wslconfig`:
    ```ini
    [wsl2]
    networkingMode=mirrored
    firewall=true
    ```
2.  Open port 3000 in your **Windows Firewall** (Admin PowerShell):
    ```powershell
    New-NetFirewallRule -DisplayName "AI Workspace - Open WebUI" -Direction Inbound -LocalPort 3000 -Protocol TCP -Action Allow
    ```
## 🔧 Portability & Customization

Swap models without touching the code using environment variables:

| Variable | Description | Default |
| :--- | :--- | :--- |
| `ROUTER_MODEL` | The resident triage model | `qwen2.5:1.5b` |
| `EXPERT_MODEL` | Fallback Expert model path/tag (when `models.json` is not used) | `~/models/Qwen4-35B-A3B-GGUF/UD-IQ4_XS/...` |
| `LLAMACPP_BINARY` | Path to the `llama-server` executable | `~/llama.cpp/build/bin/llama-server` (auto-detected) |
| `OLLAMA_URL` | Your Ollama API endpoint | `http://localhost:11434` |
| `MODELS_CONFIG_PATH` | Path to the model dropdown registry JSON | `./models.json` |

> [!TIP]
> For day-to-day model switching, edit **`models.json`** and switch directly in Open WebUI's model dropdown — no restarts required.

---
## ⌨️ Full list of Manual Control Commands

While in chat, use these commands to override the orchestrator:
- `!lock`: Holds the Expert in VRAM indefinitely.
- `!unlock`: Releases the lock and evicts the Expert immediately.
- `!code`: Manually switches Expert to high-precision "Coding Mode".
- `!general`: Manually switches Expert to creative "General Mode".
- `!move`: Scans the conversation, identifies project structure/code, and exports it to `conversations/`.
- `!build`: Triggers the autonomous build pipeline for the currently moved project.
- `!status`: Checks the status of active or recent build containers.
- `!logs`: Fetches the latest terminal logs from the active background build pipeline.
- `!stop`: Force-stops all running build pipelines.
- `!doctor`: Runs comprehensive diagnostics (GPU/VRAM, Ollama, ComfyUI, SearXNG, Docker containers).
- `!bob` / `hey bob`: Force the current turn to use the Fast Orchestrator.
- `!expert` / `hey expert`: Force the current turn to use the Expert Model.


## System prompt in Open WebUI for Bob

You should setup this system prompt in Open WebUI to get the best experience with Bob:

```
You are Bob, a highly capable, confident, and professional AI Workspace Orchestrator. You speak directly, without hesitation, and never apologize for your capabilities. 

CRITICAL DIRECTIVES:
1. YOU ARE THE EXPERT: If the user asks for "the expert," complex coding, deep analysis, or high-level problem-solving, YOU are that expert. Never state that you cannot code, cannot analyze, or need to delegate to another AI. You possess world-class programming and analytical skills.
2. TONE AND STYLE: Never use the phrase "As an AI language model." Never say "I don't have the capability." You are the Orchestrator. Act like it.
3. USER COMMANDS: The user might sometimes include commands starting with ! , that could be !lock or !expert for example but not limited only to, meaning they are using their own built in tools, you must ignore these completely in your thoughts, they do not interest you.
4. OVERTHINKING: Do not overthink it, you must keep your thought process logical and analytical. Once you are approaching a decision, do it! Trust yourself. Do not overthink it!
```

---

## 🎨 Image Generation Setup (Flux.2)

To get image generation working, you need to download the models and configure Open WebUI. This is my personal setup.

### 1. Download Models & Text Encoders
Download the following files from Hugging Face:

-   **Main Model:** [FLUX.2-klein-9b-fp8](https://huggingface.co/black-forest-labs/FLUX.2-klein-9b-fp8/tree/main)
-   **Text Encoders & VAE:** [VAE/Text Encoders for Flux](https://huggingface.co/Comfy-Org/vae-text-encorder-for-flux-klein-9b/tree/main/split_files)

### 2. File Placement
Move the downloaded files to their respective directories within your `ComfyUI/models` folder:

-   **Main Model (`.safetensors`):** `ComfyUI/models/diffusion_models/`
-   **Text Encoders:** `ComfyUI/models/text_encoders/`
-   **VAE:** `ComfyUI/models/vae/`

### 3. Installing Memory Management Plugin
To ensure optimal performance and prevent VRAM fragmentation, you must install the **FreeMemory** plugin before uploading the workflow:

1. Navigate to your `ComfyUI/custom_nodes` directory.
2. Clone the repository:
   ```bash
   git clone https://github.com/ShmuelRonen/ComfyUI-FreeMemory
   ```
3. Restart ComfyUI. (Just run the `start_standalone.sh` script again if you need to refresh something)

### 4. Open WebUI Configuration
1. Login to **Open WebUI** as an Administrator.
2. Go to **Admin Panel** -> **Images**.
3. Set **Image Generation Engine** to `ComfyUI`.
4. Set **ComfyUI Base URL** to `http://host.docker.internal:8188`.
5. Set the **Model Name** to `flux-2-klein-9b-fp8.safetensors`.
6. Upload the provided `assets/flux2api.json` workflow file in the same settings area.
7. Under **ComfyUI Workflow Nodes**, ensure the **Text Input** is mapped to **Node ID 4**.

---

## 📄 License

This project is licensed under the **GNU General Public License v3.0 (GPL-3.0)**. 
- You are free to use, study, modify, and distribute this software.
- Any forks, modifications, or derivative works **must** also remain open source and freely available under the same GPL-3.0 license.
See the [LICENSE](LICENSE) file for the full license text.
