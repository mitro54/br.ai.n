"""Early `!` chat shortcut ("bang command") dispatcher for Open WebUI and Telegram."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import mover
from cortex.brainstem import host, vram
from cortex.brainstem.scanner import format_scan_markdown, scan_hardware_and_models
from cortex.cerebellum import pipeline, planner, projects, runner
from cortex.cerebellum.state import load_project_state, summarize_state_markdown
from cortex.hippocampus import kb_ingest, kb_merge
from cortex.hippocampus.kb_store import VALID_KB_KINDS, kb_store
from cortex.hippocampus.workspace import extract_message_text, handle_clone_command
from cortex.nerves.doctor import handle_doctor_command
from cortex.prefrontal.state import state
from cortex.synapses.llamacpp import stop_llamacpp_server
from cortex.synapses.registry import ROUTER_MODEL
from cortex.thalamus.policy import format_routing_markdown

logger = logging.getLogger("Bob-Orchestrator")

MAINTENANCE_COMMANDS: tuple[str, ...] = (
    "!status",
    "!stop",
    "!move",
    "!build",
    "!lock",
    "!unlock",
    "!doctor",
    "!screen",
    "!gui",
    "!shutdown",
    "!scan",
    "!routing",
    "!kb",
    "!projects",
    "!plan",
    "!approve",
    "!pause",
    "!resume",
    "!redirect",
    "!promote",
    "!inspect",
)


async def handle_bang_command(messages: list[dict[str, Any]], prompt_lower: str) -> str | None:
    """Execute an early `!` chat control command and return its markdown reply, or None to continue chat."""
    if "!lock" in prompt_lower:
        state.vram_locked = True
        return "🔒 **VRAM Locked.** Expert model is persistent."
    if "!unlock" in prompt_lower:
        state.vram_locked = False
        state.expert_warm_until = 0.0
        for m_name in list(state.managed_processes.keys()):
            await stop_llamacpp_server({"model": m_name})
        for loaded_name in await vram.get_loaded_models():
            await vram.verified_unload(loaded_name)
        await vram.verified_unload(ROUTER_MODEL)
        await vram.free_comfyui()
        return "🔓 **VRAM Unlocked.** Memory cleared (Expert, Router, & ComfyUI)."
    if "!code" in prompt_lower:
        state.expert_mode = "coding"
        logger.info("Command: Switched to Coding Mode.")
        return None
    if "!general" in prompt_lower:
        state.expert_mode = "general"
        logger.info("Command: Switched to General Mode.")
        return None
    if "!move" in prompt_lower:
        logger.info("Command: Move initiated.")
        success = await asyncio.to_thread(mover.handle_move, messages)
        return "Files moved!" if "Moved" in success else "Files failed to move!"
    if "!build" in prompt_lower:
        logger.info("Command: Build pipeline triggered.")
        return await pipeline.trigger_build_pipeline_safe(messages)
    if prompt_lower.startswith("!clone"):
        logger.info("Command: Clone triggered.")
        return await asyncio.to_thread(handle_clone_command, messages)
    if "!stop" in prompt_lower:
        logger.info("Command: Stop pipeline triggered.")
        return await asyncio.to_thread(pipeline.stop_build_pipeline)
    if "!status" in prompt_lower:
        logger.info("Command: Status check triggered.")
        return await asyncio.to_thread(pipeline.check_build_status)
    if "!logs" in prompt_lower:
        logger.info("Command: Logs check triggered.")
        return await asyncio.to_thread(pipeline.check_build_logs)
    if "!doctor" in prompt_lower:
        logger.info("Command: Doctor diagnostic check triggered.")
        return await handle_doctor_command()
    if "!scan" in prompt_lower:
        logger.info("Command: Hardware & VRAM auto-scan triggered.")
        report = await scan_hardware_and_models()
        return format_scan_markdown(report)
    if any(cmd in prompt_lower for cmd in ("!screen on", "!gui on")):
        logger.info("Command: Screen/GUI start triggered.")
        res = await host.start_gui()
        prefix = "🖥️ " if res.get("ok") else "⚠️ "
        return f"{prefix}{res.get('message', '')}"
    if any(cmd in prompt_lower for cmd in ("!screen off", "!gui off")):
        logger.info("Command: Screen/GUI stop triggered.")
        res = await host.stop_gui(force="--force" in prompt_lower)
        prefix = "🌑 " if res.get("ok") else "⚠️ "
        return f"{prefix}{res.get('message', '')}"
    if "!shutdown" in prompt_lower:
        logger.info("Command: Host shutdown triggered.")
        pipeline_running = await pipeline.is_pipeline_active()
        res = await host.shutdown_host(force="--force" in prompt_lower, pipeline_active=pipeline_running)
        prefix = "⏻ " if res.get("ok") else "⚠️ "
        return f"{prefix}{res.get('message', '')}"
    if "!routing" in prompt_lower:
        logger.info("Command: Routing policy matrix requested.")
        return format_routing_markdown()
    if prompt_lower.startswith("!projects"):
        plist = projects.list_projects()
        if not plist:
            return "📁 No managed projects yet. Start one with `!plan <project-name> <goal>`."
        lines = ["📁 **Managed Projects (`projects/`):**\n"]
        for p in plist:
            lines.append(f"- `{p['name']}` - `{p['lifecycle']}` ({p.get('steps_completed', 0)}/{p.get('steps_total', 0)} steps)")
        return "\n".join(lines)
    if prompt_lower.startswith("!plan"):
        raw = extract_message_text(messages[-1].get("content")).strip()
        parts = raw.split(None, 2)
        if len(parts) < 3:
            return "Usage: `!plan <project-name> <goal description>`"
        try:
            st = await planner.generate_action_plan(parts[1], parts[2])
            return (
                summarize_state_markdown(st)
                + f"\n\nNext: `!approve {st.project_name}` (runs Phase 1 checkpoint) or `!approve {st.project_name} --all`"
            )
        except ValueError as e:
            return f"⚠️ **Plan failed:** {e}"
    if prompt_lower.startswith("!approve"):
        raw = extract_message_text(messages[-1].get("content")).strip()
        parts = raw.split()
        if len(parts) < 2:
            return "Usage: `!approve <project-name> [--all]`"
        try:
            planner.approve_action_plan(parts[1], run_all=("--all" in parts))
            st = await runner.build_runner.execute_until_pause(parts[1])
            return summarize_state_markdown(st)
        except (FileNotFoundError, ValueError) as e:
            return f"⚠️ **Approve failed:** {e}"
    if prompt_lower.startswith("!pause"):
        parts = extract_message_text(messages[-1].get("content")).strip().split()
        if len(parts) < 2:
            return "Usage: `!pause <project-name>`"
        try:
            return "⏸️ " + summarize_state_markdown(runner.request_pause(parts[1]))
        except FileNotFoundError as e:
            return f"⚠️ {e}"
    if prompt_lower.startswith("!resume"):
        parts = extract_message_text(messages[-1].get("content")).strip().split()
        if len(parts) < 2:
            return "Usage: `!resume <project-name> [--all]`"
        try:
            st = await runner.resume_build(parts[1], clear_phase_limit=("--all" in parts))
            return summarize_state_markdown(st)
        except FileNotFoundError as e:
            return f"⚠️ {e}"
    if prompt_lower.startswith("!redirect"):
        parts = extract_message_text(messages[-1].get("content")).strip().split(None, 2)
        if len(parts) < 3:
            return "Usage: `!redirect <project-name> <new steering instruction>`"
        try:
            st = runner.redirect_build(parts[1], parts[2])
            return "🧭 **Redirect recorded.**\n\n" + summarize_state_markdown(st)
        except (FileNotFoundError, ValueError) as e:
            return f"⚠️ {e}"
    if prompt_lower.startswith("!promote"):
        parts = extract_message_text(messages[-1].get("content")).strip().split()
        if len(parts) < 2:
            return "Usage: `!promote <project-name>`"
        try:
            res = projects.promote_project(parts[1])
            return (
                f"🚀 **Promoted `{res['project_name']}` to main PC:** `{res['exported_path']}`\n"
                f"Test directly: `{res['run_tests_cmd']}`"
            )
        except (FileNotFoundError, FileExistsError, ValueError) as e:
            return f"⚠️ **Promote failed:** {e}"
    if prompt_lower.startswith("!inspect"):
        parts = extract_message_text(messages[-1].get("content")).strip().split()
        if len(parts) < 2:
            return "Usage: `!inspect <project-name>`"
        try:
            proj_dir = projects.resolve_project_dir(parts[1])
            st = load_project_state(proj_dir)
            if st is None:
                return f"⚠️ No state found for `{parts[1]}`."
            return summarize_state_markdown(st)
        except ValueError as e:
            return f"⚠️ {e}"
    if prompt_lower.startswith("!kb"):
        return await _handle_kb_command(messages)
    return None


async def _handle_kb_command(messages: list[dict[str, Any]]) -> str:
    raw = extract_message_text(messages[-1].get("content")).strip()
    tokens = raw.split(None, 2)
    sub = tokens[1].lower() if len(tokens) > 1 else "list"
    rest = tokens[2].strip() if len(tokens) > 2 else ""

    if sub == "list":
        ns = rest or None
        entries = kb_store.list_entries(namespace=ns)
        namespaces = kb_store.list_namespaces()
        if not entries:
            return (
                f"📚 **Knowledge Base is empty** (namespaces: `{namespaces or ['none']}`).\n"
                "Try `!kb save skill MySkill :: instructions...` or `!kb ingest https://...`."
            )
        lines = [f"📚 **Knowledge Base (`{len(entries)}` entries, namespaces: {', '.join(namespaces)}):**\n"]
        for e in entries[:25]:
            lines.append(f"- `{e.namespace}/{e.kind}/{e.id}` - **{e.title}**")
        return "\n".join(lines)

    if sub == "search" and rest:
        hits = kb_store.search(rest, limit=10)
        if not hits:
            return f"🔎 No KB matches for `{rest}`."
        lines = [f"🔎 **KB Search (`{rest}`):**\n"]
        for e in hits:
            lines.append(f"- `{e.namespace}/{e.kind}/{e.id}` - **{e.title}**: {e.summary[:120]}")
        return "\n".join(lines)

    if sub == "save" and "::" in rest:
        head, body_txt = rest.split("::", 1)
        head_parts = head.strip().split(None, 1)
        if len(head_parts) < 2 or head_parts[0].lower() not in VALID_KB_KINDS:
            return f"Usage: `!kb save <{'|'.join(sorted(VALID_KB_KINDS))}> <title> :: <content>`"
        saved = kb_store.put(
            title=head_parts[1].strip(),
            content=body_txt.strip(),
            kind=head_parts[0].lower(),  # type: ignore[arg-type]
            source="chat",
        )
        return f"✅ Saved to KB: `{saved.namespace}/{saved.kind}/{saved.id}` (**{saved.title}**)."

    if sub == "ingest" and rest.startswith(("http://", "https://")):
        try:
            entry = await kb_ingest.ingest_web_url(rest.split()[0])
            return f"🌐 Ingested into KB: `{entry.namespace}/{entry.kind}/{entry.id}` (**{entry.title}**)."
        except (ValueError, RuntimeError) as e:
            return f"⚠️ **KB Ingest failed:** {e}"

    if sub == "merge":
        m_parts = rest.split()
        if len(m_parts) < 2:
            return "Usage: `!kb merge <source_ns> <target_ns> [--apply]`"
        dry_run = "--apply" not in m_parts
        try:
            m_res = kb_merge.merge_knowledge_bases(m_parts[0], m_parts[1], dry_run=dry_run)
            mode_lbl = "DRY-RUN Preview" if dry_run else "Applied"
            return (
                f"🔀 **KB Merge ({mode_lbl}):** `{m_res['source_namespace']}` → `{m_res['target_namespace']}`\n"
                f"- Added: `{len(m_res['added'])}` | Skipped: `{len(m_res['skipped'])}` | Unchanged: `{len(m_res['unchanged'])}`"
            )
        except ValueError as e:
            return f"⚠️ **KB Merge failed:** {e}"

    return (
        "📚 **KB Commands:** `!kb list [ns]` | `!kb search <query>` | `!kb save <kind> <title> :: <content>` | "
        "`!kb ingest <url>` | `!kb merge <src> <dst> [--apply]`"
    )
