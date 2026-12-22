"""Action Plan generator, user option editor, and approval gate before build execution."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from cortex.cerebellum.projects import create_or_open_project, resolve_project_dir
from cortex.cerebellum.state import (
    ComponentAudit,
    PlanOption,
    PlanStep,
    ProjectBuildState,
    SteeringNote,
    load_project_state,
    save_project_state,
)
from cortex.hippocampus.workspace import get_symbol_skeleton
from cortex.prefrontal.config import get_config
from cortex.synapses.paid import PaidProviderError, call_paid_chat
from cortex.thalamus.policy import resolve_route

logger = logging.getLogger("Bob-Cerebellum-Planner")


def _is_sandbox_only_active() -> bool:
    try:
        from cortex.nerves.human_adapter import human_adapter

        prop = human_adapter.last_proprioception or {}
        return bool(prop.get("sandbox_only_mode", False))
    except Exception:  # noqa: BLE001
        return False


def _default_plan_options(prefer_uv: bool = True) -> list[PlanOption]:
    """Standard user-selectable options attached to every Action Plan."""
    sandbox_only = _is_sandbox_only_active()
    return [
        PlanOption(
            id="execution_env",
            label="Execution Environment",
            description=(
                "Locked to Docker Sandbox while hu.ma.n Strict Sandbox-Only Mode is active."
                if sandbox_only
                else "Native Host (confined BuildRunner with checkpoints & allowlisted commands) or Docker Sandbox (cline-builder container)."
            ),
            choices=["docker_sandbox"] if sandbox_only else ["native_host", "docker_sandbox"],
            selected="docker_sandbox" if sandbox_only else "native_host",
        ),
        PlanOption(
            id="execution_scope",
            label="Checkpoint Scope",
            description="Run Phase 1 first and pause to test/steer, or run all phases.",
            choices=["phase_1_checkpoint", "all_phases"],
            selected="phase_1_checkpoint",
        ),
        PlanOption(
            id="toolchain",
            label="Toolchain & Packaging",
            description="Prefer modular uv-managed packaging testable outside Docker.",
            choices=["uv_modular", "minimal_stdlib", "existing_toolchain"],
            selected="uv_modular" if prefer_uv else "existing_toolchain",
        ),
        PlanOption(
            id="swarm_mode",
            label="Subagent Execution Mode",
            description="Sequential (single local GPU safe) or Parallel (paid/cloud fan-out).",
            choices=["sequential", "parallel"],
            selected="sequential",
        ),
        PlanOption(
            id="escalation_policy",
            label="Blocker Escalation",
            description="How to handle repeated failures during implementation.",
            choices=["auto_escalate", "local_only", "paid_architect"],
            selected="auto_escalate",
        ),
    ]


def _default_plan_steps(project_name: str, goal: str, is_existing: bool) -> list[PlanStep]:
    """Generate a structured 3-phase checkpointed Action Plan."""
    prefix = "Extend existing" if is_existing else "Create modular"
    return [
        PlanStep(
            id="step_1_foundation",
            title=f"Phase 1: {prefix} architecture & core module",
            description=(
                f"Implement the core data models, interfaces, and primary module logic for: {goal}. "
                "Keep modules cleanly decoupled and uv-testable outside isolation."
            ),
            phase=1,
            files=[f"src/{project_name.replace('-', '_')}/core.py"],
            verification_cmd="uv run pytest -q",
            checkpoint_after=True,
            subsystem="builder_architect",
        ),
        PlanStep(
            id="step_2_features",
            title="Phase 2: Feature implementation & integrations",
            description=(
                "Build out CLI/API entrypoints, error handling, edge cases, and reuse any matching "
                "skills/tools from the br.ai.n Knowledge Base."
            ),
            phase=2,
            files=[f"src/{project_name.replace('-', '_')}/api.py"],
            verification_cmd="uv run pytest -q",
            checkpoint_after=True,
            subsystem="builder_coder",
        ),
        PlanStep(
            id="step_3_verify_audit",
            title="Phase 3: Full verification, safety audit & host promotion readiness",
            description=(
                "Run full automated test suite + ruff lint, complete security & resource safety audit, "
                "and verify the project runs cleanly out of isolation."
            ),
            phase=3,
            files=["tests/test_core.py"],
            verification_cmd="uv run ruff check . && uv run pytest -q",
            checkpoint_after=False,
            subsystem="builder_safety",
        ),
    ]


async def _try_llm_plan_steps(project_name: str, goal: str, skeleton: str) -> list[PlanStep] | None:
    """Optionally ask the configured architect provider (paid if policy=paid_only) for custom steps."""
    decision = resolve_route("builder_architect")
    if decision.target != "paid" or not decision.provider_name:
        return None

    prompt = (
        f"Create a concise 3-phase JSON action plan for project '{project_name}'.\n"
        f"Goal: {goal}\n"
        f"Existing codebase skeleton:\n{skeleton[:3000]}\n\n"
        'Return pure JSON: {"steps": [{"id": "step_1", "title": "...", "description": "...", '
        '"phase": 1, "files": ["..."], "verification_cmd": "uv run pytest -q", "checkpoint_after": true}]}'
    )
    try:
        resp = await call_paid_chat(
            decision.provider_name,
            [
                {"role": "system", "content": "Output ONLY valid JSON matching the requested schema."},
                {"role": "user", "content": prompt},
            ],
            model=decision.model,
            temperature=0.2,
            max_tokens=1500,
        )
        raw = (resp.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`").lstrip("json").strip()
        parsed = json.loads(raw)
        raw_steps = parsed.get("steps")
        if isinstance(raw_steps, list) and raw_steps:
            return [PlanStep.model_validate(s) for s in raw_steps]
    except (PaidProviderError, ValueError, KeyError, TypeError) as e:
        logger.warning("LLM plan generation skipped/fallback: %s", e)
    return None


async def generate_action_plan(
    project_name: str,
    goal: str,
    *,
    projects_dir: str | Path | None = None,
    use_llm: bool = False,
) -> ProjectBuildState:
    """Create or open a managed project and produce an editable Action Plan awaiting user approval."""
    cfg = get_config()
    proj_dir, st, created_new = create_or_open_project(
        project_name,
        goal=goal,
        scaffold_uv=cfg.builder.prefer_uv,
        projects_dir=projects_dir,
    )

    is_existing = not created_new
    skeleton = get_symbol_skeleton(str(proj_dir)) if is_existing else ""

    steps: list[PlanStep] | None = None
    if use_llm:
        steps = await _try_llm_plan_steps(st.project_name, goal, skeleton)
    if not steps:
        steps = _default_plan_steps(st.project_name, goal, is_existing=is_existing)

    st.goal = goal
    st.options = _default_plan_options(prefer_uv=cfg.builder.prefer_uv)
    st.steps = steps
    st.stop_after_phase = 1  # Default safe checkpoint after Phase 1 unless user picks all_phases
    st.lifecycle = "awaiting_plan_approval"
    st.pause_requested = False
    st.active_step_id = None

    # Seed component audit entries for every planned file
    for step in steps:
        for fpath in step.files:
            if fpath not in st.components:
                st.components[fpath] = ComponentAudit(
                    path=fpath,
                    name=Path(fpath).name,
                    status="pending",
                    reasons=[f"Planned in {step.id}"],
                )

    st.record_event("plan_generated", f"{len(steps)} steps (existing_project={is_existing})")
    save_project_state(proj_dir, st)
    return st


def modify_action_plan(
    project_name: str,
    *,
    options: dict[str, str] | None = None,
    steps: list[dict[str, Any]] | None = None,
    stop_after_phase: int | None = None,
    clear_stop_after_phase: bool = False,
    steering_note: str | None = None,
    projects_dir: str | Path | None = None,
) -> ProjectBuildState:
    """Apply user edits to an Action Plan (options, step edits, checkpoint limit, steering notes)."""
    proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
    st = load_project_state(proj_dir)
    if st is None:
        raise FileNotFoundError(f"No build state found for project '{project_name}'. Run !plan first.")

    if options:
        opt_map = {o.id: o for o in st.options}
        for opt_id, chosen in options.items():
            if opt_id not in opt_map:
                raise ValueError(f"Unknown plan option '{opt_id}'.")
            opt = opt_map[opt_id]
            if opt.choices and chosen not in opt.choices:
                raise ValueError(f"Invalid choice '{chosen}' for '{opt_id}'. Valid: {opt.choices}")
            opt.selected = chosen
            if opt_id == "execution_scope":
                st.stop_after_phase = 1 if chosen == "phase_1_checkpoint" else None
            if opt_id == "swarm_mode" and chosen in ("sequential", "parallel"):
                for step in st.steps:
                    if step.status == "pending":
                        step.worker_mode = chosen  # type: ignore[assignment]

    if steps is not None:
        validated = [PlanStep.model_validate(s) for s in steps]
        st.steps = validated

    if clear_stop_after_phase:
        st.stop_after_phase = None
    elif stop_after_phase is not None:
        st.stop_after_phase = int(stop_after_phase)

    if steering_note and steering_note.strip():
        st.steering_notes.append(SteeringNote(instruction=steering_note.strip()))

    st.record_event("plan_modified", f"options={list((options or {}).keys())}, stop_after_phase={st.stop_after_phase}")
    save_project_state(proj_dir, st)
    return st


def approve_action_plan(
    project_name: str,
    *,
    stop_after_phase: int | None = None,
    run_all: bool = False,
    projects_dir: str | Path | None = None,
) -> ProjectBuildState:
    """Mark an Action Plan approved and ready for execution."""
    proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
    st = load_project_state(proj_dir)
    if st is None:
        raise FileNotFoundError(f"No build state found for project '{project_name}'.")
    if not st.steps:
        raise ValueError(f"Project '{project_name}' has no plan steps to approve.")

    if run_all:
        st.stop_after_phase = None
        for step in st.steps:
            step.checkpoint_after = False
    elif stop_after_phase is not None:
        st.stop_after_phase = int(stop_after_phase)

    st.pause_requested = False
    st.lifecycle = "running"
    st.record_event("plan_approved", f"stop_after_phase={st.stop_after_phase}")
    save_project_state(proj_dir, st)
    return st
