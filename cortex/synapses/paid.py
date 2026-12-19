"""Universal paid/cloud LLM provider adapters + daily spend & budget enforcement.

Supports:
- OpenAI-compatible APIs (OpenAI, DeepSeek, Alibaba DashScope/Qwen, Moonshot/Kimi, Zhipu/GLM, custom)
- OpenRouter (aggregator with attribution headers)
- Google Gemini (OpenAI-compatible endpoint)
- Anthropic Messages API (native translation to/from OpenAI chat format)

All API keys are resolved strictly from `.env` via `cortex.prefrontal.secrets.resolve_secret`.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from cortex.prefrontal.config import PaidProviderConfig, get_config
from cortex.prefrontal.secrets import is_secret_configured, resolve_secret
from cortex.prefrontal.state import state
from cortex.synapses.registry import normalize_messages_for_openai

logger = logging.getLogger("Bob-Synapses-Paid")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SPEND_LEDGER_PATH = Path(os.getenv("BRAIN_SPEND_PATH", str(REPO_ROOT / ".brain_spend.json")))

# Approximate USD per 1M tokens (input, output) for local budget tracking (Dec 2026).
_MODEL_PRICING_PER_M: list[tuple[str, tuple[float, float]]] = [
    ("claude-fable", (8.0, 40.0)),
    ("claude-mythos", (8.0, 40.0)),
    ("claude-opus", (4.0, 20.0)),
    ("claude-sonnet", (2.0, 10.0)),
    ("claude-haiku", (0.10, 0.50)),
    ("gpt-6.3-astra", (5.0, 20.0)),
    ("gpt-6.2-astra", (4.0, 16.0)),
    ("gpt-6.2-sol", (2.0, 8.0)),
    ("gpt-6.1-sol", (1.75, 7.0)),
    ("gpt-6.1-terra", (1.0, 4.0)),
    ("gpt-6-luna", (0.25, 1.0)),
    ("gemini-4-carbon", (2.5, 12.0)),
    ("gemini-4-hydrogen", (1.25, 6.0)),
    ("gemini-4-neon", (0.75, 3.0)),
    ("gemini-helium", (0.15, 0.60)),
    ("gemini-3.8-flash", (0.15, 0.60)),
    ("gemini-3.5-flash", (0.10, 0.40)),
    ("gemini-3.1-pro", (1.5, 10.0)),
    ("deepseek-v4-pro", (0.55, 2.20)),
    ("deepseek", (0.15, 0.60)),
    ("qwen4-max", (1.2, 4.8)),
    ("qwen3.8-max", (1.0, 4.0)),
    ("qwen3.7-max", (1.0, 4.0)),
    ("qwen3.8-flash", (0.15, 0.60)),
    ("qwen3.7-plus", (0.4, 1.6)),
    ("kimi-k3", (0.6, 2.5)),
    ("glm-5", (0.5, 2.0)),
    ("glm-4", (0.3, 1.2)),
]
_DEFAULT_PRICE_PER_M = (2.0, 8.0)

_NON_CHAT_MODEL_TOKENS = (
    "whisper",
    "tts",
    "dall-e",
    "embedding",
    "moderation",
    "realtime",
    "sora",
    "transcribe",
    "imagen",
    "veo-",
    "lyria",
    "nano-banana",
    "babbage",
    "davinci",
    "aqa",
)


def _normalize_live_model_ids(provider_name: str, kind: str, entries: list[Any]) -> list[str]:
    """Normalize, deduplicate, and filter live `/models` entries into clean chat/coding IDs."""
    parsed: list[tuple[int, str]] = []
    seen: set[str] = set()
    for item in entries:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = str(item["id"]).strip()
        if kind == "gemini" and mid.startswith("models/"):
            mid = mid[len("models/"):]
        lower = mid.lower()
        # Skip noisy OpenRouter batch/tee duplicates and non-chat audio/image/embedding endpoints
        if kind == "openrouter" and lower.endswith((":batch", ":tee")):
            continue
        if any(tok in lower for tok in _NON_CHAT_MODEL_TOKENS):
            continue
        if provider_name == "openai" and ("audio" in lower or "image" in lower):
            continue
        if mid in seen:
            continue
        seen.add(mid)
        created = int(item.get("created") or 0) if str(item.get("created") or "").isdigit() else 0
        parsed.append((created, mid))

    if kind == "openrouter":
        # Sort newest releases first so frontier models appear at the top of the dropdown
        parsed.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return [mid for _, mid in parsed]

    return sorted(mid for _, mid in parsed)


class PaidProviderError(RuntimeError):
    """Base error for paid provider calls."""


class BudgetExceededError(PaidProviderError):
    """Raised when a paid provider has reached its configured daily USD cap."""


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate USD cost for a request based on model family pricing."""
    lower = (model or "").lower()
    in_price, out_price = _DEFAULT_PRICE_PER_M
    for prefix, prices in _MODEL_PRICING_PER_M:
        if prefix in lower:
            in_price, out_price = prices
            break
    cost = (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0
    return round(cost, 6)


class SpendTracker:
    """Persistent daily token and USD spend tracker with per-provider budget guards."""

    def __init__(self, ledger_path: Path | None = None):
        self._explicit_path = ledger_path

    @property
    def ledger_path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(os.getenv("BRAIN_SPEND_PATH", str(DEFAULT_SPEND_LEDGER_PATH)))

    @staticmethod
    def _today_key() -> str:
        return datetime.now(UTC).strftime("%Y-%m-%d")

    def load(self) -> dict[str, Any]:
        if not self.ledger_path.is_file():
            return {"days": {}}
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), dict):
                return data
        except (OSError, ValueError):
            pass
        return {"days": {}}

    def _save(self, data: dict[str, Any]) -> None:
        try:
            tmp = self.ledger_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self.ledger_path)
        except OSError as e:
            logger.warning("Could not persist spend ledger: %s", e)

    def get_today_spend_usd(self, provider_name: str) -> float:
        data = self.load()
        day = data["days"].get(self._today_key(), {})
        entry = day.get(provider_name, {})
        return float(entry.get("estimated_usd", 0.0))

    def record(
        self,
        provider_name: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: float | None = None,
    ) -> dict[str, Any]:
        data = self.load()
        today = self._today_key()
        day = data["days"].setdefault(today, {})
        entry = day.setdefault(
            provider_name,
            {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "estimated_usd": 0.0},
        )
        usd = estimate_cost_usd(model, prompt_tokens, completion_tokens) if cost_usd is None else float(cost_usd)
        entry["requests"] += 1
        entry["prompt_tokens"] += int(prompt_tokens)
        entry["completion_tokens"] += int(completion_tokens)
        entry["estimated_usd"] = round(float(entry["estimated_usd"]) + usd, 6)
        entry["last_model"] = model
        entry["updated_at"] = int(time.time())
        self._save(data)
        return entry

    def check_budget(self, provider_name: str, provider_cfg: PaidProviderConfig) -> None:
        """Raise BudgetExceededError if daily spend reached or exceeded daily_budget_usd."""
        cap = float(provider_cfg.daily_budget_usd)
        if cap <= 0:
            return
        spent = self.get_today_spend_usd(provider_name)
        if spent >= cap:
            raise BudgetExceededError(
                f"Daily budget reached for '{provider_name}' (${spent:.4f} / ${cap:.2f})."
            )

    def summary(self) -> dict[str, Any]:
        cfg = get_config()
        data = self.load()
        today = self._today_key()
        today_map = data["days"].get(today, {})
        providers_summary: dict[str, Any] = {}
        total_today_usd = 0.0
        for pname, pcfg in cfg.paid_providers.items():
            entry = today_map.get(pname, {})
            spent = float(entry.get("estimated_usd", 0.0))
            total_today_usd += spent
            providers_summary[pname] = {
                "enabled": pcfg.enabled,
                "secret_configured": is_secret_configured(pcfg.api_key_env),
                "daily_budget_usd": pcfg.daily_budget_usd,
                "today_usd": round(spent, 6),
                "remaining_usd": round(max(0.0, pcfg.daily_budget_usd - spent), 6),
                "today_requests": int(entry.get("requests", 0)),
                "today_prompt_tokens": int(entry.get("prompt_tokens", 0)),
                "today_completion_tokens": int(entry.get("completion_tokens", 0)),
            }
        return {
            "date": today,
            "total_today_usd": round(total_today_usd, 6),
            "providers": providers_summary,
        }


