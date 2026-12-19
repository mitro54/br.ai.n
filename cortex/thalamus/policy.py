"""Subsystem routing policy matrix (`local_only` | `auto_escalate` | `paid_only`).

Provides fast deterministic routing decisions per subsystem and atomic updates to
`brain.toml` for the Web Dashboard, Telegram, VS Code, and chat commands.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cortex.prefrontal.config import (
    RoutingPolicyConfig,
    get_config,
    save_config,
)
from cortex.synapses.paid import (
    BudgetExceededError,
    list_configured_paid_providers,
    resolve_active_paid_provider,
    spend_tracker,
)

VALID_TIERS = frozenset({"local_only", "auto_escalate", "paid_only"})
VALID_SUBSYSTEMS = frozenset(RoutingPolicyConfig.model_fields.keys())


@dataclass
class RouteDecision:
    """Result of evaluating a subsystem's routing policy."""

    subsystem: str
    target: str  # "local" | "paid"
    tier: str
    provider_name: str | None = None
    model: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_policy_tier(subsystem: str) -> str:
    """Return the configured policy tier for a subsystem (defaults to `local_only`)."""
    cfg = get_config()
    if subsystem not in VALID_SUBSYSTEMS:
        return "local_only"
    return str(getattr(cfg.routing.policies, subsystem, "local_only"))


def resolve_route(
    subsystem: str,
    *,
    force_paid: bool = False,
    escalated: bool = False,
    preferred_provider: str | None = None,
) -> RouteDecision:
    """Decide whether `subsystem` should execute locally or on a paid provider."""
    tier = get_policy_tier(subsystem)

    wants_paid = force_paid or tier == "paid_only" or (tier == "auto_escalate" and escalated)
    if not wants_paid:
        return RouteDecision(
            subsystem=subsystem,
            target="local",
            tier=tier,
            reason=f"policy={tier}",
        )

    resolved = resolve_active_paid_provider(preferred=preferred_provider)
    if resolved is None:
        return RouteDecision(
            subsystem=subsystem,
            target="local",
            tier=tier,
            reason="paid_unavailable_fallback_to_local",
        )

    provider_name, pcfg = resolved
    try:
        spend_tracker.check_budget(provider_name, pcfg)
    except BudgetExceededError as e:
        return RouteDecision(
            subsystem=subsystem,
            target="local",
            tier=tier,
            provider_name=provider_name,
            reason=f"budget_exceeded_fallback_to_local ({e})",
        )

    reason = "explicit_paid_override" if force_paid else ("escalated" if escalated else "policy=paid_only")
    return RouteDecision(
        subsystem=subsystem,
        target="paid",
        tier=tier,
        provider_name=provider_name,
        model=pcfg.default_model,
        reason=reason,
    )


def get_routing_matrix_snapshot() -> dict[str, Any]:
    """Return full routing policy matrix, thresholds, and paid provider readiness."""
    cfg = get_config()
    return {
        "default_paid_provider": cfg.routing.default_paid_provider,
        "complexity_threshold": cfg.routing.complexity_threshold,
        "max_local_retries_before_escalate": cfg.routing.max_local_retries_before_escalate,
        "policies": cfg.routing.policies.model_dump(),
        "valid_tiers": sorted(VALID_TIERS),
        "paid_providers": list_configured_paid_providers(),
    }


def update_routing_settings(
    updates: dict[str, Any],
    *,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist routing policy & provider toggles into `brain.toml`.

    Never accepts raw API keys (strictly validated by `save_config`).
    """
    cfg = get_config(config_path=config_path)

    if "default_paid_provider" in updates:
        prov = str(updates["default_paid_provider"]).strip()
        if prov not in cfg.paid_providers:
            raise ValueError(f"Unknown paid provider '{prov}'.")
        cfg.routing.default_paid_provider = prov

    if "complexity_threshold" in updates:
        val = int(updates["complexity_threshold"])
        if not 1 <= val <= 10:
            raise ValueError("complexity_threshold must be between 1 and 10.")
        cfg.routing.complexity_threshold = val

    if "max_local_retries_before_escalate" in updates:
        val = int(updates["max_local_retries_before_escalate"])
        if val < 1 or val > 10:
            raise ValueError("max_local_retries_before_escalate must be between 1 and 10.")
        cfg.routing.max_local_retries_before_escalate = val

    policy_updates = updates.get("policies")
    if isinstance(policy_updates, dict):
        for subsystem, tier in policy_updates.items():
            if subsystem not in VALID_SUBSYSTEMS:
                raise ValueError(f"Unknown subsystem '{subsystem}'. Valid: {sorted(VALID_SUBSYSTEMS)}")
            if tier not in VALID_TIERS:
                raise ValueError(f"Invalid tier '{tier}' for '{subsystem}'. Valid: {sorted(VALID_TIERS)}")
            setattr(cfg.routing.policies, subsystem, tier)

    provider_updates = updates.get("paid_providers")
    if isinstance(provider_updates, dict):
        for pname, pdata in provider_updates.items():
            if pname not in cfg.paid_providers or not isinstance(pdata, dict):
                raise ValueError(f"Unknown paid provider '{pname}'.")
            target_p = cfg.paid_providers[pname]
            if "enabled" in pdata:
                target_p.enabled = bool(pdata["enabled"])
            if "default_model" in pdata:
                target_p.default_model = str(pdata["default_model"]).strip()
            if "daily_budget_usd" in pdata:
                budget = float(pdata["daily_budget_usd"])
                if budget < 0:
                    raise ValueError("daily_budget_usd must be >= 0.")
                target_p.daily_budget_usd = budget
            if "base_url" in pdata:
                target_p.base_url = str(pdata["base_url"]).strip()

    save_config(cfg, config_path=config_path)
    return get_routing_matrix_snapshot()


def format_routing_markdown() -> str:
    """Render the current routing policy matrix and paid provider status for `!routing`."""
    snap = get_routing_matrix_snapshot()
    spend = spend_tracker.summary()

    lines = [
        "🧭 **br.ai.n Routing Policy Matrix**\n",
        (
            f"- **Default Paid Provider:** `{snap['default_paid_provider']}` | "
            f"**Auto-Escalate Retries:** `{snap['max_local_retries_before_escalate']}` | "
            f"**Today's Spend:** `${spend['total_today_usd']:.4f}`"
        ),
        "",
        "| Subsystem | Policy Tier |",
        "| :--- | :---: |",
    ]
    for sub, tier in snap["policies"].items():
        badge = "🏠 `local_only`" if tier == "local_only" else ("⚡ `auto_escalate`" if tier == "auto_escalate" else "☁️ `paid_only`")
        lines.append(f"| `{sub}` | {badge} |")

    lines.append("\n**Paid Providers (keys in `.env`):**")
    lines.append("| Provider | Enabled | Key Set | Default Model | Today / Budget |")
    lines.append("| :--- | :---: | :---: | :--- | :---: |")
    for p in snap["paid_providers"]:
        en = "✅" if p["enabled"] else "— "
        key_ok = "🔑" if p["secret_configured"] else "❌"
        lines.append(
            f"| `{p['name']}` | {en} | {key_ok} | `{p['default_model']}` | "
            f"`${p['today_usd']:.4f} / ${p['daily_budget_usd']:.2f}` |"
        )
    return "\n".join(lines)
