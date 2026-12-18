This document outlines the step-by-step process to build the Unified Local AI Workspace. 

---

## ⚡ Quick Start: Automatic Installer & Updater
If you are on Linux or WSL2 with Docker and NVIDIA drivers installed, run the unified bootstrapper (installs `uv`, builds `llama.cpp` with CUDA, downloads Qwen 4 `UD-IQ4_XS` + `mmproj`, pulls `qwen2.5:1.5b`, sets up ComfyUI, and starts the Docker stack):

```bash
chmod +x setup_workspace.sh
./setup_workspace.sh
# Optional flags: --skip-model, --skip-llamacpp, --skip-comfy, --skip-docker, --with-qwen38
```

**For a Distributed (2-Device) Setup:**
If you are offloading the frontend router to a Raspberry Pi, run the Pi-specific installer on that device instead:
```bash
chmod +x setup_pi.sh
./setup_pi.sh
```

**Keeping Either Node Up to Date:**
```bash
./update.sh           # Auto-detects Desktop vs Raspberry Pi
./update.sh --check   # Dry-run version check
```

---

**Prerequisite:** Please read `ARCHITECTURE.md` first to understand the VRAM constraints, network rules, and GPU Mutex locking requirements.

---

## Phase 1: Foundation (WSL2 & Docker)
1. **WSL2 Verification:** Ensure Ubuntu is installed and running on Windows 11. Open your Windows terminal and run:
```bash
   wsl --update
   wsl --set-default-version 2

```

2. **NVIDIA Drivers:** Verify the Windows NVIDIA driver is passing through to WSL2 by opening your Ubuntu terminal and running:
```bash
nvidia-smi

```


*You should see your NVIDIA GPU (e.g., RTX 3090, 4090) listed with its VRAM.*
3. **Docker Installation:** Install Docker Engine and the NVIDIA Container Toolkit inside WSL2 to allow containers to access the GPU.
*Note: Using Docker Desktop for Windows is acceptable, but native Docker inside WSL2 often yields better performance and resource control.*

---

## Phase 2: The LLM Engines (`llama.cpp` + Ollama)

### A. Primary Expert (`llama.cpp` + Qwen 4 35B-A3B)
1. **Build `llama.cpp` with CUDA:**
   ```bash
   git clone https://github.com/ggml-org/llama.cpp.git ~/llama.cpp
   cd ~/llama.cpp
   cmake -B build -DGGML_CUDA=ON -DLLAMA_CURL=ON
   cmake --build build --config Release -j"$(nproc)"
   ```
2. **Download Qwen 4 35B-A3B (`UD-IQ4_XS` + Vision `mmproj`):**
   ```bash
   uv tool install huggingface_hub
   hf download unsloth/Qwen4-35B-A3B-GGUF \
     --include "UD-IQ4_XS/*" --include "mmproj-BF16.gguf" \
     --local-dir ~/models/Qwen4-35B-A3B-GGUF
   ```
   *(The orchestrator automatically detects `~/llama.cpp/build/bin/llama-server` and loads the presets defined in `models.json` on demand.)*

### B. Resident Router & Optional Ollama Experts
1. **Verify Ollama Installation:** Ensure the Ollama service is running.
2. **Pull the resident router model (and any optional Ollama models):**
   ```bash
   # Required resident router model
   ollama pull qwen2.5:1.5b

   # Optional: Ollama-hosted 27B expert (auto-appears in Open WebUI dropdown)
   ollama pull qwen3.8:27b
   ollama create qwen3.8opt:latest -f Modelfile.qwen38opt
   ```

3. **Apply VRAM Guardrail:** Set `OLLAMA_KEEP_ALIVE=0` globally in the Ollama systemd service so idle Ollama models drop from VRAM immediately:
   ```bash
   sudo systemctl edit ollama.service
   ```
   Add under `[Service]`:
   ```ini
   [Service]
   Environment="OLLAMA_KEEP_ALIVE=0"
   ```
   Then reload and restart:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl restart ollama
   ```

---

## Phase 3: Orchestration & Search (Docker Compose)

1. **Create Network:** Set up the custom Docker bridge network.
```bash
docker network create ai-workspace-net
```

2. **SearXNG Config:** Create a folder named `searxng` and a file inside it named `settings.yml`. We will generate a secure key for it:
```bash
mkdir searxng
echo "use_default_settings: True
server:
  port: 8080
  bind_address: \"0.0.0.0\"
  secret_key: \"$(openssl rand -hex 32)\"
search:
  formats:
    - json" > searxng/settings.yml
```

3. **Deploy Core Stack:** Create a `docker-compose.yml` file with the following content:

```yaml
services:
  searxng:
    image: searxng/searxng:latest
    container_name: searxng
    networks:
      - ai-workspace-net
    volumes:
      - ./searxng:/etc/searxng
    environment:
      - SEARXNG_BASE_URL=http://localhost:8080/

  open-webui:
    image: ghcr.io/open-webui/open-webui:latest
    container_name: open-webui
    networks:
      - ai-workspace-net
    ports:
      - "3000:8080"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - open-webui_data:/app/backend/data
    environment:
      - OLLAMA_BASE_URL=http://host.docker.internal:8000
      - IMAGE_GENERATION_ENGINE=openai
      - OPENAI_API_BASE_URL=http://host.docker.internal:8000/v1
      - OPENAI_API_KEY=not-needed
    depends_on:
      - searxng

