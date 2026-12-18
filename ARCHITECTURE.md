# 🧠 Project Architecture: Agentic Local AI Orchestrator (Bob)

## 1. System Context & Goals
**Goal:** Build a fully localized, unified, and agent-driven AI workspace ("Bob") running on a single NVIDIA GPU (24GB+ VRAM recommended) via Windows Subsystem for Linux (WSL2).
**Scalability:** While optimized for 24GB VRAM (allowing for large expert models like Qwen 27B), the system can be scaled down to 8GB-12GB VRAM by selecting smaller expert models (e.g., Llama-3-8B).
**Capabilities:** Text generation, complex coding, vision (image analysis), voice transcription, document RAG, live web search, and image generation.
**Accessibility:** The workspace must be accessible from the local area network (LAN), allowing phones, tablets, and other laptops to utilize the host's GPU resources via a unified web interface.
**Key Constraint:** The system must use a **Tiered Orchestration** approach to provide instant responses for simple tasks while dynamically routing heavy tasks to expert models, managing VRAM aggressively to prevent OOM on a 24GB budget.

### Distributed Two-Node Architecture
The system supports a split deployment across two physical nodes:

* **Router Node (Raspberry Pi 5, 8GB):** Always-on network entry point. Runs `router.py`, Open WebUI, SearXNG, and the local triage model (`qwen2.5:1.5b` via Ollama on CPU). Handles simple queries locally, syncs the Desktop's model dropdown list (persisted to `.desktop_models_cache.json` when the Desktop is asleep), and forwards complex or explicitly selected Desktop models.
* **Desktop Node (RTX 4090, 24GB VRAM, or Headless Linux GPU Server):** GPU powerhouse. Runs `orchestrator.py`, managed `llama-server` / Ollama experts (35B MoE), ComfyUI, and the `cline-builder` pipeline. Can be asleep — the Pi wakes it via a serialized Wake-on-LAN lock (`_wake_lock`) + parameterized SSH (`create_subprocess_exec`) when heavy tasks arrive.
* **Communication:** The Pi adds an `X-Forwarded-By-Router: true` header when proxying requests to the Desktop. The Desktop detects this header and skips its own triage, routing directly to the requested or default Expert model.
* **Standalone Mode:** The Desktop's `orchestrator.py` works independently without the Pi. The header check is simply ignored when not present.

---

## 2. Hardware Guardrails & VRAM Budget
The system operates on strict VRAM coordination so heavy workloads never collide:

* **Reference GPU:** 1x NVIDIA RTX 4090 (24GB VRAM) — on Windows/WSL2 (~2.1–2.5GB display overhead) or headless Linux (full 24GB available).
* **Default Expert Budget (Qwen 4 35B-A3B `UD-IQ4_XS` via `llama.cpp`):**
  * **Weights (GPU) + CPU-offloaded per-layer embeddings (`-ot per_layer_token_embd=CPU`):** ~19.1GB on GPU
  * **KV Cache (`102400` ctx @ `q8_0` + Flash Attention):** ~1.2GB
  * **Total:** ~20.4GB VRAM (fits comfortably in 24GB under Windows/WSL2, and scales to larger context windows on headless Linux servers)
  * **Vision Preset:** Adds `mmproj-BF16.gguf` on CPU (`--no-mmproj-offload`) to avoid VRAM spill.
* **Rule:** The Expert LLM and ComfyUI image generation models **cannot** occupy VRAM simultaneously and are hard-swapped via the GPU Mutex + automatic LLM unloading.

---

## 3. Architecture Decision Records (ADRs)

### ADR 001: Time-Slicing VRAM over Static Loading
* **Context:** A single 24GB GPU cannot hold both a 35B reasoning LLM and Flux.2 image generation weights simultaneously.
* **Decision:** We aggressively time-slice VRAM. Ollama uses `OLLAMA_KEEP_ALIVE=0`, `llama-server` is stopped automatically whenever switching to an Ollama/LM Studio model or when an image generation tool call triggers (`unload_all_llms_for_comfyui`), and ComfyUI runs with default dynamic VRAM management plus periodic `/free` sweeps.

