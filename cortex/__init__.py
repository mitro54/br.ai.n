"""br.ai.n — Modular neuroanatomical core (`cortex/`) for local and hybrid AI orchestration.

Subsystems:
- cortex.prefrontal:  Executive config (brain.toml), .env secrets, state, app composition root
- cortex.brainstem:   Autonomic & hardware control (VRAM mutex, ComfyUI, host power/GUI, status)
- cortex.synapses:    Model registry & provider adapters (llama.cpp, Ollama, LM Studio, Paid APIs)
- cortex.thalamus:    Routing, triage, policy matrix, escalation, and stream relay
- cortex.cerebellum:  Build pipeline, action plans, checkpoints, projects, and subagent swarms
- cortex.hippocampus: Memory, workspace context, rolling compactor, and unified Knowledge Base
- cortex.nerves:      External interfaces (OpenAI/Ollama API, Control Plane API, Pi gateway, Telegram)
"""

__version__ = "2.0.0-alpha.1"
