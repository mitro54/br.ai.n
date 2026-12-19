# Routing Policy Matrix & Paid Models

Every subsystem in `brain.toml` under `[routing.policies]` can be assigned one of three tiers:

- `local_only` — Always runs on your local GPU/CPU. Never auto-escalates.
- `auto_escalate` — Starts locally; automatically escalates to a paid frontier model when local retries reach `max_local_retries_before_escalate`, error loops repeat, or complexity hits 9+/10.
- `paid_only` — Always routes directly to the configured paid provider (bypassing `gpu_lock` so local VRAM stays untouched).

## Supported Paid Providers (Keys Strictly in `.env`)
`openrouter`, `anthropic`, `openai`, `gemini`, `deepseek`, `dashscope` (Qwen), `moonshot` (Kimi), and `zhipu` (GLM).

Set the corresponding `*_API_KEY` in `.env`, enable the provider in `brain.toml` (or via the Dashboard), and configure `daily_budget_usd`. When a provider hits its daily cap, `br.ai.n` automatically falls back to local execution.

## Per-Subsystem Local & Paid Model Selection
In the Dashboard (**Routing & Paid**) or directly in `brain.toml` under `[routing.subsystem_models.<subsystem>]`, you can override both the **local model** and the **paid provider + paid model** per subsystem instead of using one global model everywhere:

```toml
[routing.subsystem_models.chat_coding]
local_model = "Qwen4-35B (llama.cpp)"
paid_provider = "anthropic"
paid_model = "claude-sonnet-5-5"

[routing.subsystem_models.builder_architect]
paid_provider = "openai"
paid_model = "gpt-6.3-astra"
```

## Live Model Catalog Sync
Click **Sync** on any Paid Provider card in the Dashboard (or call `GET /api/v1/control/providers/{provider_name}/models`) to fetch the latest live model IDs from that provider's API using its `.env` key, or enter any custom model ID directly.