### ADR 002: GPU Mutex via Intelligent Proxy (The "Orchestrator")
* **Context:** Independent services (Ollama, ComfyUI) cannot coordinate VRAM usage natively, and reloading large models causes lag.
* **Decision:** We will implement a **Python FastAPI Proxy** (The Orchestrator) using a tiny resident LLM as a router.
    * All API calls pass through this proxy.
    *   The proxy uses the **Resident Orchestrator** to categorize requests (Fast Path vs. Expert Path).
    *   The proxy maintains an `asyncio.Lock` for the GPU's "Expert Zone" (the remaining ~20GB of VRAM).
    *   Fast Path requests (greetings, simple knowledge) are answered by the Orchestrator immediately.
    *   Expert Path requests (Coding, Vision, RAG) or Image Generations trigger the Mutex lock and model swap.

### ADR 005: Managed Subprocess Lifecycle for llama.cpp
*   **Context:** Native Ollama is great for general tasks, but `llama-server` provides superior control over HuggingFace models, GGUF quants, and KV cache settings.
*   **Decision:** The Orchestrator will act as a **Process Manager** for `llama-server`. 
    *   It spawns instances on-demand with specific flags (`-hf`, `-c`, `-np`).
    *   It uses `asyncio.Event` readiness signals and background health-polling to ensure the server is fully up before routing traffic.
    *   It provides internal APIs (`/internal/model/load`) to allow Dockerized pipelines to trigger host-level model swaps.

### ADR 006: Extended Memory via KV Quantization
*   **Context:** Standard 16-bit KV caches consume significantly more VRAM at long context lengths, risking OOM or shared-memory thrashing on 24GB cards.
*   **Decision:** We enforce **`q8_0` KV Cache Quantization** and **Flash Attention** across `llama.cpp` expert presets, keeping 100k+ contexts fast and memory-efficient.

### ADR 007: Dynamic Model Registry (`models.json`) & Native Dropdown Switching
*   **Context:** Switching between text, vision, and alternate Ollama/GGUF models previously required editing `orchestrator.py` and restarting the server.
*   **Decision:** `orchestrator.py` hot-reloads `models.json` and merges it with live Ollama tags on `/api/tags`, `/v1/models`, and `/api/show`. Selecting any model in Open WebUI's dropdown routes directly to that backend and swaps VRAM cleanly; on 2-device deployments, `router.py` mirrors this list and caches it to disk for offline wake-ups.

### ADR 008: KV-Cache-Preserving Context Compaction (`context_compactor.py`)
*   **Context:** Hard-truncating oldest messages destroys `llama.cpp`'s KV cache prefix (forcing expensive full re-prefills) and causes context overflow errors during multi-step tool loops.
*   **Decision:** `context_compactor.py` performs rolling summarization on older turns (and sub-turn tool loops when needed) while keeping the compacted prefix stable across subsequent turns so KV cache reuse stays high.

### ADR 004: ComfyUI-to-OpenAI Bridge (Prompt-to-Graph)
*   **Context:** Open WebUI expects DALL-E (OpenAI) schema, while ComfyUI requires a workflow graph JSON.
*   **Decision:** The Orchestrator Proxy will perform **Prompt-to-Graph injection**. 
    *   A template `workflow_api.json` (exported from ComfyUI in API mode) will be stored on disk.
    *   The proxy will read this JSON, inject the user's prompt into the correct node (usually `CLIPTextEncode`), post it to ComfyUI's `/prompt` endpoint, and poll the `/history` endpoint for the resulting image URL.

---

## 4. Core Component Definitions

### A. LLM Engines: The Universal Trio
* **llama.cpp (Managed, Default Expert):** Spawns `llama-server` on demand for `unsloth/Qwen4-35B-A3B-GGUF` (`UD-IQ4_XS` text & Vision presets) and any GGUF/HuggingFace model defined in `models.json`.
* **Ollama (Native):** Resident router (`qwen2.5:1.5b`) and auto-discovered local models.
* **LM Studio (External):** Integration via `lms` CLI for easy model discovery and experimentation.

### B. The Orchestrator & Frontend: Open WebUI
* **Role:** Unified UI, RAG document processing, voice transcription (Whisper), embedding generation, and agentic tool routing.
* **Deployment:** Docker container on `ai-workspace-net`.
* **Agentic Routing:** Utilizes Open WebUI's "Tools" feature to detect intent and route requests to SearXNG or ComfyUI.

### C. Live Web Search & RAG: SearXNG + Open WebUI
* **Role:** 
  * **SearXNG:** Live web search for real-time grounding.
  * **Open WebUI:** Handles document RAG, PDF parsing, and image/video preprocessing before sending context to the Orchestrator. 
