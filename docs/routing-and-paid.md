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

## Dynamic Model Catalog & Pricing Sync (Zero Hardcoded Lists)
Model lists and per-token pricing are never hardcoded in `brain.toml`:
1. **Direct Provider `/models` API:** Used first whenever that provider's API key is configured in `.env` (and always public for OpenRouter).
2. **`models.dev` Public Registry:** Automatically populates official newest-first model IDs and USD/1M token pricing for all 8 providers even before you add API keys.
3. **Local Cache (`.paid_models_cache.json`):** Cached for 24 hours for instant startup and offline resilience.

Click **Sync All** or per-provider **Sync** in the Dashboard (or call `POST /api/v1/control/providers/sync-all` / `GET /api/v1/control/providers/{provider_name}/models`) anytime to force a fresh pull, or enter any custom model ID directly.
