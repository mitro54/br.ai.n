"""Managed projects, external workspace adoption, Action Plans, checkpoints & promotion routes."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.cerebellum import planner, projects, runner
from cortex.cerebellum.state import load_project_state
from cortex.cerebellum.templates import run_out_of_isolation_tests

router = APIRouter()


@router.get("/projects")
async def control_list_projects():
    """List all managed projects under `projects/` (and adopted workspaces) with progress & audit summaries."""
    return JSONResponse(content={"projects": projects.list_projects()})


@router.post("/projects/adopt")
async def control_adopt_workspace(request: Request):
    """Adopt any existing local repository/workspace into br.ai.n in-place (creates `.brain/state.json`)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    workspace_path = str(body.get("path") or "").strip()
    if not workspace_path:
        return JSONResponse(status_code=400, content={"error": "Field 'path' is required."})
    name = str(body.get("name") or "").strip() or None
    goal = str(body.get("goal") or "").strip()

    try:
        st = projects.adopt_workspace_project(workspace_path, name=name, goal=goal)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except PermissionError as e:
        return JSONResponse(status_code=403, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/projects/{name}/state")
async def control_project_state(name: str):
    """Return full `.brain/state.json` for a project (consumed by Dashboard, Telegram & VS Code)."""
    try:
        proj_dir = projects.resolve_project_dir(name)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    st = load_project_state(proj_dir)
    if st is None:
        return JSONResponse(status_code=404, content={"error": f"No state found for project '{name}'."})
    return JSONResponse(content=st.model_dump())


@router.get("/projects/{name}/review")
async def control_project_review(name: str):
    """Build (and write `CHECKPOINT_REVIEW.md`) summarizing what is built so far & how to test it."""
    from pathlib import Path

    try:
        proj_dir = Path(projects.resolve_project_dir(name)).resolve()
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    st = load_project_state(proj_dir)
    if st is None:
        return JSONResponse(status_code=404, content={"error": f"No state found for project '{name}'."})

    skip_dirs = {".git", ".brain", ".venv", "__pycache__", ".pytest_cache", "node_modules"}
    files_created: list[str] = []
    has_tests = False
    has_pyproject = False
    has_readme = False
    for p in sorted(proj_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(proj_dir)
        if any(part in skip_dirs for part in rel.parts):
            continue
        rel_str = rel.as_posix()
        if rel_str == "CHECKPOINT_REVIEW.md":
            continue
        files_created.append(rel_str)
        if rel.name == "pyproject.toml":
            has_pyproject = True
        if rel.name.lower() == "readme.md":
            has_readme = True
        if "test" in rel.name.lower() or "tests" in rel.parts:
            has_tests = True

    done_steps = [s for s in st.steps if s.status == "completed"]
    pending_steps = [s for s in st.steps if s.status in ("pending", "paused", "in_progress")]
    runnable_now = bool(files_created and (has_tests or has_pyproject))
    if has_pyproject and has_tests:
        test_command = f"cd {proj_dir} && uv run pytest -q"
    elif has_pyproject:
        test_command = f"cd {proj_dir} && uv sync && ls -la"
    elif files_created:
        test_command = f"cd {proj_dir} && ls -la"
    else:
        test_command = ""

    if not done_steps:
        status_summary = "Plan has not executed any phase yet. Approve Phase 1 to generate the initial scaffold."
    elif runnable_now:
        status_summary = (
            f"Completed {len(done_steps)}/{len(st.steps)} step(s) with {len(files_created)} file(s). "
            "You can test the current checkpoint right now using the command below."
        )
    else:
        status_summary = (
            f"Completed {len(done_steps)}/{len(st.steps)} step(s) (core scaffold stage, {len(files_created)} file(s)). "
            "No runnable CLI/tests exist yet; resume the next phase to add entrypoints and tests."
        )

    next_step = pending_steps[0] if pending_steps else None
    md_lines = [
        f"# Checkpoint Review: {st.project_name}",
        "",
        f"- **Lifecycle:** `{st.lifecycle}` ({len(done_steps)}/{len(st.steps)} steps done)",
        f"- **Goal:** {st.goal}",
        f"- **Workspace:** `{proj_dir}`",
        f"- **Runnable now:** {'Yes' if runnable_now else 'Not yet (scaffolding phase)'}",
        "",
        "## Summary",
        status_summary,
        "",
        "## Files Created So Far",
        *(f"- `{f}`" for f in files_created[:40]),
        *(["- *(none yet)*"] if not files_created else []),
        "",
        "## How to Test This Checkpoint",
        f"```bash\n{test_command}\n```" if test_command else "Resume Phase 1/2 first to generate runnable code.",
    ]
    if next_step is not None:
        md_lines.extend(["", "## Next Up", f"- **Phase {next_step.phase}:** {next_step.title} - {next_step.description}"])

    markdown = "\n".join(md_lines) + "\n"
    if done_steps:
        try:
            (proj_dir / "CHECKPOINT_REVIEW.md").write_text(markdown, encoding="utf-8")
        except OSError:
            pass

    return JSONResponse(content={
        "project_name": st.project_name,
        "lifecycle": st.lifecycle,
        "workspace_path": str(proj_dir),
        "steps_completed": len(done_steps),
        "steps_total": len(st.steps),
        "files_created": files_created[:60],
        "has_readme": has_readme,
        "runnable_now": runnable_now,
        "test_command": test_command,
        "status_summary": status_summary,
        "next_phase": (
            {"phase": next_step.phase, "title": next_step.title, "description": next_step.description}
            if next_step is not None
            else None
        ),
        "markdown": markdown,
    })


@router.post("/projects/{name}/plan")
async def control_generate_plan(name: str, request: Request):
    """Generate an editable Action Plan (with user options & checkpoints) before running a build."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    goal = str(body.get("goal") or "").strip()
    if not goal:
        return JSONResponse(status_code=400, content={"error": "Field 'goal' is required."})
    try:
        st = await planner.generate_action_plan(name, goal, use_llm=bool(body.get("use_llm", False)))
        return JSONResponse(content=st.model_dump())
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.patch("/projects/{name}/plan")
async def control_modify_plan(name: str, request: Request):
    """Modify Action Plan options, steps, checkpoint phase limit, or steering notes."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    try:
        st = planner.modify_action_plan(
            name,
            options=body.get("options"),
            steps=body.get("steps"),
            stop_after_phase=body.get("stop_after_phase"),
            clear_stop_after_phase=bool(body.get("clear_stop_after_phase", False)),
            steering_note=body.get("steering_note"),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/approve")
async def control_approve_plan(name: str, request: Request):
    """Approve an Action Plan and start execution (optionally stopping after a phase checkpoint)."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        st = planner.approve_action_plan(
            name,
            stop_after_phase=body.get("stop_after_phase"),
            run_all=bool(body.get("run_all", False)),
        )
        if body.get("execute", True):
            if body.get("background", False):
                runner.build_runner.start_background(name)
            else:
                st = await runner.build_runner.execute_until_pause(name)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/pause")
async def control_pause_build(name: str):
    """Pause a build cleanly and return exact current state insights."""
    try:
        st = runner.request_pause(name)
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})


@router.post("/projects/{name}/resume")
async def control_resume_build(name: str, request: Request):
    """Resume a paused or checkpointed project build."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        st = await runner.resume_build(
            name,
            stop_after_phase=body.get("stop_after_phase"),
            clear_phase_limit=bool(body.get("run_all", False)),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})


@router.post("/projects/{name}/redirect")
async def control_redirect_build(name: str, request: Request):
    """Steer or redirect a project's build direction at any moment."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Expected JSON object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    try:
        instruction = str(body.get("instruction") or "").strip()
        st = runner.redirect_build(
            name,
            instruction,
            next_stop_after_phase=body.get("next_stop_after_phase"),
        )
        return JSONResponse(content=st.model_dump())
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/promote")
async def control_promote_project(name: str, request: Request):
    """Export/promote a managed project out of isolation onto the main PC."""
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    try:
        res = projects.promote_project(
            name,
            export_root=body.get("export_dir"),
            overwrite=bool(body.get("overwrite", True)),
        )
        return JSONResponse(content=res)
    except FileNotFoundError as e:
        return JSONResponse(status_code=404, content={"error": str(e)})
    except (FileExistsError, ValueError) as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.post("/projects/{name}/test")
async def control_test_project(name: str):
    """Run out-of-isolation tests (`uv run pytest`) inside a managed project."""
    try:
        proj_dir = projects.resolve_project_dir(name)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    if not proj_dir.is_dir():
        return JSONResponse(status_code=404, content={"error": f"Project '{name}' not found."})
    res = await run_out_of_isolation_tests(proj_dir)
    return JSONResponse(content=res)
