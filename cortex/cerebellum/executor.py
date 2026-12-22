"""Real LLM/tool-calling coding step executor for checkpointed `BuildRunner` steps.

Executes a `PlanStep` inside a confined `projects/<name>` workspace:
- Routes via `cortex.thalamus.policy.resolve_route(step.subsystem)` so each subsystem uses its
  configured local model (under `state.gpu_lock`) or paid cloud provider (bypassing `gpu_lock`).
- Provides confined project tools (`project_list_files`, `project_read_file`, `project_write_file`,
  `project_edit_file`, `project_run_command`) plus shared Knowledge Base tools (`kb_search`,
  `kb_save`) so agents reuse and author skills/tools/subagents in `kb/`.
- Runs verification commands out of isolation after edits and reports exact touched files and
  audit/test results back to `BuildRunner` (persisted in `.brain/state.json`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from cortex.brainstem import vram
from cortex.cerebellum.state import PlanStep, ProjectBuildState
from cortex.cerebellum.telemetry import activity_hub
from cortex.cerebellum.templates import run_out_of_isolation_tests
from cortex.cerebellum.tools_registry import ToolContext, build_tool_registry
from cortex.hippocampus.kb_ingest import assert_safe_ingest_path
from cortex.hippocampus.kb_store import VALID_KB_KINDS, kb_store
from cortex.hippocampus.workspace import get_project_tree, resolve_confined_path
from cortex.prefrontal.secrets import assert_no_inline_secrets
from cortex.prefrontal.state import state
from cortex.synapses.llamacpp import provider_load
from cortex.synapses.paid import PaidProviderError, call_paid_chat
from cortex.synapses.registry import (
    adapt_body,
    get_base_url,
    get_default_expert_config,
    is_ollama_provider,
    resolve_dropdown_model,
)
from cortex.thalamus.policy import RouteDecision, resolve_route

logger = logging.getLogger("Bob-Cerebellum-Executor")

# Strict executable allowlist for non-shell project_run_command / verification commands.
ALLOWED_EXECUTABLES = frozenset({
    "uv",
    "pytest",
    "python",
    "python3",
    "ruff",
    "mypy",
    "npm",
    "npx",
    "node",
    "tsc",
    "cargo",
    "go",
    "git",
    "ls",
    "rg",
    "fd",
    "make",
})

# Disallowed destructive git/system subcommands or flags
BLOCKED_SUBCOMMANDS = {
    "git": frozenset({"push", "remote", "config", "credential", "clean", "reset"}),
}
_BLOCKED_GIT_FLAGS = frozenset({"-c", "--config", "--exec-path", "--upload-pack", "--git-dir", "--work-tree"})
_DANGEROUS_INLINE_CODE_RE = re.compile(
    r"(?:shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|\.unlink\s*\(|fs\.rmSync|fs\.unlinkSync|fs\.rmdirSync|"
    r"subprocess\.(?:run|Popen|call)|os\.system|/etc/|/boot/|/usr/|~|\.\./)",
    re.IGNORECASE,
)
_SENSITIVE_SUBPROCESS_ENV_RE = re.compile(
    r"(API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|^AWS_|^TELEGRAM_|^WAKER_|^HUMAN_BUS_|^OPENWEBUI_API)",
    re.IGNORECASE,
)


def _sanitized_build_env(project_dir: Path) -> dict[str, str]:
    """Build a subprocess environment stripped of Desktop `.env` secrets & API tokens."""
    cmd_env = {k: v for k, v in os.environ.items() if not _SENSITIVE_SUBPROCESS_ENV_RE.search(k)}
    src_dir = project_dir / "src"
    if src_dir.is_dir():
        existing_pp = cmd_env.get("PYTHONPATH", "")
        cmd_env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else str(src_dir)
    return cmd_env

# Pluggable LLM callback signature for dependency injection in tests:
# async def llm_fn(messages, tools, decision) -> OpenAI chat.completion dict
StepLLMCallable = Callable[
    [list[dict[str, Any]], list[dict[str, Any]], RouteDecision],
    Awaitable[dict[str, Any]],
]


@dataclass
class CodingStepResult:
    """Detailed execution result returned by `execute_coding_step`."""

    ok: bool
    summary: str = ""
    error: str = ""
    audited: bool = False
    tests_passed: bool = False
    touched_files: list[str] = field(default_factory=list)
    tool_calls_count: int = 0
    model_used: str = ""


def _safe_project_path(project_dir: str, rel_path: str) -> Path:
    """Resolve `rel_path` strictly inside `project_dir` and reject `.env`/secret files."""
    if not rel_path or not isinstance(rel_path, str):
        raise ValueError("Path must be a non-empty relative string.")
    resolved = resolve_confined_path(project_dir, rel_path)
    if resolved is None:
        raise PermissionError(f"Path '{rel_path}' escapes project workspace confinement.")
    p = Path(resolved)
    # Never let build agents read or overwrite .env / secret material, .git, or internal .brain state
    parts_lower = {part.lower() for part in p.parts}
    if ".git" in parts_lower or ".brain" in parts_lower:
        raise PermissionError(f"Direct access to protected directory in '{rel_path}' is blocked.")
    if p.name == ".env" or p.name.startswith(".env.") or p.suffix.lower() in {".pem", ".key", ".p12"}:
        raise PermissionError(f"Access to secret file '{rel_path}' is blocked.")
    if p.exists():
        assert_safe_ingest_path(p)
    return p


async def run_safe_project_command(
    project_dir: str | Path,
    command: str,
    *,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Execute one or more `&&`-chained allowlisted commands inside `project_dir` without a shell."""
    pdir = Path(project_dir).resolve()
    segments = [seg.strip() for seg in command.split("&&") if seg.strip()]
    if not segments:
        return {"ok": False, "returncode": 1, "output": "Empty command."}

    combined_output: list[str] = []
    for seg in segments:
        # Reject shell metacharacters that require sh interpretation
        for bad in (";", "|", "`", "$(", ">", "<", "\n", "\r"):
            if bad in seg:
                return {
                    "ok": False,
                    "returncode": 1,
                    "output": f"Blocked shell operator '{bad}' in command: {seg}",
                }
        try:
            argv = shlex.split(seg)
        except ValueError as e:
            return {"ok": False, "returncode": 1, "output": f"Invalid command syntax: {e}"}
        if not argv:
            continue

        exe = Path(argv[0]).name
        if exe not in ALLOWED_EXECUTABLES:
            return {
                "ok": False,
                "returncode": 1,
                "output": f"Executable '{exe}' is not in the build command allowlist ({', '.join(sorted(ALLOWED_EXECUTABLES))}).",
            }
        # Block destructive inline eval scripts (e.g. `python3 -c "shutil.rmtree('/home/...')"`, `node -e "fs.rmSync('/')"`)
        if exe in ("python", "python3", "node", "uv", "npx"):
            for idx, arg in enumerate(argv[1:], start=1):
                if arg in ("-c", "-e", "--eval") and idx + 1 < len(argv):
                    inline_src = argv[idx + 1]
                    if _DANGEROUS_INLINE_CODE_RE.search(inline_src):
                        return {
                            "ok": False,
                            "returncode": 1,
                            "output": f"Blocked destructive/escaping inline code in '{exe} {arg}' during automated build.",
                        }
        blocked_subs = BLOCKED_SUBCOMMANDS.get(exe)
        if exe == "git":
            for arg in argv[1:]:
                if arg in _BLOCKED_GIT_FLAGS or arg.startswith(("--config=", "--exec-path=", "--upload-pack=", "--git-dir=", "--work-tree=")):
                    return {
                        "ok": False,
                        "returncode": 1,
                        "output": f"Flag '{arg}' is not permitted for git during automated builds.",
                    }
            # Find first non-option git subcommand
            git_sub = next((a for a in argv[1:] if not a.startswith("-")), "")
            if blocked_subs and git_sub in blocked_subs:
                return {
                    "ok": False,
                    "returncode": 1,
                    "output": f"Subcommand 'git {git_sub}' is not permitted during automated builds.",
                }
            if git_sub == "reset" and any(a in ("--hard", "--merge") for a in argv[1:]):
                return {
                    "ok": False,
                    "returncode": 1,
                    "output": "Subcommand 'git reset --hard/--merge' is not permitted during automated builds.",
                }
        elif blocked_subs and len(argv) > 1 and argv[1] in blocked_subs:
            return {
                "ok": False,
                "returncode": 1,
                "output": f"Subcommand '{exe} {argv[1]}' is not permitted during automated builds.",
            }

        proc = None
        try:
            cmd_env = _sanitized_build_env(pdir)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(pdir),
                env=cmd_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            out = (stdout.decode("utf-8", errors="replace") + "\n" + stderr.decode("utf-8", errors="replace")).strip()
            if out:
                combined_output.append(f"$ {seg}\n{out}")
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "returncode": proc.returncode,
                    "output": "\n\n".join(combined_output)[-4000:] or f"Command failed (exit {proc.returncode}): {seg}",
                }
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            return {"ok": False, "returncode": 124, "output": f"Command timed out after {timeout}s: {seg}"}
        except OSError as e:
            return {"ok": False, "returncode": 1, "output": f"Failed to execute '{seg}': {e}"}

    return {
        "ok": True,
        "returncode": 0,
        "output": ("\n\n".join(combined_output)[-4000:]) or "Command succeeded (no output).",
    }