networks:
  ai-workspace-net:
    driver: bridge

volumes:
  open-webui_data:
```

4. **Launch Stack:**
```bash
docker compose up -d
```

---

## Phase 4: Image Generation Engine (ComfyUI)

1. **Environment:** Create a dedicated Python virtual environment natively in WSL2 using `uv` to isolate dependencies and prevent conflicts.
```bash
uv venv comfy-env
```


2. **Installation:** Clone ComfyUI and install requirements, ensuring PyTorch with CUDA support is installed.
```bash
git clone https://github.com/comfyanonymous/ComfyUI.git
cd ComfyUI
uv pip install --python ../comfy-env/bin/python3 torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu132 --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match
uv pip install --python ../comfy-env/bin/python3 -r requirements.txt
```


3. **Configuration & Launch:** Launch ComfyUI (default dynamic VRAM management is recommended for 24GB+ cards like RTX 3090/4090/5090):
```bash
python main.py --listen 0.0.0.0
```

4. **Export API Workflow:** Open the ComfyUI web interface (`http://localhost:8188`), build your favorite workflow, and click **"Save (API Format)"**. Save this as `workflow_api.json` in your project root.
   * *Note: You must enable "Enable Dev mode" in ComfyUI settings to see the API export button.*

5. **Install Python Environment & Run the Orchestrator Proxy:**
   This repository already includes `orchestrator.py`, `models.json`, `context_compactor.py`, and `mover.py`. Sync the locked `uv` environment and launch:
   ```bash
   uv sync
   uv run python orchestrator.py
   ```
   Or start the entire stack (Docker + Orchestrator + ComfyUI) at once:
   ```bash
   ./start_standalone.sh
   ```
   Verify the proxy is healthy and serving your model dropdown list:
   ```bash
   curl http://localhost:8000/health
   curl http://localhost:8000/v1/models
   ```

---

## Phase 5: Local Network Accessibility (Multi-Device Access)

To access the workspace from your phone, tablet, or another device on your WiFi, you must bridge the WSL2 environment to your local network.

### 1. Enable WSL2 Mirrored Networking
This is the most reliable way to expose WSL2 services to your LAN without complex port forwarding.
1.1 On your **Windows Host**, create or edit `%USERPROFILE%\.wslconfig`.
1.2 Add the following configuration:
```ini
[wsl2]
networkingMode=mirrored
firewall=true
```
1.3 Restart WSL: Open PowerShell and run `wsl --shutdown`, then reopen your terminal.

### 2. Open Windows Firewall
You must allow inbound traffic on the WebUI port (3000). Run this in **PowerShell as Administrator**:
```powershell
New-NetFirewallRule -DisplayName "AI Workspace - Open WebUI" -Direction Inbound -LocalPort 3000 -Protocol TCP -Action Allow
```

### 3. Find Your Desktop's Local IP
In your Windows terminal (CMD or PowerShell), run:
```cmd
ipconfig
```
Look for the **IPv4 Address** under your active network adapter (e.g., `192.168.1.50`).

### 4. Connect from Other Devices
On your phone or tablet:
4.1 Ensure you are on the same WiFi as the desktop.
4.2 Open your mobile browser and navigate to: `http://<YOUR_IP>:3000`.

---

## Phase 6: VRAM Stress Testing & Validation

Run these tests sequentially while monitoring `nvtop` or `nvidia-smi` in a separate terminal.

1. **Test 1 (Baseline):** Boot the system. Verify idle VRAM is ~2.8GB.
2. **Test 2 (RAG & Web Search):** Trigger a complex web search via Open WebUI.
* *Expected Result:* VRAM spikes to ~18GB (Qwen + Embedding model) and drops back down immediately after the text output finishes.


3. **Test 3 (Image Generation):** Request an image via Open WebUI prompt.
* *Expected Result:* ComfyUI loads into the empty VRAM (~12GB used), generates the image, and clears out immediately.

4. **Test 4 (The Mutex Check):** Attempt to send a text prompt *while* an image is generating.
* *Expected Result:* The system should queue the text request rather than crashing the RTX 4090 with an OOM error. The GPU lock ensures serialized access to the Expert/Media slice.

---

## Phase 7: Automating Development & CI/CD Pipeline

To ensure the `orchestrator.py` script and Docker deployment remain stable as you build, a CI/CD pipeline should be implemented.

**If using GitHub for version control:**
1. Create `.github/workflows/ci.yml`.
2. **Linting:** Use `ruff` or `flake8` to validate `orchestrator.py` for Python syntax errors.
3. **Type Checking:** Use `mypy` to ensure async logic is properly typed.
4. **Docker Confidence:** Add a step to run `docker compose build` to verify the syntax and dependencies of the Core Stack.

**Included `.github/workflows/ci.yml`:**
```yaml
name: CI
on: [push, pull_request]

jobs:
  test-proxy:
    runs-on: ubuntu-latest
    steps:
    - uses: actions/checkout@v7
    - name: Set up uv
      uses: astral-sh/setup-uv@v10.4.2
    - name: Install dependencies
      run: uv sync --frozen
    - name: Lint with Ruff
      run: uv run ruff check .
    - name: Run Unit Tests
      run: |
        uv run python test_advanced_mover.py
        uv run python test_context_compactor.py
        uv run python test_model_registry.py
        uv run python test_router.py
        uv run python test_security.py
```
