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

from cortex.cerebellum.executor import execute_coding_step
from cortex.cerebellum.projects import resolve_project_dir
from cortex.cerebellum.state import (
    ComponentAudit,
    PlanStep,
    ProjectBuildState,
    SteeringNote,
    load_project_state,
    save_project_state,
)
from cortex.cerebellum.swarm import SwarmRunner, SwarmTask
from cortex.cerebellum.telemetry import activity_hub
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
    """Default LLM/tool-calling step executor with KB access and out-of-isolation verification."""
    res = await execute_coding_step(build_state, step, steering)
    return StepOutcome(
        ok=res.ok,
        summary=res.summary,
        error=res.error,
        audited=res.audited,
        tests_passed=res.tests_passed,
        touched_files=res.touched_files,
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

    def _record_step_audit(
        self,
        st: ProjectBuildState,
        step: PlanStep,
        outcome: StepOutcome,
        max_retries: int,
    ) -> None:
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

        idx = 0
        while idx < len(st.steps):
            # Reload state from disk so external pause/redirect calls take effect immediately
            latest = load_project_state(proj_dir)
            if latest is not None:
                st.pause_requested = latest.pause_requested
                st.stop_after_phase = latest.stop_after_phase
                st.steering_notes = latest.steering_notes

            step = st.steps[idx]
            if step.status in ("completed", "skipped"):
                idx += 1
                continue

            # Stop cleanly if a user requested pause before this step
            if st.pause_requested:
                st.lifecycle = "paused"
                st.active_step_id = step.id
                step.status = "paused"
                st.record_event("paused_by_user", f"Paused before {step.id}")
                save_project_state(proj_dir, st)
                return st

            # Collect any unapplied steering notes to guide this step/batch
            pending_steering = [n.instruction for n in st.steering_notes if not n.applied]

            # Check for a consecutive parallel Swarm batch within the same phase
            parallel_batch: list[PlanStep] = [step]
            next_idx = idx + 1
            if step.worker_mode == "parallel":
                j = idx + 1
                while j < len(st.steps):
                    cand = st.steps[j]
                    if cand.status in ("completed", "skipped"):
                        j += 1
                        continue
                    if cand.phase == step.phase and cand.worker_mode == "parallel":
                        parallel_batch.append(cand)
                        j += 1
                    else:
                        break
                next_idx = j

            if len(parallel_batch) >= 2:
                step_map = {s.id: s for s in parallel_batch}
                outcomes: dict[str, StepOutcome] = {}
                for bs in parallel_batch:
                    bs.status = "in_progress"
                st.active_step_id = ",".join(s.id for s in parallel_batch)
                st.lifecycle = "running"
                st.record_event("swarm_batch_started", f"phase={step.phase} steps={list(step_map)}")
                activity_hub.emit(
                    project_name=st.project_name,
                    agent_id=f"{st.project_name}:swarm-phase-{step.phase}",
                    role="swarm",
                    kind="swarm_batch",
                    message=f"Launching parallel swarm batch (Phase {step.phase}): {', '.join(step_map)}",
                )
                save_project_state(proj_dir, st)

                swarm_tasks = [
                    SwarmTask(
                        id=bs.id,
                        role=bs.subsystem,
                        prompt=bs.description,
                        subsystem=bs.subsystem,
                        files_scope=list(bs.files),
                    )
                    for bs in parallel_batch
                ]

                async def _run_batch_worker(
                    task: SwarmTask,
                    _decision,
                    _ctx: str,
                    *,
                    _step_map: dict[str, PlanStep] = step_map,
                    _steering: list[str] = pending_steering,
                    _outcomes: dict[str, StepOutcome] = outcomes,
                ) -> str:
                    bs = _step_map[task.id]
                    local_steering = list(_steering)
                    out = await run_step(st, bs, local_steering)
                    while not out.ok and bs.retries < max_retries:
                        bs.retries += 1
                        bs.last_error = out.error
                        esc = await escalate_blocker(
                            problem_summary=f"Step '{bs.title}' failed in project '{st.project_name}'",
                            error_log=out.error,
                            subsystem="builder_unblocker",
                            retry_count=bs.retries,
                        )
                        if esc.escalated and esc.guidance:
                            local_steering.append(f"[Paid Escalation from {esc.provider}/{esc.model}]: {esc.guidance}")
                        out = await run_step(st, bs, local_steering)
                    _outcomes[task.id] = out
                    if not out.ok:
                        raise RuntimeError(out.error or f"Step {bs.id} failed")
                    return out.summary

                report = await SwarmRunner().run(swarm_tasks, _run_batch_worker, mode="parallel")
                for note in st.steering_notes:
                    if not note.applied and note.instruction in pending_steering:
                        note.applied = True

                any_failed = False
                for bs in parallel_batch:
                    out = outcomes.get(bs.id) or StepOutcome(ok=False, error="Swarm worker did not return an outcome.")
                    self._record_step_audit(st, bs, out, max_retries)
                    if out.ok:
                        bs.status = "completed"
                        bs.last_error = ""
                        bs.notes = out.summary
                    else:
                        bs.status = "failed"
                        bs.last_error = out.error
                        any_failed = True

                st.record_event(
                    "swarm_batch_completed",
                    f"phase={step.phase} all_ok={report.all_ok} duration_ms={report.total_duration_ms}",
                )
                activity_hub.emit(
                    project_name=st.project_name,
                    agent_id=f"{st.project_name}:swarm-phase-{step.phase}",
                    role="swarm",
                    kind="swarm_batch",
                    message=f"Swarm batch Phase {step.phase} finished (ok={report.all_ok}, {report.total_duration_ms}ms)",
                )
                if any_failed:
                    st.lifecycle = "failed"
                    st.active_step_id = None
                    save_project_state(proj_dir, st)
                    return st

                idx = next_idx
                last_step = parallel_batch[-1]
                hit_checkpoint = any(bs.checkpoint_after for bs in parallel_batch)
            else:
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

                self._record_step_audit(st, step, outcome, max_retries)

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
                idx += 1
                last_step = step
                hit_checkpoint = step.checkpoint_after

            # Re-check external pause flag after step/batch finishes
            latest_after = load_project_state(proj_dir)
            if latest_after is not None and latest_after.pause_requested:
                st.pause_requested = True
                st.lifecycle = "paused"
                st.active_step_id = None
                st.record_event("paused_by_user", f"Paused cleanly after {last_step.id}")
                save_project_state(proj_dir, st)
                return st

            # Check if we hit a requested phase checkpoint or step checkpoint
            has_remaining = any(s.status == "pending" for s in st.steps)
            hit_phase_limit = st.stop_after_phase is not None and last_step.phase >= st.stop_after_phase
            if has_remaining and (hit_phase_limit or hit_checkpoint):
                st.lifecycle = "checkpoint_paused"
                st.active_step_id = None
                st.record_event(
                    "checkpoint_paused",
                    f"Completed phase {last_step.phase} ({last_step.id}); waiting for user test/review.",
                )
                activity_hub.emit(
                    project_name=st.project_name,
                    agent_id=f"{st.project_name}:runner",
                    role="runner",
                    kind="checkpoint",
                    message=f"Checkpoint reached after Phase {last_step.phase} ({last_step.id}) — ready for review/steering.",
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
