# Routing Policy Matrix & Paid Models

Every subsystem in `brain.toml` under `[routing.policies]` can be assigned one of three tiers:

- `local_only` — Always runs on your local GPU/CPU. Never auto-escalates.
- `auto_escalate` — Starts locally; automatically escalates to a paid frontier model when local retries reach `max_local_retries_before_escalate`, error loops repeat, or complexity hits 9+/10.
- `paid_only` — Always routes directly to the configured paid provider (bypassing `gpu_lock` so local VRAM stays untouched).

## Supported Paid Providers (Keys Strictly in `.env`)
`openrouter`, `anthropic`, `openai`, `gemini`, `deepseek`, `dashscope` (Qwen), `moonshot` (Kimi), and `zhipu` (GLM).

Set the corresponding `*_API_KEY` in `.env`, enable the provider in `brain.toml` (or via the Dashboard), and configure `daily_budget_usd`. When a provider hits its daily cap, `br.ai.n` automatically falls back to local execution.