* **Deployment:** Docker containers on `ai-workspace-net`.

### D. Image Generation Engine: ComfyUI
* **Role:** Node-based backend for text-to-image workflows.
* **Deployment:** Python `venv` natively in WSL2.
* **Configuration:**
    *   **Configuration & Launch:** Launch ComfyUI with default dynamic VRAM management (recommended for 24GB+ cards like RTX 3090/4090/5090):
        ```bash
        python main.py --listen 0.0.0.0
        ```
    *   Integration: Accessed via the **Orchestrator Proxy** to ensure VRAM safety.

---

## 5. Data Flow & VRAM Orchestration Logic
This flow illustrates the VRAM safety logic when the LLM triggers a heavy tool (Image Generation).

1. **Model Loading:** The requested Expert/Vision model or ComfyUI loads into GPU VRAM under `gpu_lock`.
2. **Selective Interception:** Silences automated Open WebUI background pings (title/suggestion/expansion/image-description) while allowing legitimate non-streaming API calls and multimodal image uploads through intact.
3. **Auto-Unload for ComfyUI:** When an image tool call is emitted in the stream, `unload_all_llms_for_comfyui()` immediately stops `llama-server` and unloads Ollama models so ComfyUI has clean VRAM.
4. **Release & Periodic Sweep:** Orchestrator releases `gpu_lock` after streaming completes; a background loop sweeps idle ComfyUI RAM/VRAM every 5 minutes.
5. **Security Guardrails:**
   * `orchestrator.py` and `mover.py` enforce `os.path.realpath` + `commonpath` symlink confinement inside `conversations/` workspaces.
   * `!clone` validates git URLs and uses `--` option terminators; `router.py` uses parameterized `create_subprocess_exec` with `shlex.quote` and `StrictHostKeyChecking=accept-new`.
   * `cline-builder` web-fetching tools validate DNS resolution and redirect hops to block SSRF against loopback, private LAN, and metadata addresses.

---

## 6. Network & Port Mapping Matrix

| Component | Internal Network DNS | Host Exposed Port | Protocol |
| :--- | :--- | :--- | :--- |
| **Open WebUI** | `open-webui:8080` | `3000` | HTTP |
| **Orchestrator Proxy** | `host.docker.internal:8000` | `8000` | REST/SSE/NDJSON |
| **Pi Router Proxy** *(2-device)* | `host.docker.internal:8001` | `8001` | REST/SSE/NDJSON |
| **llama-server** *(managed)* | `host.docker.internal:8080` | `8080` | OpenAI HTTP/SSE |
| **Ollama** | `host.docker.internal:11434` | `11434` | REST/HTTP |
| **SearXNG** | `searxng:8080` | `None` (Internal only) | JSON/HTTP |
| **ComfyUI** | `host.docker.internal:8188` | `8188` | REST/WS |

*Note: ComfyUI is run outside the core Docker network for easier access to local model `.safetensors` directories, and is accessed via the host IP.*
---

## 7. Autonomous Build Pipeline (The Distiller)

The system includes a dedicated **Dockerized Build Pipeline** (`cline-builder`) for fully autonomous project implementation.

### A. The 4-Pass Distillation Engine
To prevent context window saturation and ensure high-quality code, the pipeline uses a tiered distillation process:
1. **Architect Pass:** Analyzes the conversation to define business goals and directory structures.
2. **Engineer Pass:** Maps logic to files and defines design patterns and build orders.
3. **Test Engineer Pass:** Identifies edge cases and defines verification gates.
4. **Safety Inspector Pass:** Audits the plan for security vulnerabilities and resource safety.

### B. Execution Flow
- **Input:** A `.build_conversation.json` file exported by the `!build` command.
- **Processing:** The `distill.py` engine runs the 4 passes sequentially, loading/unloading models for VRAM efficiency.
- **Output:** A structured `.clinerules` file embedded with critical directives and implementation roadmaps.
- **Implementation:** A `Cline` agent (using the `unsloth/Qwen3.6-35B-A3B:Q3_K_XL` model via `llama-server`) reads the rules and executes code autonomously within a **256k context window**.

### C. Build Constraints
- **Anti-Loop Shield:** The builder is forbidden from attempting the same bug fix more than twice.
- **Chunked Ingestion:** Long conversations are automatically split into 2k-token "extraction chunks" to prevent CPU ingestion stalls during the distillation process.
