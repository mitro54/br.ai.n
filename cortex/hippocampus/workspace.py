"""Workspace helpers, symlink-confined path resolution, symbol skeletons, and git cloning."""

from __future__ import annotations

import logging
import os
import re
import subprocess

import mover

logger = logging.getLogger("Bob-Orchestrator")


def extract_message_text(content) -> str:
    """Safely extract plain text from str, None, or OpenAI multimodal content lists."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return "" if content is None else str(content)


def resolve_confined_path(root_dir: str, rel_path: str) -> str | None:
    """Resolve rel_path inside root_dir and ensure symlinks/traversal/null-bytes cannot escape root_dir."""
    if not root_dir or rel_path is None:
        return None
    if "\x00" in root_dir or "\x00" in rel_path:
        return None
    try:
        real_root = os.path.realpath(root_dir)
        candidate = os.path.join(real_root, rel_path) if rel_path else real_root
        real_target = os.path.realpath(candidate)
        if os.path.commonpath([real_root, real_target]) != real_root:
            return None
    except (ValueError, OSError):
        return None
    return real_target


def get_bound_project_dir(messages: list) -> str | None:
    """Find the project directory bound to the current conversation ID."""
    conv_id = mover.get_conversation_id(messages)
    conv_dir = "conversations"
    if not os.path.exists(conv_dir):
        return None

    for item in os.listdir(conv_dir):
        if item.endswith(f"_{conv_id}"):
            return os.path.join(conv_dir, item)
    return None


def get_project_tree(project_dir: str) -> str:
    """Generate a pruned directory tree for the project."""
    try:
        cmd = [
            "tree", project_dir, "-I",
            "node_modules|.git|venv|.venv|__pycache__|dist|build|public|.knowledge_base|.cline_context|.cline_logs",
        ]
        output = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL)
        if len(output) > 5000:
            return output[:5000] + "\n... [Tree truncated for context safety]"
        return output
    except (subprocess.SubprocessError, OSError):
        return ""


def get_symbol_skeleton(project_dir: str) -> str:
    """Match class and function signatures to create a compact project skeleton."""
    skeleton = ["[PROJECT SYMBOL SKELETON]"]
    signature_re = re.compile(
        r"^\s*(?:class|def|function|interface|type|async\s+function)\s+([a-zA-Z0-9_]+)",
        re.MULTILINE,
    )

    total_chars = 0
    max_skeleton_chars = 10000

    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [
            d for d in dirs
            if d not in [
                "node_modules", ".git", "venv", ".venv", "__pycache__",
                "dist", "build", "public", ".knowledge_base", ".cline_context", ".cline_logs",
            ]
        ]

        for file in files:
            if file.endswith((".py", ".ts", ".js", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cpp")):
                rel_path = os.path.relpath(os.path.join(root, file), project_dir)
                try:
                    with open(os.path.join(root, file), encoding="utf-8") as f:
                        content = f.read()
                        matches = signature_re.findall(content)
                        if matches:
                            file_block = [f"\n{rel_path}"]
                            for m in matches:
                                file_block.append(f"  - {m}")
                            block_str = "\n".join(file_block)
                            if total_chars + len(block_str) > max_skeleton_chars:
                                skeleton.append("\n... [Skeleton truncated: Use <expand_dir> or @filename for more detail]")
                                return "\n".join(skeleton)
                            skeleton.append(block_str)
                            total_chars += len(block_str)
                except (OSError, UnicodeDecodeError):
                    continue

    return "\n".join(skeleton)


def parse_file_mentions(text: str, project_dir: str) -> str:
    """Detect @filename mentions and read their content."""
    mentions = re.findall(r"@([a-zA-Z0-9_\-\./\\]+\.[a-zA-Z0-9]+)", text)
    if not mentions:
        return ""

    context_blocks = ["\n[REQUESTED FILE CONTENT]"]
    for filename in mentions:
        found_path = None
        for root, _, files in os.walk(project_dir):
            if filename in files:
                found_path = os.path.join(root, filename)
                break
            normalized_target = filename.replace("\\", "/")
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), project_dir).replace("\\", "/")
                if rel == normalized_target or rel.endswith("/" + normalized_target):
                    found_path = os.path.join(root, f)
                    break
            if found_path:
                break

        if found_path:
            try:
                with open(found_path, encoding="utf-8") as f:
                    content = f.read()
                    context_blocks.append(f'\n<file name="{os.path.relpath(found_path, project_dir)}">\n{content}\n</file>')
            except OSError as e:
                context_blocks.append(f"\n[Error reading {filename}: {e}]")

    return "\n".join(context_blocks) if len(context_blocks) > 1 else ""


def is_valid_git_url(url: str) -> bool:
    """Reject option-like values and require a standard git URL format."""
    if not url or url.startswith("-"):
        return False
    return url.startswith(("https://", "http://", "ssh://", "git://", "git@"))


def handle_clone_command(messages: list) -> str:
    """Handle !clone command by cloning the repo into the conversation project directory."""
    try:
        last_msg = extract_message_text(messages[-1].get("content")).strip()
        parts = last_msg.split()
        repo_url = None
        kb_url = None

        for i, part in enumerate(parts):
            if part.startswith(("http", "git@", "ssh://", "git://")):
                if i > 0 and parts[i - 1] == "--kb":
                    kb_url = part
                elif repo_url is None:
                    repo_url = part
            elif part == "--repo" and i + 1 < len(parts):
                repo_url = parts[i + 1]

        if repo_url is not None and not is_valid_git_url(repo_url):
            return "❌ **Clone Failed:** Invalid repository URL."
        if kb_url is not None and not is_valid_git_url(kb_url):
            return "❌ **Clone Failed:** Invalid knowledge base URL."

        repo_url_provided = repo_url is not None
        bound_dir = get_bound_project_dir(messages)

        target_dir = None
        repo_name = "project"

        if repo_url_provided:
            raw_name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")
            repo_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw_name).strip("._") or "project"
            prefix = repo_name[:60]
            conv_id = mover.get_conversation_id(messages)
            target_dir = os.path.join("conversations", f"{prefix}_{conv_id}")
        elif bound_dir:
            target_dir = bound_dir
            repo_name = os.path.basename(bound_dir).split("_")[0]
        else:
            return "❌ **Clone Failed:** No repository URL provided and no existing project is bound."

        if os.path.exists(target_dir):
            if not kb_url:
                return f"✅ **Project Bound:** `{repo_name}` is already linked to this conversation."

            kb_dir = os.path.join(target_dir, ".knowledge_base")
            if os.path.exists(kb_dir):
                return f"✅ **Project & KB Bound:** `{repo_name}` is already linked with its knowledge base."

            logger.info(f"Existing project found, but KB is missing. Cloning KB from {kb_url}...")
            subprocess.run(["git", "clone", "--", kb_url, kb_dir], check=True, capture_output=True)
            return f"✅ **Linked Knowledge Base:** Added `.knowledge_base/` to existing project `{repo_name}`."

        subprocess.run(["git", "clone", "--", repo_url, target_dir], check=True, capture_output=True)

        msg = f"✅ **Cloned Repository:** `{repo_name}` into bound conversation folder.\n"

        if kb_url:
            kb_dir = os.path.join(target_dir, ".knowledge_base")
            subprocess.run(["git", "clone", "--", kb_url, kb_dir], check=True, capture_output=True)
            msg += "✅ **Linked Knowledge Base:** Cloned into `.knowledge_base/`.\n"

        tree_cmd = [
            "tree", target_dir, "-L", "3", "-I",
            "node_modules|.git|venv|.venv|__pycache__|dist|build|public|.knowledge_base",
        ]
        try:
            tree_output = subprocess.check_output(tree_cmd, text=True, stderr=subprocess.DEVNULL)
            msg += f"\n**Directory Structure:**\n```\n{tree_output}\n```"
        except (subprocess.SubprocessError, OSError):
            pass

        return msg

    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to clone: {e.stderr.decode('utf-8', errors='ignore') if e.stderr else e}")
        return "❌ **Clone Failed:** Process error occurred."
    except Exception as e:  # noqa: BLE001
        return f"❌ **Error during clone:** {e}"
