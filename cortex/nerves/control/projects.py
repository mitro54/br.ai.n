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