spend_tracker = SpendTracker()


def list_configured_paid_providers() -> list[dict[str, Any]]:
    """Return status metadata for all configured paid providers (never leaking keys)."""
    cfg = get_config()
    items: list[dict[str, Any]] = []
    for name, pcfg in cfg.paid_providers.items():
        has_key = is_secret_configured(pcfg.api_key_env)
        models_list = list(pcfg.available_models)
        if pcfg.default_model and pcfg.default_model not in models_list:
            models_list.insert(0, pcfg.default_model)
        items.append({
            "name": name,
            "kind": pcfg.kind,
            "base_url": pcfg.base_url,
            "api_key_env": pcfg.api_key_env,
            "default_model": pcfg.default_model,
            "available_models": models_list,
            "enabled": pcfg.enabled,
            "secret_configured": has_key,
            "ready": bool(pcfg.enabled and has_key and pcfg.default_model),
            "daily_budget_usd": pcfg.daily_budget_usd,
            "today_usd": spend_tracker.get_today_spend_usd(name),
        })
    return items


async def fetch_provider_models(provider_name: str) -> dict[str, Any]:
    """Fetch live model IDs from a paid provider's `/models` endpoint (falling back to curated list)."""
    cfg = get_config()
    pcfg = cfg.paid_providers.get(provider_name)
    if pcfg is None:
        raise PaidProviderError(f"Unknown paid provider: '{provider_name}'")

    fallback_models = list(pcfg.available_models)
    if pcfg.default_model and pcfg.default_model not in fallback_models:
        fallback_models.insert(0, pcfg.default_model)

    api_key = resolve_secret(pcfg.api_key_env)
    # OpenRouter's /api/v1/models endpoint is public and works even without an API key.
    if not api_key and pcfg.kind != "openrouter":
        return {
            "provider": provider_name,
            "source": "configured_fallback",
            "models": fallback_models,
            "note": f"Set {pcfg.api_key_env} in .env to fetch live models from {provider_name}.",
        }

    client = state.http_client
    owns = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=6.0))
        owns = True

    try:
        base = pcfg.base_url.rstrip("/")
        url = f"{base}/models"
        if pcfg.kind == "anthropic":
            headers = {"x-api-key": api_key or "", "anthropic-version": "2023-06-01"}
        elif api_key:
            headers = {"Authorization": f"Bearer {api_key}"}
        else:
            headers = {}

        resp = await client.get(url, headers=headers, timeout=15.0)
        if resp.status_code != 200:
            return {
                "provider": provider_name,
                "source": "configured_fallback",
                "models": fallback_models,
                "note": f"Live fetch returned HTTP {resp.status_code}; showing configured models.",
            }
        raw = resp.json()
        entries = raw.get("data") if isinstance(raw, dict) else raw
        live_ids = _normalize_live_model_ids(provider_name, pcfg.kind, list(entries or []))
        if live_ids:
            return {
                "provider": provider_name,
                "source": "live_api",
                "models": live_ids,
            }
        return {"provider": provider_name, "source": "configured_fallback", "models": fallback_models}
    except (httpx.HTTPError, OSError, ValueError) as e:
        return {
            "provider": provider_name,
            "source": "configured_fallback",
            "models": fallback_models,
            "note": f"Live fetch error ({e}); showing configured models.",
        }
    finally:
        if owns:
            await client.aclose()


