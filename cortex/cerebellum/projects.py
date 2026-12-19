"""Standardized `projects/` workspace management, existing-project reuse & host promotion."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from cortex.cerebellum.state import (
    ProjectBuildState,
    load_project_state,
    save_project_state,
)
from cortex.cerebellum.templates import scaffold_uv_project
from cortex.prefrontal.config import get_config

_EXPORT_IGNORE = frozenset({
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".cline_context",
    ".cline_logs",
    "node_modules",
})


def sanitize_project_name(name: str) -> str:
    """Convert an arbitrary project name into a filesystem-safe slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", (name or "").strip()).strip(".-_")
    if not cleaned:
        raise ValueError("Project name must contain at least one alphanumeric character.")
    return cleaned[:64]


def get_projects_root(projects_dir: str | Path | None = None) -> Path:
    """Resolve and ensure the standardized `projects/` root directory."""
    if projects_dir is not None:
        root = Path(os.path.expanduser(str(projects_dir))).resolve()
    else:
        cfg = get_config()
        root = Path(os.path.expanduser(cfg.paths.projects_dir)).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_project_dir(name: str, projects_dir: str | Path | None = None) -> Path:
    """Resolve `projects/<safe_name>` strictly confined under the projects root."""
    root = get_projects_root(projects_dir)
    safe_name = sanitize_project_name(name)
    candidate = (root / safe_name).resolve()
    if os.path.commonpath([str(root), str(candidate)]) != str(root) or candidate == root:
        raise ValueError(f"Invalid project path for '{name}'.")
    return candidate


def list_projects(projects_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """List all managed projects under `projects/` with build lifecycle and audit summaries."""
    root = get_projects_root(projects_dir)
    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        st = load_project_state(child)
        if st is not None:
            summary = st.progress_summary()
            items.append({
                "name": st.project_name,
                "path": str(child),
                "goal": st.goal,
                "has_state": True,
                **summary,
            })
        else:
            items.append({
                "name": child.name,
                "path": str(child),
                "goal": "",
                "has_state": False,
                "lifecycle": "idle",
                "steps_completed": 0,
                "steps_total": 0,
            })
    return items


def create_or_open_project(
    name: str,
    *,
    goal: str = "",
    scaffold_uv: bool = True,
    projects_dir: str | Path | None = None,
) -> tuple[Path, ProjectBuildState, bool]:
    """Open an existing project (preserving code & state) or initialize a new modular one.

    Returns `(project_path, state, created_new)`.
    """
    proj_dir = resolve_project_dir(name, projects_dir=projects_dir)
    existed = proj_dir.exists()
    proj_dir.mkdir(parents=True, exist_ok=True)

    # Initialize git safety net if not already a git repo
    if not (proj_dir / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=str(proj_dir), check=False)

    if scaffold_uv and not existed:
        scaffold_uv_project(proj_dir, proj_dir.name, description=goal)

    st = load_project_state(proj_dir)
    if st is None:
        st = ProjectBuildState(
            project_name=proj_dir.name,
            project_dir=str(proj_dir),
            goal=goal,
        )
        st.record_event("project_initialized", f"uv_scaffold={scaffold_uv and not existed}")
        save_project_state(proj_dir, st)
    elif goal and goal != st.goal:
        st.goal = goal
        st.record_event("goal_updated", goal[:200])
        save_project_state(proj_dir, st)

    return proj_dir, st, not existed


def promote_project(
    name: str,
    *,
    export_root: str | Path | None = None,
    projects_dir: str | Path | None = None,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Export a managed project out of isolation onto the main PC for direct use & testing."""
    src_dir = resolve_project_dir(name, projects_dir=projects_dir)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Project '{name}' does not exist in {src_dir.parent}.")

    cfg = get_config()
    dest_root = Path(os.path.expanduser(str(export_root or cfg.paths.export_dir))).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    dest_dir = (dest_root / src_dir.name).resolve()

    if dest_dir == src_dir:
        raise ValueError("Export destination cannot be identical to the source project directory.")

    if dest_dir.exists():
        if not overwrite:
            raise FileExistsError(f"Export target already exists: {dest_dir}")
        shutil.rmtree(dest_dir)

    def _ignore_filter(_dir: str, entries: list[str]) -> set[str]:
        return {e for e in entries if e in _EXPORT_IGNORE}

    shutil.copytree(src_dir, dest_dir, ignore=_ignore_filter)

    st = load_project_state(src_dir)
    if st is not None:
        st.exported_path = str(dest_dir)
        st.record_event("promoted", str(dest_dir))
        save_project_state(src_dir, st)

    return {
        "ok": True,
        "project_name": src_dir.name,
        "source_dir": str(src_dir),
        "exported_path": str(dest_dir),
        "run_tests_cmd": f"cd {dest_dir} && uv run pytest",
    }
