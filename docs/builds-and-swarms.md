# Checkpointed Builds, Projects & Subagent Swarms

## Lifecycle
1. **Plan (`!plan <name> <goal>` or Dashboard / VS Code):** Creates or opens `projects/<name>/` (or adopts any existing local git repo via `POST /api/v1/control/projects/adopt`), scaffolds a `uv`-first modular layout if new, and writes `.brain/state.json` in `awaiting_plan_approval`.
2. **Customize:** Choose plan options (`execution_env`, `execution_scope`, `toolchain`, `swarm_mode`, `escalation_policy`), edit steps, or attach steering notes.
3. **Checkpoint Run (`!approve <name>`):** Executes Phase 1 via the LLM tool-calling step executor (`cortex/cerebellum/executor.py`) using the pluggable `ToolRegistry` (`cortex/cerebellum/tools_registry.py`) and pauses in `checkpoint_paused` so you can inspect and test the output (`uv run pytest`).
4. **Live Agent Telemetry:** Watch every active agent's reasoning turns, tool calls, edited files, and test verification live in the Dashboard **Builds** tab via `GET /api/v1/control/swarm/events` (SSE) or pull an instant checkpoint via `GET /api/v1/control/swarm/activity`.
5. **Pause / Redirect / Resume:** Call `!pause <name>`, `!redirect <name> <instruction>`, and `!resume <name>` at any moment.
6. **Promote (`!promote <name>`):** Copies the verified project cleanly to your host PC (`paths.export_dir/<name>`).

## Native Host vs. Docker Sandbox Execution
- **Native Host (`BuildRunner`, default for Action Plans / Dashboard / VS Code):** Runs directly inside the target project folder with strict `resolve_confined_path()` file boundaries, `.env`/`.git`/`.brain` protection, non-shell allowlisted commands (`uv`, `pytest`, `ruff`, `npm`, `python3`, etc.), Phase 1 checkpoints, pause/redirect, live SSE feed, and paid escalation. Best for trusted codebases and fast local iteration.
- **Docker Sandbox (`cline-builder`, triggered via `!build`):** Runs inside an isolated Docker container mounting the project at `/workspace`. Best when installing untrusted dependencies or running fully autonomous builds where OS-level container isolation is desired.

## Provider-Aware Swarms
`SwarmRunner` (`cortex/cerebellum/swarm.py`) integrates directly with `BuildRunner`:
- **Sequential mode:** Executes steps one-by-one, passing context forward.
- **Parallel mode:** Automatically batches consecutive `parallel` steps within the same phase, serializing local GPU tasks (`swarm_local_concurrency = 1`) to prevent 24 GB VRAM collisions while running cloud/paid workers concurrently (`swarm_cloud_concurrency = 4`).