def resolve_active_paid_provider(preferred: str | None = None) -> tuple[str, PaidProviderConfig] | None:
    """Resolve an enabled + secret-configured paid provider (preferred first, then default, then any)."""
    cfg = get_config()
    candidates: list[str] = []
    if preferred:
        candidates.append(preferred)
    if cfg.routing.default_paid_provider not in candidates:
        candidates.append(cfg.routing.default_paid_provider)
    for name in cfg.paid_providers:
        if name not in candidates:
            candidates.append(name)

    for name in candidates:
        pcfg = cfg.paid_providers.get(name)
        if pcfg and pcfg.enabled and is_secret_configured(pcfg.api_key_env) and pcfg.default_model:
            return name, pcfg
    return None


def _build_anthropic_payload(
    messages: list[dict],
    model: str,
    max_tokens: int = 4096,
    temperature: float | None = None,
    tools: list[dict] | None = None,
) -> dict[str, Any]:
    """Translate OpenAI-format messages & tools into Anthropic Messages API payload."""
    system_parts: list[str] = []
    anth_messages: list[dict[str, Any]] = []

    for m in normalize_messages_for_openai(messages):
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            if isinstance(content, str) and content.strip():
                system_parts.append(content)
            continue

        if role == "tool":
            tool_block = {
                "type": "tool_result",
                "tool_use_id": str(m.get("tool_call_id") or "tool_call"),
                "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            }
            if anth_messages and anth_messages[-1]["role"] == "user" and isinstance(anth_messages[-1]["content"], list):
                anth_messages[-1]["content"].append(tool_block)
            else:
                anth_messages.append({"role": "user", "content": [tool_block]})
            continue

        if role == "assistant" and m.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            if isinstance(content, str) and content.strip():
                blocks.append({"type": "text", "text": content})
            for idx, tc in enumerate(m.get("tool_calls") or []):
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed_input = json.loads(raw_args) if raw_args.strip() else {}
                    except json.JSONDecodeError:
                        parsed_input = {}
                elif isinstance(raw_args, dict):
                    parsed_input = raw_args
                else:
                    parsed_input = {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"toolu_{idx}"),
                    "name": str(fn.get("name") or ""),
                    "input": parsed_input,
                })
            anth_messages.append({"role": "assistant", "content": blocks})
            continue

        mapped_role = "assistant" if role == "assistant" else "user"
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        anth_messages.append({"role": mapped_role, "content": text})

    if not anth_messages:
        anth_messages.append({"role": "user", "content": ""})

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": anth_messages,
    }
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    if temperature is not None:
        payload["temperature"] = temperature
    if tools:
        anth_tools: list[dict[str, Any]] = []
        for t in tools:
            fn = t.get("function") if isinstance(t, dict) else None
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            anth_tools.append({
                "name": str(fn["name"]),
                "description": str(fn.get("description") or ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            })
        if anth_tools:
            payload["tools"] = anth_tools
    return payload


def _anthropic_response_to_openai(data: dict[str, Any], model: str) -> dict[str, Any]:
    """Translate an Anthropic Messages API JSON response (text + tool_use) into OpenAI chat format."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in data.get("content", []):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text_parts.append(block.get("text", ""))
        elif btype == "tool_use":
            tool_calls.append({
                "id": str(block.get("id") or f"call_{len(tool_calls) + 1}"),
                "type": "function",
                "function": {
                    "name": str(block.get("name") or ""),
                    "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                },
            })
    usage = data.get("usage") or {}
    in_tok = int(usage.get("input_tokens", 0))
    out_tok = int(usage.get("output_tokens", 0))
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": data.get("id", f"chatcmpl-{int(time.time())}"),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": {
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
        },
    }


async def call_paid_chat(
    provider_name: str,
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int = 4096,
    tools: list[dict] | None = None,
    tracker: SpendTracker | None = None,
) -> dict[str, Any]:
    """Execute a non-streaming chat completion against a configured paid provider.

    Enforces `.env`-only secret resolution, daily budget caps, and records spend telemetry.
    Always returns an OpenAI-formatted chat completion dict.
    """
    cfg = get_config()
    pcfg = cfg.paid_providers.get(provider_name)
    if pcfg is None:
        raise PaidProviderError(f"Unknown paid provider: '{provider_name}'")
    if not pcfg.enabled:
        raise PaidProviderError(f"Paid provider '{provider_name}' is disabled in brain.toml.")

    api_key = resolve_secret(pcfg.api_key_env)
    if not api_key:
        raise PaidProviderError(
            f"Missing secret '{pcfg.api_key_env}' in .env for provider '{provider_name}'."
        )

    active_tracker = tracker or spend_tracker
    active_tracker.check_budget(provider_name, pcfg)

    target_model = model or pcfg.default_model
    if not target_model:
        raise PaidProviderError(f"No model specified for paid provider '{provider_name}'.")

    client = state.http_client
    owns_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))
        owns_client = True

    try:
        base = pcfg.base_url.rstrip("/")
        if pcfg.kind == "anthropic":
            url = f"{base}/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            payload = _build_anthropic_payload(
                messages,
                target_model,
                max_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
            )
            resp = await client.post(url, json=payload, headers=headers, timeout=120.0)
            if resp.status_code != 200:
                raise PaidProviderError(f"Anthropic error ({resp.status_code}): {resp.text[:300]}")
            oai_data = _anthropic_response_to_openai(resp.json(), target_model)
        else:
            url = f"{base}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            if pcfg.kind == "openrouter":
                headers["HTTP-Referer"] = "https://github.com/br.ai.n"
                headers["X-Title"] = "br.ai.n"
            is_openai_api = provider_name == "openai" or "api.openai.com" in base.lower()
            token_limit_key = "max_completion_tokens" if is_openai_api else "max_tokens"
            payload = {
                "model": target_model,
                "messages": normalize_messages_for_openai(messages),
                "stream": False,
                token_limit_key: max_tokens,
            }
            if temperature is not None:
                payload["temperature"] = temperature
            if tools:
                payload["tools"] = tools

            resp = await client.post(url, json=payload, headers=headers, timeout=120.0)
            if resp.status_code != 200:
                raise PaidProviderError(f"{provider_name} error ({resp.status_code}): {resp.text[:300]}")
            oai_data = resp.json()

        usage = oai_data.get("usage") or {}
        prompt_toks = int(usage.get("prompt_tokens", 0))
        comp_toks = int(usage.get("completion_tokens", 0))
        active_tracker.record(provider_name, target_model, prompt_toks, comp_toks)
        return oai_data
    finally:
        if owns_client:
            await client.aclose()
