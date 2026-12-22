"""Standardized `projects/` workspace management, existing-project reuse & host promotion."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from cortex.cerebellum.state import (
    ComponentAudit,
    ProjectBuildState,
    load_project_state,
    save_project_state,
)
from cortex.cerebellum.templates import scaffold_uv_project
from cortex.prefrontal.config import get_config

_BLOCKED_ADOPT_PREFIXES = ("/", "/etc", "/proc", "/sys", "/dev", "/usr", "/bin", "/sbin", "/boot", "/var")
_ADOPT_CODE_EXTS = frozenset({
    ".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".hpp",
    ".sh", ".sql", ".html", ".css", ".toml", ".yaml", ".yml", ".json",
})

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


def _linked_registry_path(projects_dir: str | Path | None = None) -> Path:
    return get_projects_root(projects_dir) / ".linked_projects.json"


def _load_linked_projects(projects_dir: str | Path | None = None) -> dict[str, str]:
    p = _linked_registry_path(projects_dir)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        pass
    return {}


def _save_linked_projects(mapping: dict[str, str], projects_dir: str | Path | None = None) -> None:
    p = _linked_registry_path(projects_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
    tmp.replace(p)


def resolve_project_dir(name: str, projects_dir: str | Path | None = None) -> Path:
    """Resolve a linked external workspace or `projects/<safe_name>` confined under projects root."""
    root = get_projects_root(projects_dir)
    safe_name = sanitize_project_name(name)
    linked = _load_linked_projects(projects_dir)
    if safe_name in linked:
        ext_path = Path(linked[safe_name]).resolve()
        if ext_path.is_dir():
            return ext_path
    candidate = (root / safe_name).resolve()
    if os.path.commonpath([str(root), str(candidate)]) != str(root) or candidate == root:
        raise ValueError(f"Invalid project path for '{name}'.")
    return candidate


def adopt_workspace_project(
    workspace_path: str | Path,
    *,
    name: str | None = None,
    goal: str = "",
    projects_dir: str | Path | None = None,
    max_scan_files: int = 80,
) -> ProjectBuildState:
    """Adopt any existing local repo/folder into br.ai.n in-place (creating `.brain/state.json`).

    Never modifies source code — only scans files into component audit entries and links
    the folder in `projects/.linked_projects.json` so Builds, Dashboard, and VS Code work on it.
    """
    target = Path(os.path.expanduser(str(workspace_path))).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Workspace directory not found: {target}")
    posix = target.as_posix()
    if posix in _BLOCKED_ADOPT_PREFIXES or any(posix.startswith(p + "/") for p in _BLOCKED_ADOPT_PREFIXES if p != "/"):
        raise PermissionError(f"Refused to adopt protected system directory: {target}")
    if target == Path.home().resolve():
        raise PermissionError(f"Refused to adopt entire user home directory: {target}")
    if any(part in (".ssh", ".gnupg", ".aws", ".kube") for part in target.parts):
        raise PermissionError(f"Refused to adopt sensitive credentials directory: {target}")

    proj_name = sanitize_project_name(name or target.name)
    st = load_project_state(target)
    if st is None:
        st = ProjectBuildState(
            project_name=proj_name,
            project_dir=str(target),
            goal=goal or f"Manage and audit existing workspace `{target.name}`",
            lifecycle="idle",
        )
    else:
        st.project_dir = str(target)
        if goal:
            st.goal = goal

    # Scan existing source files (without overwriting already audited entries)
    scanned = 0
    for cur_root, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in _EXPORT_IGNORE and not d.startswith("."))
        for fname in sorted(files):
            if scanned >= max_scan_files:
                break
            fpath = Path(cur_root) / fname
            if fpath.suffix.lower() not in _ADOPT_CODE_EXTS:
                continue
            rel = fpath.relative_to(target).as_posix()
            if rel not in st.components:
                st.components[rel] = ComponentAudit(
                    path=rel,
                    name=fname,
                    status="pending",
                    reasons=["Existing workspace file — not yet audited/tested by br.ai.n"],
                )
            scanned += 1
        if scanned >= max_scan_files:
            break

    st.record_event("workspace_adopted", f"Adopted {target} ({scanned} files indexed)")
    save_project_state(target, st)

    linked = _load_linked_projects(projects_dir)
    linked[proj_name] = str(target)
    _save_linked_projects(linked, projects_dir=projects_dir)
    return st


def list_projects(projects_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """List all managed projects under `projects/` plus linked external workspaces."""
    root = get_projects_root(projects_dir)
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        seen_names.add(child.name)
        st = load_project_state(child)
        if st is not None:
            summary = st.progress_summary()
            items.append({
                "name": st.project_name,
                "path": str(child),
                "goal": st.goal,
                "has_state": True,
                "linked": False,
                **summary,
            })
        else:
            items.append({
                "name": child.name,
                "path": str(child),
                "goal": "",
                "has_state": False,
                "linked": False,
                "lifecycle": "idle",
                "steps_completed": 0,
                "steps_total": 0,
            })

    for lname, lpath in sorted(_load_linked_projects(projects_dir).items()):
        if lname in seen_names:
            continue
        ext = Path(lpath)
        if not ext.is_dir():
            continue
        st = load_project_state(ext)
        if st is not None:
            summary = st.progress_summary()
            items.append({
                "name": st.project_name,
                "path": str(ext),
                "goal": st.goal,
                "has_state": True,
                "linked": True,
                **summary,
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
