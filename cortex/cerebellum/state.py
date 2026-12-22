"""Canonical `.brain/state.json` schema for projects, action plans, checkpoints & audit tracking.

This single persisted state file inside every managed project (`projects/<name>/.brain/state.json`)
drives the pauseable build runner, Dashboard Build Center, Telegram notifications, and the
VS Code extension's verified/audited vs needs-work visualizer.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

LifecycleState = Literal[
    "idle",
    "planning",
    "awaiting_plan_approval",
    "running",
    "checkpoint_paused",
    "paused",
    "verifying",
    "auditing",
    "completed",
    "failed",
]

StepStatus = Literal["pending", "in_progress", "completed", "paused", "failed", "skipped"]
AuditStatus = Literal["verified_audited", "tests_passing", "needs_work", "blocked", "pending"]
SwarmMode = Literal["sequential", "parallel"]


class PlanOption(BaseModel):
    """A configurable decision presented to the user on the Action Plan before execution."""

    id: str
    label: str
    description: str = ""
    choices: list[str] = Field(default_factory=list)
    selected: str = ""


class PlanStep(BaseModel):
    """One executable step/milestone inside an Action Plan."""

    id: str
    title: str
    description: str = ""
    phase: int = 1
    files: list[str] = Field(default_factory=list)
    verification_cmd: str = "uv run pytest"
    checkpoint_after: bool = False
    status: StepStatus = "pending"
    worker_mode: SwarmMode = "sequential"
    subsystem: str = "builder_coder"
    retries: int = 0
    notes: str = ""
    last_error: str = ""


class ComponentAudit(BaseModel):
    """Audit & verification status for one project component/file (read by VS Code & Dashboard)."""

    path: str
    name: str
    status: AuditStatus = "pending"
    tests_passed: bool = False
    audited: bool = False
    reasons: list[str] = Field(default_factory=list)
    updated_at: int = Field(default_factory=lambda: int(time.time()))


class SteeringNote(BaseModel):
    """User steering/redirect instruction injected before or during a build."""

    timestamp: int = Field(default_factory=lambda: int(time.time()))
    author: str = "user"
    instruction: str
    applied: bool = False


class ProjectBuildState(BaseModel):
    """Root schema stored at `<project_dir>/.brain/state.json`."""

    schema_version: int = 1
    project_name: str
    project_dir: str
    exported_path: str | None = None
    lifecycle: LifecycleState = "idle"
    goal: str = ""
    pause_requested: bool = False
    stop_after_phase: int | None = None
    active_step_id: str | None = None
    options: list[PlanOption] = Field(default_factory=list)
    steps: list[PlanStep] = Field(default_factory=list)
    components: dict[str, ComponentAudit] = Field(default_factory=dict)
    steering_notes: list[SteeringNote] = Field(default_factory=list)
    history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: int = Field(default_factory=lambda: int(time.time()))
    updated_at: int = Field(default_factory=lambda: int(time.time()))

    def record_event(self, event: str, detail: str = "") -> None:
        now = int(time.time())
        self.updated_at = now
        self.history.append({"ts": now, "event": event, "detail": detail})
        if len(self.history) > 200:
            self.history = self.history[-200:]

    def progress_summary(self) -> dict[str, Any]:
        total = len(self.steps)
        completed = sum(1 for s in self.steps if s.status == "completed")
        failed = sum(1 for s in self.steps if s.status == "failed")
        pending = sum(1 for s in self.steps if s.status == "pending")
        audit_counts: dict[str, int] = {
            "verified_audited": 0,
            "tests_passing": 0,
            "needs_work": 0,
            "blocked": 0,
            "pending": 0,
        }
        for comp in self.components.values():
            audit_counts[comp.status] = audit_counts.get(comp.status, 0) + 1
        return {
            "lifecycle": self.lifecycle,
            "active_step_id": self.active_step_id,
            "steps_completed": completed,
            "steps_failed": failed,
            "steps_pending": pending,
            "steps_total": total,
            "pause_requested": self.pause_requested,
            "stop_after_phase": self.stop_after_phase,
            "audit_counts": audit_counts,
            "exported_path": self.exported_path,
        }


def state_file_path(project_dir: str | Path) -> Path:
    """Return `<project_dir>/.brain/state.json`."""
    return Path(project_dir) / ".brain" / "state.json"


def load_project_state(project_dir: str | Path) -> ProjectBuildState | None:
    """Load and validate `.brain/state.json` for a project, returning None if absent."""
    p = state_file_path(project_dir)
    if not p.is_file():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    return ProjectBuildState.model_validate(data)


def save_project_state(project_dir: str | Path, build_state: ProjectBuildState) -> Path:
    """Atomically write `.brain/state.json` inside the project directory."""
    p = state_file_path(project_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    build_state.updated_at = int(time.time())
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(build_state.model_dump(), indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def summarize_state_markdown(build_state: ProjectBuildState) -> str:
    """Render an actionable human-readable insights summary of exact build state."""
    prog = build_state.progress_summary()
    lines = [
        f"📋 **Project `{build_state.project_name}` - Build State (`{build_state.lifecycle}`)**",
        f"- **Goal:** {build_state.goal or '_(none set)_'}",
        f"- **Progress:** `{prog['steps_completed']}/{prog['steps_total']}` steps completed"
        + (f" | **Active:** `{build_state.active_step_id}`" if build_state.active_step_id else "")
        + (f" | **Stop After Phase:** `{build_state.stop_after_phase}`" if build_state.stop_after_phase else ""),
    ]
    if build_state.exported_path:
        lines.append(f"- **Promoted to Host:** `{build_state.exported_path}`")

    if build_state.options:
        lines.append("\n**Plan Options:**")
        for opt in build_state.options:
            choices_str = " / ".join(opt.choices)
            lines.append(f"- `{opt.id}` ({opt.label}): **{opt.selected}** _(choices: {choices_str})_")

    if build_state.steps:
        lines.append("\n**Action Plan Steps:**")
        icons = {
            "completed": "✅",
            "in_progress": "🔄",
            "paused": "⏸️",
            "failed": "❌",
            "skipped": "⏭️",
            "pending": "⬜",
        }
        for step in build_state.steps:
            cp = " `[CHECKPOINT]`" if step.checkpoint_after else ""
            err = f" - _Error: {step.last_error}_" if step.last_error else ""
            lines.append(
                f"{icons.get(step.status, '⬜')} **Phase {step.phase} · `{step.id}`** - {step.title}{cp}{err}"
            )

    if build_state.components:
        lines.append("\n**Component Audit Status:**")
        for comp in build_state.components.values():
            reason_txt = f" ({'; '.join(comp.reasons)})" if comp.reasons else ""
            lines.append(f"- `{comp.path}`: `{comp.status}`{reason_txt}")

    unapplied = [n for n in build_state.steering_notes if not n.applied]
    if unapplied:
        lines.append("\n**Pending Steering Notes:**")
        for n in unapplied:
            lines.append(f"- {n.instruction}")

    return "\n".join(lines)