@build_tool_registry.register(
    "project_list_files",
    description="List files inside the project workspace (or a relative subdirectory).",
    parameters={
        "type": "object",
        "properties": {
            "subdir": {"type": "string", "description": "Optional relative subdirectory (default: root)"},
        },
    },
)
async def _tool_list_files(args: dict[str, Any], ctx: ToolContext) -> str:
    subdir = str(args.get("subdir") or "").strip()
    target = _safe_project_path(ctx.project_dir, subdir) if subdir else Path(ctx.project_dir).resolve()
    if not target.is_dir():
        return f"Error: Directory not found: {subdir or '.'}"
    return get_project_tree(str(target)) or "(empty directory)"


@build_tool_registry.register(
    "project_read_file",
    description="Read a file inside the project workspace.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative file path inside the project"},
        },
        "required": ["path"],
    },
)
async def _tool_read_file(args: dict[str, Any], ctx: ToolContext) -> str:
    rel = str(args.get("path") or "").strip()
    p = _safe_project_path(ctx.project_dir, rel)
    if not p.is_file():
        return f"Error: File not found: {rel}"
    text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) > 12000:
        text = text[:12000] + "\n... [truncated]"
    return text


@build_tool_registry.register(
    "project_write_file",
    description="Create or overwrite a file inside the project workspace.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative file path inside the project"},
            "content": {"type": "string", "description": "Full file contents to write"},
        },
        "required": ["path", "content"],
    },
)
async def _tool_write_file(args: dict[str, Any], ctx: ToolContext) -> str:
    rel = str(args.get("path") or "").strip()
    content = str(args.get("content") or "")
    p = _safe_project_path(ctx.project_dir, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    rel_norm = str(p.relative_to(Path(ctx.project_dir).resolve()))
    ctx.touched_files.add(rel_norm)
    return f"Wrote {len(content)} chars to {rel_norm}."


@build_tool_registry.register(
    "project_edit_file",
    description="Replace an exact target snippet inside an existing project file.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative file path inside the project"},
            "target": {"type": "string", "description": "Exact existing text to replace"},
            "replacement": {"type": "string", "description": "Replacement text"},
        },
        "required": ["path", "target", "replacement"],
    },
)
async def _tool_edit_file(args: dict[str, Any], ctx: ToolContext) -> str:
    rel = str(args.get("path") or "").strip()
    target_text = str(args.get("target") or "")
    replacement = str(args.get("replacement") or "")
    p = _safe_project_path(ctx.project_dir, rel)
    if not p.is_file():
        return f"Error: File not found: {rel}"
    current = p.read_text(encoding="utf-8")
    if not target_text or target_text not in current:
        return f"Error: Target text not found in {rel}."
    updated = current.replace(target_text, replacement, 1)
    p.write_text(updated, encoding="utf-8")
    rel_norm = str(p.relative_to(Path(ctx.project_dir).resolve()))
    ctx.touched_files.add(rel_norm)
    return f"Updated {rel_norm}."


