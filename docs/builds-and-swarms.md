# Checkpointed Builds, Projects & Subagent Swarms

## Lifecycle
1. **Plan (`!plan <name> <goal>`):** Creates or opens `projects/<name>/` (preserving existing code), scaffolds a `uv`-first modular layout if new, and writes `.brain/state.json` in `awaiting_plan_approval`.
2. **Customize:** Pick plan options (`execution_scope`, `toolchain`, `swarm_mode`, `escalation_policy`), edit steps, or attach steering notes.
3. **Checkpoint Run (`!approve <name>`):** Executes Phase 1 and pauses in `checkpoint_paused` so you can test the output outside isolation (`uv run pytest`).
4. **Pause / Redirect / Resume:** Call `!pause <name>`, `!redirect <name> <instruction>`, and `!resume <name>` at any moment.
5. **Promote (`!promote <name>`):** Copies the verified project cleanly out of isolation onto your main PC (`paths.export_dir/<name>`).

## Provider-Aware Swarms
`SwarmRunner` (`cortex/cerebellum/swarm.py`) supports:
- **Sequential mode:** Passes accumulated context between specialized subagents.
- **Parallel mode:** Serializes local GPU tasks (`swarm_local_concurrency = 1`) to prevent 24 GB VRAM collisions while running cloud/paid workers concurrently (`swarm_cloud_concurrency = 4`).
