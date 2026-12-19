"""Pauseable, checkpointed, redirectable Python build pipeline state machine (`BuildRunner`).

Executes approved `PlanStep` items sequentially or via swarms, persists exact `.brain/state.json`
after every state transition, pauses cleanly at checkpoints or on user pause requests, supports
mid-run steering redirects, automatically escalates stuck steps to paid models, and updates
component audit entries for the VS Code extension and Web Dashboard.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from cortex.cerebellum.projects import resolve_project_dir
from cortex.cerebellum.state import (
    ComponentAudit,
    PlanStep,
    ProjectBuildState,
    SteeringNote,
    load_project_state,
    save_project_state,
)
from cortex.cerebellum.templates import run_out_of_isolation_tests
from cortex.prefrontal.config import get_config
from cortex.thalamus.escalation import escalate_blocker

logger = logging.getLogger("Bob-Cerebellum-Runner")


@dataclass
class StepOutcome:
    """Result returned by a step executor."""

    ok: bool
    summary: str = ""
    error: str = ""
    audited: bool = False
    tests_passed: bool = False
    touched_files: list[str] | None = None


StepExecutor = Callable[[ProjectBuildState, PlanStep, list[str]], Awaitable[StepOutcome]]


async def default_step_executor(
    build_state: ProjectBuildState,
    step: PlanStep,
    steering: list[str],
) -> StepOutcome:
    """Default verification-backed step executor (runs out-of-isolation tests & records state)."""
    test_res = await run_out_of_isolation_tests(build_state.project_dir)
    passed = bool(test_res.get("passed"))
    return StepOutcome(
        ok=passed,
        summary=f"Executed {step.id} ({test_res.get('command', '')})",
        error="" if passed else test_res.get("output", "Tests failed")[-500:],
        tests_passed=passed,
        audited=(passed and step.subsystem == "builder_safety"),
        touched_files=list(step.files),
    )


class BuildRunner:
    """Manages active pauseable/resumable/redirectable project builds."""

    def __init__(self) -> None:
        self._active_tasks: dict[str, asyncio.Task[ProjectBuildState]] = {}

    def is_running(self, project_name: str) -> bool:
        task = self._active_tasks.get(project_name)
        return task is not None and not task.done()

    def any_running(self) -> bool:
        return any(not t.done() for t in self._active_tasks.values())

    async def execute_until_pause(
        self,
        project_name: str,
        *,
        executor: StepExecutor | None = None,
        projects_dir: str | Path | None = None,
        stop_after_phase: int | None = None,
    ) -> ProjectBuildState:
        """Run pending approved steps until completion, checkpoint, user pause, or failure."""
        proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
        st = load_project_state(proj_dir)
        if st is None:
            raise FileNotFoundError(f"No build state found for project '{project_name}'.")

        if st.lifecycle == "awaiting_plan_approval":
            raise RuntimeError(
                f"Project '{project_name}' is awaiting plan approval. Approve the plan first."
            )

        if stop_after_phase is not None:
            st.stop_after_phase = stop_after_phase

        st.pause_requested = False
        st.lifecycle = "running"
        st.record_event("runner_started", f"stop_after_phase={st.stop_after_phase}")
        save_project_state(proj_dir, st)

        run_step = executor or default_step_executor
        cfg = get_config()
        max_retries = max(1, cfg.routing.max_local_retries_before_escalate)

        for step in st.steps:
            # Reload state from disk so external pause/redirect calls take effect immediately
            latest = load_project_state(proj_dir)
            if latest is not None:
                st.pause_requested = latest.pause_requested
                st.stop_after_phase = latest.stop_after_phase
                st.steering_notes = latest.steering_notes

            if step.status in ("completed", "skipped"):
                continue

            # Stop cleanly if a user requested pause before this step
            if st.pause_requested:
                st.lifecycle = "paused"
                st.active_step_id = step.id
                step.status = "paused"
                st.record_event("paused_by_user", f"Paused before {step.id}")
                save_project_state(proj_dir, st)
                return st

            # Collect any unapplied steering notes to guide this step
            pending_steering = [n.instruction for n in st.steering_notes if not n.applied]

            st.active_step_id = step.id
            step.status = "in_progress"
            st.lifecycle = "running"
            st.record_event("step_started", f"{step.id}: {step.title}")
            save_project_state(proj_dir, st)

            outcome = await run_step(st, step, pending_steering)

            # Retry + automatic paid-model escalation if step failed
            while not outcome.ok and step.retries < max_retries:
                step.retries += 1
                step.last_error = outcome.error
                st.record_event("step_retry", f"{step.id} retry {step.retries}: {outcome.error[:200]}")

                esc = await escalate_blocker(
                    problem_summary=f"Step '{step.title}' failed in project '{st.project_name}'",
                    error_log=outcome.error,
                    subsystem="builder_unblocker",
                    retry_count=step.retries,
                )
                if esc.escalated and esc.guidance:
                    pending_steering.append(f"[Paid Escalation from {esc.provider}/{esc.model}]: {esc.guidance}")
                    st.record_event("escalated_to_paid", f"{esc.provider}/{esc.model} for {step.id}")
                save_project_state(proj_dir, st)
                outcome = await run_step(st, step, pending_steering)

            # Mark steering notes applied once consumed by the step
            for note in st.steering_notes:
                if not note.applied and note.instruction in pending_steering:
                    note.applied = True

            # Update component audit table for VS Code & Dashboard
            now_ts = int(time.time())
            touched = outcome.touched_files or step.files
            for fpath in touched:
                if outcome.ok and outcome.audited:
                    c_status = "verified_audited"
                    reasons = [f"Verified & audited in {step.id}"]
                elif outcome.ok and outcome.tests_passed:
                    c_status = "tests_passing"
                    reasons = [f"Tests passing in {step.id}; awaiting final audit"]
                elif outcome.ok:
                    c_status = "tests_passing"
                    reasons = [outcome.summary or f"Completed {step.id}"]
                else:
                    c_status = "blocked" if step.retries >= max_retries else "needs_work"
                    reasons = [outcome.error or f"Failed in {step.id}"]

                st.components[fpath] = ComponentAudit(
                    path=fpath,
                    name=Path(fpath).name,
                    status=c_status,  # type: ignore[arg-type]
                    tests_passed=outcome.tests_passed,
                    audited=outcome.audited,
                    reasons=reasons,
                    updated_at=now_ts,
                )

            if not outcome.ok:
                step.status = "failed"
                step.last_error = outcome.error
                st.lifecycle = "failed"
                st.record_event("step_failed", f"{step.id}: {outcome.error[:250]}")
                save_project_state(proj_dir, st)
                return st

            step.status = "completed"
            step.last_error = ""
            step.notes = outcome.summary
            st.record_event("step_completed", f"{step.id}: {outcome.summary}")

            # Re-check external pause flag after step finishes
            latest_after = load_project_state(proj_dir)
            if latest_after is not None and latest_after.pause_requested:
                st.pause_requested = True
                st.lifecycle = "paused"
                st.active_step_id = None
                st.record_event("paused_by_user", f"Paused cleanly after {step.id}")
                save_project_state(proj_dir, st)
                return st

            # Check if we hit a requested phase checkpoint or step checkpoint
            has_remaining = any(s.status == "pending" for s in st.steps)
            hit_phase_limit = st.stop_after_phase is not None and step.phase >= st.stop_after_phase
            if has_remaining and (hit_phase_limit or step.checkpoint_after):
                st.lifecycle = "checkpoint_paused"
                st.active_step_id = None
                st.record_event(
                    "checkpoint_paused",
                    f"Completed phase {step.phase} ({step.id}); waiting for user test/review.",
                )
                save_project_state(proj_dir, st)
                return st

            save_project_state(proj_dir, st)

        st.active_step_id = None
        st.lifecycle = "completed"
        st.record_event("build_completed", f"All {len(st.steps)} steps completed.")
        save_project_state(proj_dir, st)
        return st

    def start_background(
        self,
        project_name: str,
        *,
        executor: StepExecutor | None = None,
        projects_dir: str | Path | None = None,
        stop_after_phase: int | None = None,
    ) -> asyncio.Task[ProjectBuildState]:
        """Launch `execute_until_pause` in the background, preventing duplicate runs."""
        if self.is_running(project_name):
            raise RuntimeError(f"Build for '{project_name}' is already running.")
        task = asyncio.create_task(
            self.execute_until_pause(
                project_name,
                executor=executor,
                projects_dir=projects_dir,
                stop_after_phase=stop_after_phase,
            )
        )
        self._active_tasks[project_name] = task
        return task


build_runner = BuildRunner()


def request_pause(project_name: str, *, projects_dir: str | Path | None = None) -> ProjectBuildState:
    """Signal a running build to pause cleanly at the earliest safe boundary."""
    proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
    st = load_project_state(proj_dir)
    if st is None:
        raise FileNotFoundError(f"No build state found for project '{project_name}'.")
    st.pause_requested = True
    if st.lifecycle not in ("completed", "failed"):
        st.lifecycle = "paused"
    st.record_event("pause_requested", "User requested pause.")
    save_project_state(proj_dir, st)
    return st


def redirect_build(
    project_name: str,
    instruction: str,
    *,
    projects_dir: str | Path | None = None,
    next_stop_after_phase: int | None = None,
) -> ProjectBuildState:
    """Inject a steering/redirect instruction into a project at any point in its lifecycle."""
    proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
    st = load_project_state(proj_dir)
    if st is None:
        raise FileNotFoundError(f"No build state found for project '{project_name}'.")
    if not instruction or not instruction.strip():
        raise ValueError("Redirect instruction cannot be empty.")

    st.steering_notes.append(SteeringNote(instruction=instruction.strip()))
    if next_stop_after_phase is not None:
        st.stop_after_phase = next_stop_after_phase
    # Re-open any failed/paused step as pending so resume picks up the new direction cleanly
    for step in st.steps:
        if step.status in ("paused", "failed"):
            step.status = "pending"
            step.retries = 0
            step.last_error = ""
    st.record_event("redirected", instruction.strip()[:250])
    save_project_state(proj_dir, st)
    return st


async def resume_build(
    project_name: str,
    *,
    executor: StepExecutor | None = None,
    projects_dir: str | Path | None = None,
    stop_after_phase: int | None = None,
    clear_phase_limit: bool = False,
) -> ProjectBuildState:
    """Resume a paused or checkpointed project build."""
    proj_dir = resolve_project_dir(project_name, projects_dir=projects_dir)
    st = load_project_state(proj_dir)
    if st is None:
        raise FileNotFoundError(f"No build state found for project '{project_name}'.")
    for step in st.steps:
        if step.status == "paused":
            step.status = "pending"
    if clear_phase_limit:
        st.stop_after_phase = None
        for step in st.steps:
            if step.status == "pending":
                step.checkpoint_after = False
    elif stop_after_phase is not None:
        st.stop_after_phase = stop_after_phase
    elif st.lifecycle == "checkpoint_paused" and st.stop_after_phase is not None:
        # Automatically advance the phase gate by +1 when resuming from a checkpoint
        st.stop_after_phase += 1
    st.pause_requested = False
    st.lifecycle = "running"
    save_project_state(proj_dir, st)

    return await build_runner.execute_until_pause(
        project_name,
        executor=executor,
        projects_dir=projects_dir,
    )