@build_tool_registry.register(
    "project_run_command",
    description="Run an allowlisted dev/test command (e.g. 'uv run pytest -q', 'uv run ruff check .') inside the project directory.",
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Command string (no shell pipes/redirects)"},
        },
        "required": ["command"],
    },
)
async def _tool_run_command(args: dict[str, Any], ctx: ToolContext) -> str:
    cmd = str(args.get("command") or "").strip()
    res = await run_safe_project_command(ctx.project_dir, cmd)
    prefix = "OK" if res["ok"] else f"FAILED (exit {res['returncode']})"
    return f"[{prefix}]\n{res['output']}"


@build_tool_registry.register(
    "kb_search",
    description="Search the shared br.ai.n Knowledge Base (kb/) for reusable skills, tools, subagents, prompts, or docs.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search keywords"},
            "kind": {"type": "string", "description": "Optional: skill, tool, subagent, prompt, doc"},
            "namespace": {"type": "string", "description": "Optional namespace filter"},
        },
        "required": ["query"],
    },
)
async def _tool_kb_search(args: dict[str, Any], _ctx: ToolContext) -> str:
    query = str(args.get("query") or "").strip()
    kind = str(args.get("kind") or "").strip() or None
    namespace = str(args.get("namespace") or "").strip() or None
    hits = kb_store.search(query, namespace=namespace, kind=kind, limit=6)
    if not hits:
        return f"No KB entries found for '{query}'."
    return "\n\n".join(f"### {h.namespace}/{h.kind}/{h.id} - {h.title}\n{h.content[:1200]}" for h in hits)


