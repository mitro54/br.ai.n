"""Phase 3 tests: editable Action Plans, checkpoints, pause/redirect/resume, projects/ promotion & swarms."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

import orchestrator
import router
from cortex.cerebellum import executor, planner, projects, runner
from cortex.cerebellum.runner import BuildRunner, StepOutcome
from cortex.cerebellum.state import (
    PlanStep,
    load_project_state,
    summarize_state_markdown,
)
from cortex.cerebellum.swarm import SwarmRunner, SwarmTask
from cortex.cerebellum.telemetry import activity_hub
from cortex.hippocampus.kb_store import KBStore
from cortex.thalamus.policy import RouteDecision


async def test_plan_checkpoint_redirect_resume_and_promote():
    with tempfile.TemporaryDirectory() as tmpdir:
        projects_root = Path(tmpdir) / "projects"
        export_root = Path(tmpdir) / "host_export"

        # 1. Generate editable Action Plan (creates modular uv project under projects/)
        st = await planner.generate_action_plan(
            "demo-tool",
            "Build a modular CLI data validator",
            projects_dir=projects_root,
        )
        assert st.lifecycle == "awaiting_plan_approval"
        assert len(st.steps) == 3
        assert st.stop_after_phase == 1
        assert (projects_root / "demo-tool" / "pyproject.toml").is_file()
        assert (projects_root / "demo-tool" / "src" / "demo_tool" / "core.py").is_file()

        # Verify building upon an EXISTING project preserves custom code
        custom_file = projects_root / "demo-tool" / "src" / "demo_tool" / "custom.py"
        custom_file.write_text("VALUE = 42\n", encoding="utf-8")
        st2 = await planner.generate_action_plan(
            "demo-tool",
            "Extend CLI validator with JSON schema support",
            projects_dir=projects_root,
        )
        assert custom_file.read_text(encoding="utf-8") == "VALUE = 42\n"
        assert "JSON schema" in st2.goal

        # 2. User edits options on the Action Plan before approving
        st_mod = planner.modify_action_plan(
            "demo-tool",
            options={"execution_scope": "phase_1_checkpoint", "swarm_mode": "sequential"},
            steering_note="Keep dependencies minimal.",
            projects_dir=projects_root,
        )
        assert st_mod.stop_after_phase == 1
        assert len(st_mod.steering_notes) == 1

        # 3. Approve and run Phase 1 only -> pauses at checkpoint
        received_steering: dict[str, list[str]] = {}

        async def fake_executor(build_state, step, steering):
            received_steering[step.id] = list(steering)
            return StepOutcome(
                ok=True,
                summary=f"Built {step.id}",
                tests_passed=True,
                audited=(step.phase == 3),
                touched_files=list(step.files),
            )

        planner.approve_action_plan("demo-tool", stop_after_phase=1, projects_dir=projects_root)
        br = BuildRunner()
        st_cp = await br.execute_until_pause("demo-tool", executor=fake_executor, projects_dir=projects_root)
        assert st_cp.lifecycle == "checkpoint_paused"
        assert st_cp.steps[0].status == "completed"
        assert st_cp.steps[1].status == "pending"
        assert "Keep dependencies minimal." in received_steering["step_1_foundation"]

        # 4. User tests Part 1, injects a mid-run redirect, and resumes all remaining phases
        runner.redirect_build(
            "demo-tool",
            "Switch output format to YAML instead of JSON",
            projects_dir=projects_root,
        )
        st_done = await runner.resume_build(
            "demo-tool",
            executor=fake_executor,
            projects_dir=projects_root,
            clear_phase_limit=True,
        )
        assert st_done.lifecycle == "completed"
        assert all(s.status == "completed" for s in st_done.steps)
        assert "Switch output format to YAML instead of JSON" in received_steering["step_2_features"]
        assert st_done.components["tests/test_core.py"].status == "verified_audited"

        # 5. Promote out of isolation onto main PC
        promo = projects.promote_project(
            "demo-tool",
            export_root=export_root,
            projects_dir=projects_root,
        )
        assert promo["ok"] is True
        assert (Path(promo["exported_path"]) / "pyproject.toml").is_file()
        assert not (Path(promo["exported_path"]) / ".git").exists()

        persisted = load_project_state(projects_root / "demo-tool")
        assert persisted is not None and persisted.exported_path == promo["exported_path"]
        md = summarize_state_markdown(persisted)
        assert "demo-tool" in md and "verified_audited" in md
    print("test_plan_checkpoint_redirect_resume_and_promote passed!")


async def test_mid_run_pause_preserves_exact_state():
    with tempfile.TemporaryDirectory() as tmpdir:
        projects_root = Path(tmpdir) / "projects"
        await planner.generate_action_plan("pause-demo", "Multi-step API", projects_dir=projects_root)
        planner.approve_action_plan("pause-demo", run_all=True, projects_dir=projects_root)

        async def pausing_executor(build_state, step, steering):
            # Simulate user hitting !pause during step 1
            if step.phase == 1:
                runner.request_pause("pause-demo", projects_dir=projects_root)
            return StepOutcome(ok=True, summary="step 1 done", tests_passed=True, touched_files=step.files)

        br = BuildRunner()
        st = await br.execute_until_pause("pause-demo", executor=pausing_executor, projects_dir=projects_root)
        assert st.lifecycle == "paused"
        assert st.steps[0].status == "completed"
        assert st.steps[1].status == "pending"
    print("test_mid_run_pause_preserves_exact_state passed!")


async def test_swarm_runner_sequential_and_provider_aware_parallel():
    tasks = [
        SwarmTask(id="t1", role="Architect", prompt="Design", subsystem="builder_architect"),
        SwarmTask(id="t2", role="CoderA", prompt="Code A", subsystem="builder_coder"),
        SwarmTask(id="t3", role="CoderB", prompt="Code B", subsystem="builder_coder"),
    ]

    # 1. Sequential passes accumulated context forward
    seen_contexts: list[str] = []

    async def seq_worker(task: SwarmTask, decision: RouteDecision, ctx: str) -> str:
        seen_contexts.append(ctx)
        return f"out-{task.id}"

    swarm = SwarmRunner(local_concurrency=1, cloud_concurrency=4)
    seq_report = await swarm.run(tasks, seq_worker, mode="sequential", shared_context="init")
    assert seq_report.all_ok
    assert "out-t1" in seen_contexts[1]
    assert "out-t2" in seen_contexts[2]

    # 2. Parallel enforces local_concurrency=1 while allowing cloud tasks to overlap
    active_local = 0
    max_active_local = 0

    def fake_resolve(subsystem: str) -> RouteDecision:
        if subsystem == "builder_architect":
            return RouteDecision(subsystem=subsystem, target="paid", tier="paid_only", provider_name="openrouter", model="claude")
        return RouteDecision(subsystem=subsystem, target="local", tier="local_only")

    async def par_worker(task: SwarmTask, decision: RouteDecision, ctx: str) -> str:
        nonlocal active_local, max_active_local
        if decision.target == "local":
            active_local += 1
            max_active_local = max(max_active_local, active_local)
            await asyncio.sleep(0.03)
            active_local -= 1
        else:
            await asyncio.sleep(0.01)
        return f"done-{task.id}"

    with patch("cortex.cerebellum.swarm.resolve_route", side_effect=fake_resolve):
        par_report = await swarm.run(tasks, par_worker, mode="parallel")
    assert par_report.all_ok
    assert max_active_local == 1, f"Local GPU tasks overlapped ({max_active_local} > 1)!"
    print("test_swarm_runner_sequential_and_provider_aware_parallel passed!")


def test_phase3_routes_and_router_classification():
    for cmd in ("!projects", "!plan app goal", "!approve app", "!pause app", "!resume app", "!redirect app go", "!promote app", "!inspect app"):
        assert router._classify_request([{"role": "user", "content": cmd}]) == "desktop"

    paths = set(orchestrator.app.openapi()["paths"].keys())
    for expected in (
        "/api/v1/control/projects",
        "/api/v1/control/projects/{name}/state",
        "/api/v1/control/projects/{name}/plan",
        "/api/v1/control/projects/{name}/approve",
        "/api/v1/control/projects/{name}/pause",
        "/api/v1/control/projects/{name}/resume",
        "/api/v1/control/projects/{name}/redirect",
        "/api/v1/control/projects/{name}/promote",
        "/api/v1/control/projects/{name}/test",
        "/api/v1/control/swarm/activity",
        "/api/v1/control/swarm/events",
        "/api/v1/control/secrets/{env_name}",
    ):
        assert expected in paths, f"Missing Phase 3 route: {expected}"
    print("test_phase3_routes_and_router_classification passed!")


async def test_real_coding_step_executor_tools_security_and_kb():
    with tempfile.TemporaryDirectory() as tmpdir:
        projects_root = Path(tmpdir) / "projects"
        temp_kb = KBStore(kb_dir=Path(tmpdir) / "kb")

        st = await planner.generate_action_plan(
            "calc-app",
            "Build a tiny calculator module",
            projects_dir=projects_root,
        )
        step = st.steps[0]
        step.verification_cmd = "python3 -m unittest discover -s tests"

        # 1. Verify security guards reject traversal, secrets, .brain, and unsafe commands
        bad_cmd = await executor.run_safe_project_command(st.project_dir, "rm -rf /")
        assert bad_cmd["ok"] is False
        bad_pipe = await executor.run_safe_project_command(st.project_dir, "python3 --version | cat")
        assert bad_pipe["ok"] is False
        bad_git = await executor.run_safe_project_command(st.project_dir, "git push origin main")
        assert bad_git["ok"] is False

        # 2. Drive execute_coding_step with a mocked multi-turn tool-calling LLM
        turn = 0

        async def mock_llm(messages, tools, decision):
            nonlocal turn
            turn += 1
            if turn == 1:
                return {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "project_write_file",
                                        "arguments": '{"path": "src/calc_app/math_ops.py", "content": "def add(a: int, b: int) -> int:\\n    return a + b\\n"}',
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "project_write_file",
                                        "arguments": '{"path": "tests/test_math.py", "content": "import sys, unittest\\nsys.path.insert(0, \'src\')\\nfrom calc_app.math_ops import add\\nclass T(unittest.TestCase):\\n    def test_add(self):\\n        self.assertEqual(add(2, 3), 5)\\n"}',
                                    },
                                },
                                {
                                    "id": "call_3",
                                    "type": "function",
                                    "function": {
                                        "name": "kb_save",
                                        "arguments": '{"title": "Modular Python Math Skill", "content": "Keep pure math ops in src/<pkg>/math_ops.py", "kind": "skill", "namespace": "builder"}',
                                    },
                                },
                                {
                                    "id": "call_4",
                                    "type": "function",
                                    "function": {
                                        "name": "project_write_file",
                                        "arguments": '{"path": "../escaped.py", "content": "nope"}',
                                    },
                                },
                                {
                                    "id": "call_5",
                                    "type": "function",
                                    "function": {
                                        "name": "project_read_file",
                                        "arguments": '{"path": ".env"}',
                                    },
                                },
                            ],
                        }
                    }]
                }
            # Verify security rejections were returned to the model in tool outputs
            tool_msgs = [m["content"] for m in messages if m.get("role") == "tool"]
            assert any("escapes project workspace" in c for c in tool_msgs)
            assert any("secret file" in c for c in tool_msgs)
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "Implemented math_ops.add, added unittest, and saved reusable skill to KB.",
                    }
                }]
            }

        with patch.object(executor, "kb_store", temp_kb):
            res = await executor.execute_coding_step(
                st,
                step,
                ["Keep functions strictly typed"],
                llm_call=mock_llm,
            )

        assert res.ok is True, f"Expected coding step to pass, got error: {res.error}"
        assert res.tests_passed is True
        assert "src/calc_app/math_ops.py" in res.touched_files
        assert not (projects_root / "escaped.py").exists()
        kb_hits = temp_kb.search("Modular Python Math Skill")
        assert len(kb_hits) == 1

        # Verify live activity hub captured the agent card & tool_call events
        snap = activity_hub.snapshot(project_name="calc-app")
        assert any(a["step_id"] == step.id and a["status"] == "completed" for a in snap["agents"])
        assert any(e["kind"] == "tool_call" for e in snap["events"])
    print("test_real_coding_step_executor_tools_security_and_kb passed!")


async def test_build_runner_parallel_swarm_phase_batch():
    with tempfile.TemporaryDirectory() as tmpdir:
        projects_root = Path(tmpdir) / "projects"
        await planner.generate_action_plan("swarm-proj", "Parallel modules", projects_dir=projects_root)
        planner.modify_action_plan(
            "swarm-proj",
            steps=[
                PlanStep(id="p1_a", title="Module A", description="Build A", phase=1, files=["a.py"], worker_mode="parallel", checkpoint_after=True).model_dump(),
                PlanStep(id="p1_b", title="Module B", description="Build B", phase=1, files=["b.py"], worker_mode="parallel", checkpoint_after=True).model_dump(),
                PlanStep(id="p2_audit", title="Audit", description="Verify", phase=2, files=["tests/test_a.py"], worker_mode="sequential", subsystem="builder_safety").model_dump(),
            ],
            projects_dir=projects_root,
        )
        planner.approve_action_plan("swarm-proj", stop_after_phase=1, projects_dir=projects_root)

        executed: list[str] = []

        async def fast_step(build_state, step, steering):
            executed.append(step.id)
            return StepOutcome(ok=True, summary=f"done {step.id}", tests_passed=True, touched_files=step.files)

        br = BuildRunner()
        st_after = await br.execute_until_pause("swarm-proj", executor=fast_step, projects_dir=projects_root)
        assert st_after.lifecycle == "checkpoint_paused"
        assert set(executed) == {"p1_a", "p1_b"}
        assert any(ev.get("event") == "swarm_batch_completed" for ev in st_after.history)
        assert st_after.steps[2].status == "pending"
    print("test_build_runner_parallel_swarm_phase_batch passed!")


async def main():
    await test_plan_checkpoint_redirect_resume_and_promote()
    await test_mid_run_pause_preserves_exact_state()
    await test_swarm_runner_sequential_and_provider_aware_parallel()
    await test_real_coding_step_executor_tools_security_and_kb()
    await test_build_runner_parallel_swarm_phase_batch()
    test_phase3_routes_and_router_classification()


if __name__ == "__main__":
    asyncio.run(main())
