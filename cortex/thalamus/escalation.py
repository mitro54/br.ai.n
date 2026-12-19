"""Automatic escalation engine & hybrid 'Paid Architect -> Local Grunt Work' helper."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any

from cortex.prefrontal.config import get_config
from cortex.synapses.paid import PaidProviderError, SpendTracker, call_paid_chat
from cortex.thalamus.policy import get_policy_tier, resolve_route

logger = logging.getLogger("Bob-Thalamus-Escalation")


@dataclass
class EscalationResult:
    """Structured result returned when escalating a blocker or hard problem to a paid model."""

    escalated: bool
    provider: str | None = None
    model: str | None = None
    guidance: str = ""
    usage: dict[str, Any] | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def should_escalate(
    subsystem: str,
    *,
    retry_count: int = 0,
    error_repeats: int = 0,
    complexity: int | None = None,
    explicit_trigger: bool = False,
) -> tuple[bool, str]:
    """Evaluate whether a task should escalate from local inference to a paid model."""
    cfg = get_config()
    tier = get_policy_tier(subsystem)

    if explicit_trigger:
        return True, "explicit_user_trigger"

    if tier == "local_only":
        return False, "policy=local_only"

    if tier == "paid_only":
        return True, "policy=paid_only"

    # tier == "auto_escalate"
    max_retries = cfg.routing.max_local_retries_before_escalate
    if retry_count >= max_retries:
        return True, f"retry_threshold_reached ({retry_count} >= {max_retries})"
    if error_repeats >= 2:
        return True, f"anti_loop_error_repeat ({error_repeats}x)"
    if complexity is not None and complexity >= 9:
        return True, f"extreme_complexity ({complexity}/10)"

    return False, "within_local_threshold"


async def escalate_blocker(
    problem_summary: str,
    error_log: str = "",
    code_context: str = "",
    *,
    subsystem: str = "builder_unblocker",
    retry_count: int = 0,
    error_repeats: int = 0,
    force: bool = False,
    preferred_provider: str | None = None,
    tracker: SpendTracker | None = None,
) -> EscalationResult:
    """Escalate a hard problem or stuck build loop to a paid model for a concise fix plan.

    Designed for the hybrid pattern: paid model produces root-cause + concrete workaround/patch
    instructions; local model executes the actual file edits and test loops.
    """
    trigger, trig_reason = should_escalate(
        subsystem,
        retry_count=retry_count,
        error_repeats=error_repeats,
        explicit_trigger=force,
    )
    if not trigger:
        return EscalationResult(escalated=False, reason=trig_reason)

    decision = resolve_route(
        subsystem,
        force_paid=force,
        escalated=True,
        preferred_provider=preferred_provider,
    )
    if decision.target != "paid" or not decision.provider_name:
        return EscalationResult(escalated=False, reason=decision.reason)

    system_prompt = (
        "You are the Principal Escalation Architect for br.ai.n. "
        "A local coding model hit a blocker and needs your focused diagnosis. "
        "Do NOT write verbose boilerplate. Return ONLY:\n"
        "1. **Root Cause** (2-3 sentences max)\n"
        "2. **Exact Fix / Workaround Plan** (numbered, file-specific steps)\n"
        "3. **Verification Command** so the local model can execute and verify the fix itself."
    )

    user_sections = [f"### Problem\n{problem_summary.strip()}"]
    if error_log.strip():
        user_sections.append(f"### Error / Failure Output\n```\n{error_log.strip()[-3500:]}\n```")
    if code_context.strip():
        user_sections.append(f"### Relevant Code Context\n```\n{code_context.strip()[-4500:]}\n```")

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_sections)},
    ]

    try:
        resp = await call_paid_chat(
            decision.provider_name,
            messages,
            model=decision.model,
            temperature=0.2,
            max_tokens=2048,
            tracker=tracker,
        )
        guidance = (
            (resp.get("choices") or [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        return EscalationResult(
            escalated=True,
            provider=decision.provider_name,
            model=decision.model,
            guidance=guidance,
            usage=resp.get("usage"),
            reason=trig_reason,
        )
    except PaidProviderError as e:
        logger.warning("Paid escalation failed (%s): %s", decision.provider_name, e)
        return EscalationResult(
            escalated=False,
            provider=decision.provider_name,
            model=decision.model,
            reason=f"paid_call_failed: {e}",
        )