@build_tool_registry.register(
    "kb_save",
    description="Save a reusable skill, tool, subagent definition, prompt, or doc into the shared br.ai.n Knowledge Base (kb/).",
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Concise title"},
            "content": {"type": "string", "description": "Markdown/code content"},
            "kind": {"type": "string", "description": "One of: skill, tool, subagent, prompt, doc"},
            "namespace": {"type": "string", "description": "Namespace (default: builder)"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional tags"},
        },
        "required": ["title", "content"],
    },
)
async def _tool_kb_save(args: dict[str, Any], _ctx: ToolContext) -> str:
    title = str(args.get("title") or "").strip()
    content = str(args.get("content") or "")
    kind = str(args.get("kind") or "skill").strip().lower()
    if kind not in VALID_KB_KINDS:
        kind = "skill"
    namespace = str(args.get("namespace") or "builder").strip() or "builder"
    raw_tags = args.get("tags")
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else ["builder"]
    assert_no_inline_secrets({"title": title, "content": content})
    entry = kb_store.put(
        title=title,
        content=content,
        kind=kind,  # type: ignore[arg-type]
        namespace=namespace,
        tags=tags,
        source="build-runner",
    )
    return f"Saved KB entry: {entry.namespace}/{entry.kind}/{entry.id}"


CODING_TOOLS: list[dict[str, Any]] = build_tool_registry.openai_schemas()


async def _dispatch_tool(
    tool_name: str,
    args: dict[str, Any],
    project_dir: str,
    touched_files: set[str],
) -> str:
    """Dispatch a tool call through the extensible `build_tool_registry`."""
    return await build_tool_registry.dispatch(tool_name, args, ToolContext(project_dir=project_dir, touched_files=touched_files))


