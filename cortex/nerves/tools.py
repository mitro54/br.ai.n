"""Native orchestrator tools and multi-hop agentic tool execution loop."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time

from fastapi.responses import JSONResponse

import mover
from cortex.cerebellum.pipeline import latest_builder_container
from cortex.hippocampus.workspace import resolve_confined_path
from cortex.nerves.human_adapter import human_adapter
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-Orchestrator")


async def execute_tool_async(name: str, args: dict, project_dir: str) -> str:
    """Async tool dispatcher supporting `hu.ma.n` organ RPC tools alongside local workspace tools."""
    if name == "human_body_status":
        return json.dumps(human_adapter.status_snapshot(), ensure_ascii=False)

    if name == "human_invoke_organ":
        capability = str(args.get("capability", "")).strip()
        if not capability:
            return "Error: human_invoke_organ requires a non-empty 'capability'."
        try:
            res = await human_adapter.invoke_organ_capability(
                capability,
                payload=args.get("payload") if isinstance(args.get("payload"), dict) else {},
                turn_id=args.get("turn_id"),
                timeout_s=float(args.get("timeout_s", 60.0)),
            )
            return json.dumps(res, ensure_ascii=False)[:6000]
        except PermissionError as exc:
            return f"Blocked by hu.ma.n Immune Gate (403): {exc}"
        except Exception as exc:  # noqa: BLE001
            return f"Error invoking hu.ma.n capability '{capability}': {exc}"

    return execute_tool(name, args, project_dir)


def execute_tool(name: str, args: dict, project_dir: str) -> str:
    """Execute a native orchestrator tool strictly confined inside `project_dir`."""
    if name == "orchestrator_build_logs":
        try:
            container_name = latest_builder_container()
            if not container_name:
                return "Error: No build pipelines found."

            result = subprocess.run(["docker", "logs", "--tail", "200", container_name], capture_output=True, text=True, check=False)
            logs_output = (result.stdout + "\n" + result.stderr).strip()

            if not logs_output:
                return f"Logs for {container_name} are currently empty."

            if len(logs_output) > 5000:
                logs_output = "... [Logs Truncated]\n" + logs_output[-5000:]
            return f"Logs for {container_name}:\n{logs_output}"
        except (subprocess.SubprocessError, OSError) as e:
            return f"Error fetching logs: {e}"

    path = args.get("path", "")
    if not path or not project_dir:
        return "Error: Missing path or project directory."

    safe_rel_path = mover.sanitize_path(path)
    abs_path = resolve_confined_path(project_dir, safe_rel_path)
    if not abs_path:
        return f"Error: Path `{path}` escapes project directory."

    if name == "orchestrator_read_file":
        try:
            if not safe_rel_path or not os.path.isfile(abs_path):
                return f"Error: File `{safe_rel_path or path}` not found."
            with open(abs_path, encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            return f"Error reading file: {e}"

    if name == "orchestrator_expand_dir":
        try:
            if not os.path.exists(abs_path) or not os.path.isdir(abs_path):
                return f"Error: Directory `{safe_rel_path}` not found."

            skeleton = [f"[EXPANDED DIR: {safe_rel_path}]"]
            signature_re = re.compile(
                r"^\s*(?:class|def|function|interface|type|async\s+function)\s+([a-zA-Z0-9_]+)",
                re.MULTILINE,
            )

            for item in os.listdir(abs_path):
                item_path = resolve_confined_path(project_dir, os.path.join(safe_rel_path, item))
                if not item_path:
                    continue
                if os.path.isdir(item_path):
                    if item not in ["node_modules", ".git", "venv", ".venv", "__pycache__", "dist", "build"]:
                        skeleton.append(f"{item}/ (directory)")
                elif item.endswith((".py", ".ts", ".js", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cpp")):
                    try:
                        with open(item_path, encoding="utf-8") as f:
                            content = f.read()
                            matches = signature_re.findall(content)
                            skeleton.append(f"{item}")
                            for m in matches:
                                skeleton.append(f"  - {m}")
                    except (OSError, UnicodeDecodeError):
                        skeleton.append(f"{item}")
            return "\n".join(skeleton)
        except OSError as e:
            return f"Error expanding directory: {e}"

    return f"Error: Unknown tool `{name}`"


async def handle_agentic_request(
    body: dict,
    project_dir: str,
    target_url: str,
    is_native: bool,
    lock: asyncio.Lock,
    backend_is_ollama: bool = True,
):
    """Handle a tool-enabled request by recursively executing tools and re-running the LLM."""
    max_hops = 4
    current_hops = 0

    original_messages = body.get("messages", [])
    response_is_native = backend_is_ollama and is_native

    while current_hops < max_hops:
        current_hops += 1
        logger.info(f"Agentic Loop: Hop {current_hops}/{max_hops}")

        temp_body = body.copy()
        temp_body["stream"] = False

        try:
            resp = await state.http_client.post(target_url, json=temp_body, timeout=600.0)
            if resp.status_code != 200:
                return JSONResponse(status_code=resp.status_code, content={"error": "Agentic inference failed."})

            data = resp.json()
            message = data.get("message", {}) if response_is_native else data.get("choices", [{}])[0].get("message", {})

            tool_calls = message.get("tool_calls", [])
            if not tool_calls:
                if not backend_is_ollama and is_native:
                    choice = data.get("choices", [{}])[0]
                    data = {
                        "model": "Bob",
                        "message": choice.get("message", {"role": "assistant", "content": ""}),
                        "done": True,
                    }
                else:
                    data["model"] = "Bob"
                    if "id" in data:
                        data["id"] = "chatcmpl-Bob"
                return JSONResponse(content=data)

            original_messages.append(message)

            for tc in tool_calls:
                func = tc.get("function", {})
                name = func.get("name")
                args = func.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (json.JSONDecodeError, TypeError):
                        args = {}

                logger.info(f"Executing Tool: {name}({args})")
                result = await execute_tool_async(name, args, project_dir)

                tool_msg = (
                    {
                        "role": "tool",
                        "name": name,
                        "content": result,
                        "tool_call_id": tc.get("id", f"call_{int(time.time())}"),
                    }
                    if response_is_native
                    else {"role": "tool", "content": result}
                )
                original_messages.append(tool_msg)

            body["messages"] = original_messages

        except Exception as e:  # noqa: BLE001
            logger.error(f"Agentic Loop Error: {e}")
            break

    return JSONResponse(status_code=500, content={"error": "Agentic loop exceeded max hops or failed."})