async def _default_llm_call(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    decision: RouteDecision,
) -> dict[str, Any]:
    """Send one tool-enabled chat completion request via paid provider or local GPU backend."""
    # Paid cloud path: never acquire state.gpu_lock!
    if decision.target == "paid" and decision.provider_name:
        return await call_paid_chat(
            decision.provider_name,
            messages,
            model=decision.model,
            tools=tools,
            temperature=0.2,
            max_tokens=4096,
        )

    # Local GPU path: serialize under state.gpu_lock
    if decision.model:
        target_cfg = await resolve_dropdown_model(decision.model)
        if target_cfg.get("provider") == "paid":
            return await call_paid_chat(
                str(target_cfg.get("paid_provider") or ""),
                messages,
                model=str(target_cfg.get("model") or ""),
                tools=tools,
                temperature=0.2,
                max_tokens=4096,
            )
    else:
        target_cfg = get_default_expert_config()

    target_is_ollama = is_ollama_provider(target_cfg)
    target_url = f"{get_base_url(target_cfg)}/v1/chat/completions"

    body: dict[str, Any] = {
        "model": target_cfg["model"],
        "messages": messages,
        "tools": tools,
        "stream": False,
        "temperature": 0.2,
        "options": {"num_ctx": int(target_cfg.get("ctx_size", 65536))},
    }

    async with state.gpu_lock:
        await vram.sweep_vram_for_target(target_cfg)
        if not target_is_ollama:
            await provider_load(target_cfg)

        dispatch_body = adapt_body(body, target_cfg)
        client = state.http_client
        owns_client = False
        if client is None:
            client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
            owns_client = True

        try:
            state.active_activity = "building"
            state.active_model = target_cfg["model"]
            resp = await client.post(target_url, json=dispatch_body, timeout=300.0)
            if resp.status_code != 200:
                raise RuntimeError(f"Local LLM HTTP {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        finally:
            state.active_activity = "idle"
            if owns_client:
                await client.aclose()


def _build_step_messages(
    build_state: ProjectBuildState,
    step: PlanStep,
    steering: list[str],
) -> list[dict[str, Any]]:
    """Construct the initial system + user prompt for a single checkpointed build step."""
    options_summary = "\n".join(
        f"- {o.label} (`{o.id}`): **{o.selected}**" for o in build_state.options
    ) or "- (default options)"
    tree = get_project_tree(build_state.project_dir) or "(empty project)"

    steering_block = ""
    if steering:
        notes = "\n".join(f"- {note}" for note in steering)
        steering_block = f"\n\n## Steering & Escalation Instructions (HIGH PRIORITY)\n{notes}"

    system_prompt = (
        "You are an autonomous software engineering agent executing one step of a checkpointed `br.ai.n` Action Plan.\n"
        "Follow these rules strictly:\n"
        "1. Keep modules clean, modular, and testable outside Docker (prefer `uv` workflows for Python).\n"
        "2. Before writing reusable helpers/patterns, call `kb_search` to check the shared `kb/` for existing skills, tools, or subagents.\n"
        "3. Use `project_read_file`, `project_write_file`, and `project_edit_file` to implement this step cleanly.\n"
        "4. Run tests/checks via `project_run_command` to verify your work before finishing.\n"
        "5. If you create a genuinely reusable skill, utility tool, or subagent prompt, save it with `kb_save`.\n"
        "6. Never read or write `.env` or embed any secrets/API keys.\n"
        "7. When all edits and checks for this step pass, reply with a concise summary of what changed."
    )

    user_prompt = (
        f"# Project: `{build_state.project_name}`\n"
        f"**Goal:** {build_state.goal}\n\n"
        f"## Selected Action Plan Options\n{options_summary}\n\n"
        f"## Current Step (`{step.id}`, Phase {step.phase}, Subsystem: `{step.subsystem}`)\n"
        f"**Title:** {step.title}\n"
        f"**Description:** {step.description}\n"
        f"**Target Files:** {', '.join(step.files) if step.files else '(choose appropriate modular files)'}\n"
        f"**Verification Command:** `{step.verification_cmd or 'uv run pytest -q'}`\n"
        f"{steering_block}\n\n"
        f"## Current Project File Tree\n```text\n{tree[:3000]}\n```\n\n"
        "Execute this step now using the provided tools."
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


async def execute_coding_step(
    build_state: ProjectBuildState,
    step: PlanStep,
    steering: list[str],
    *,
    llm_call: StepLLMCallable | None = None,
    max_tool_turns: int = 12,
    run_verification: bool = True,
) -> CodingStepResult:
    """Run an agentic tool-calling coding loop for `step`, then verify out-of-isolation."""
    decision = resolve_route(step.subsystem)
    model_label = (
        f"{decision.provider_name}/{decision.model}"
        if decision.target == "paid"
        else (decision.model or "local-expert")
    )
    agent_id = f"{build_state.project_name}:{step.id}"
    call_fn = llm_call or _default_llm_call
    messages = _build_step_messages(build_state, step, steering)
    touched_files: set[str] = set()
    tool_calls_count = 0
    final_summary = ""

    activity_hub.upsert_agent(
        agent_id=agent_id,
        project_name=build_state.project_name,
        step_id=step.id,
        role=step.subsystem,
        model=model_label,
        target=decision.target,
        status="thinking",
        current_action=f"Starting {step.title}",
        current_file=step.files[0] if step.files else "",
        tool_calls_count=0,
    )
    activity_hub.emit(
        project_name=build_state.project_name,
        agent_id=agent_id,
        role=step.subsystem,
        kind="agent_started",
        message=f"Started {step.title} on {model_label} ({decision.target})",
    )

    for turn_idx in range(max_tool_turns):
        activity_hub.upsert_agent(
            agent_id=agent_id,
            project_name=build_state.project_name,
            step_id=step.id,
            role=step.subsystem,
            model=model_label,
            target=decision.target,
            status="thinking",
            current_action=f"Reasoning (turn {turn_idx + 1}/{max_tool_turns})",
            tool_calls_count=tool_calls_count,
        )
        try:
            resp = await call_fn(messages, build_tool_registry.openai_schemas(), decision)
        except (PaidProviderError, httpx.HTTPError, RuntimeError, OSError) as e:
            err_msg = f"LLM execution failed ({model_label}): {e}"
            activity_hub.upsert_agent(
                agent_id=agent_id,
                project_name=build_state.project_name,
                step_id=step.id,
                role=step.subsystem,
                model=model_label,
                target=decision.target,
                status="failed",
                current_action=err_msg[:200],
                tool_calls_count=tool_calls_count,
            )
            activity_hub.emit(
                project_name=build_state.project_name,
                agent_id=agent_id,
                role=step.subsystem,
                kind="failed",
                message=err_msg,
            )
            return CodingStepResult(
                ok=False,
                error=err_msg,
                touched_files=sorted(touched_files | set(step.files)),
                tool_calls_count=tool_calls_count,
                model_used=model_label,
            )

        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = str(msg.get("content") or "").strip()
        tool_calls = msg.get("tool_calls") or []

        if not tool_calls:
            final_summary = content or f"Completed {step.id} using {model_label}."
            break

        messages.append({
            "role": "assistant",
            "content": msg.get("content") or "",
            "tool_calls": tool_calls,
        })

        for tc in tool_calls:
            tool_calls_count += 1
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "")
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str):
                try:
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    parsed_args = {}
            elif isinstance(raw_args, dict):
                parsed_args = raw_args
            else:
                parsed_args = {}

            target_hint = str(
                parsed_args.get("path")
                or parsed_args.get("command")
                or parsed_args.get("query")
                or parsed_args.get("title")
                or parsed_args.get("subdir")
                or ""
            )
            activity_hub.upsert_agent(
                agent_id=agent_id,
                project_name=build_state.project_name,
                step_id=step.id,
                role=step.subsystem,
                model=model_label,
                target=decision.target,
                status="tool_call",
                current_action=f"{fn_name}({target_hint[:80]})",
                current_file=str(parsed_args.get("path") or ""),
                tool_calls_count=tool_calls_count,
            )
            activity_hub.emit(
                project_name=build_state.project_name,
                agent_id=agent_id,
                role=step.subsystem,
                kind="tool_call",
                message=f"{fn_name}: {target_hint[:120]}" if target_hint else fn_name,
            )

            tool_out = await _dispatch_tool(fn_name, parsed_args, build_state.project_dir, touched_files)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id") or f"call_{tool_calls_count}",
                "name": fn_name,
                "content": tool_out,
            })
    else:
        final_summary = f"Reached max tool turns ({max_tool_turns}) for {step.id}."

    # Post-step out-of-isolation verification gate
    tests_passed = True
    verify_error = ""
    if run_verification:
        verify_label = step.verification_cmd.strip() if step.verification_cmd else "out-of-isolation tests"
        activity_hub.upsert_agent(
            agent_id=agent_id,
            project_name=build_state.project_name,
            step_id=step.id,
            role=step.subsystem,
            model=model_label,
            target=decision.target,
            status="verifying",
            current_action=f"Running {verify_label[:80]}",
            tool_calls_count=tool_calls_count,
        )
        activity_hub.emit(
            project_name=build_state.project_name,
            agent_id=agent_id,
            role=step.subsystem,
            kind="verifying",
            message=f"Verifying step with `{verify_label}`",
        )
        if step.verification_cmd and step.verification_cmd.strip():
            v_res = await run_safe_project_command(build_state.project_dir, step.verification_cmd)
            tests_passed = bool(v_res.get("ok"))
            if not tests_passed:
                verify_error = str(v_res.get("output") or "Verification command failed.")[-1500:]
        else:
            t_res = await run_out_of_isolation_tests(build_state.project_dir)
            tests_passed = bool(t_res.get("passed"))
            if not tests_passed:
                verify_error = str(t_res.get("output") or "Out-of-isolation tests failed.")[-1500:]

    all_touched = sorted(touched_files | set(step.files))
    activity_hub.upsert_agent(
        agent_id=agent_id,
        project_name=build_state.project_name,
        step_id=step.id,
        role=step.subsystem,
        model=model_label,
        target=decision.target,
        status="completed" if tests_passed else "failed",
        current_action=final_summary[:180] if tests_passed else verify_error[:180],
        tool_calls_count=tool_calls_count,
    )
    activity_hub.emit(
        project_name=build_state.project_name,
        agent_id=agent_id,
        role=step.subsystem,
        kind="completed" if tests_passed else "failed",
        message=f"Completed {step.id}" if tests_passed else f"Verification failed for {step.id}",
        detail=final_summary[:400] if tests_passed else verify_error[:400],
    )
    return CodingStepResult(
        ok=tests_passed,
        summary=f"[{model_label}] {final_summary}"[:600],
        error=verify_error,
        audited=(tests_passed and step.subsystem == "builder_safety"),
        tests_passed=tests_passed,
        touched_files=all_touched,
        tool_calls_count=tool_calls_count,
        model_used=model_label,
    )
