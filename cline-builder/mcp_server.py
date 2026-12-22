#!/usr/bin/env python3
"""
Model Context Protocol (MCP) Server for br.ai.n / Cline Builder
Exposes native tools for SearXNG Web Search, Web Page Fetching, and Local Knowledge Base search.
Runs over standard stdio JSON-RPC 2.0.
"""
import json
import os
import sys
import urllib.parse

import httpx

# Ensure the script's directory is always on the module search path
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

# Re-use logic from tool modules
from tools.fetch_page import fetch_and_clean
from tools.kb_search import search_kb

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://searxng:8080")
ORCHESTRATOR_URL = os.environ.get("ORCHESTRATOR_URL", "http://host.docker.internal:8000")


def execute_brain_kb_search(query: str, kind: str = "", namespace: str = "") -> str:
    """Query the unified Desktop br.ai.n Knowledge Base (skills, tools, subagents, docs)."""
    params = {"q": query, "limit": 8}
    if kind:
        params["kind"] = kind
    if namespace:
        params["namespace"] = namespace
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(f"{ORCHESTRATOR_URL}/api/v1/control/kb", params=params)
            if resp.status_code != 200:
                return f"br.ai.n KB unavailable (HTTP {resp.status_code})."
            entries = resp.json().get("entries", [])
            if not entries:
                return f"No br.ai.n KB entries matched '{query}'."
            lines = [f"### br.ai.n Unified KB Results (`{query}`)\n"]
            for e in entries:
                lines.append(f"**{e['namespace']}/{e['kind']}/{e['id']} - {e['title']}**")
                lines.append(f"{e.get('content', '')[:1200]}\n")
            return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"br.ai.n KB search error: {e}"


def execute_brain_kb_save(title: str, content: str, kind: str = "skill", namespace: str = "builder", tags: list | None = None) -> str:
    """Save a newly built skill, tool, subagent, or doc into the unified Desktop br.ai.n KB."""
    payload = {
        "title": title,
        "content": content,
        "kind": kind,
        "namespace": namespace,
        "tags": tags or ["builder"],
        "source": "cline-builder",
    }
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(f"{ORCHESTRATOR_URL}/api/v1/control/kb/entries", json=payload)
            if resp.status_code != 200:
                return f"Failed to save KB entry (HTTP {resp.status_code}): {resp.text[:200]}"
            data = resp.json()
            return f"Saved to br.ai.n KB: {data['namespace']}/{data['kind']}/{data['id']}"
    except Exception as e:  # noqa: BLE001
        return f"br.ai.n KB save error: {e}"


def execute_web_search(query: str) -> str:
    """Query SearXNG for web search results."""
    candidate_urls = [SEARXNG_URL, "http://host.docker.internal:8080"]
    candidate_urls = list(dict.fromkeys(candidate_urls))

    data = None
    last_error = None

    with httpx.Client(timeout=10.0) as client:
        for base_url in candidate_urls:
            try:
                url = f"{base_url}/search?q={urllib.parse.quote(query)}&format=json"
                resp = client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    break
                else:
                    last_error = f"HTTP {resp.status_code}"
            except Exception as e:  # noqa: BLE001
                last_error = str(e)

    if not data:
        return f"SearXNG search unavailable ({last_error}). Ensure SearXNG container is active."

    results = data.get("results", [])[:5]
    if not results:
        return f"No results found for: '{query}'"

    lines = [f"### SearXNG Search Results for: `{query}`\n"]
    for i, r in enumerate(results, 1):
        title = r.get("title", "Untitled")
        link = r.get("url", "")
        content = r.get("content", "").strip()
        lines.append(f"**{i}. [{title}]({link})**")
        if content:
            lines.append(f"> {content}\n")
        else:
            lines.append("")
    return "\n".join(lines)


def execute_fetch_page(url: str, max_chars: int = 15000) -> str:
    """Fetch public URL (with SSRF protection) and return clean text/markdown."""
    try:
        ok, text = fetch_and_clean(url, max_chars=max_chars, timeout=15.0)
        if not ok:
            return text
        if not text:
            return f"Page `{url}` returned empty content."
        return f"### Content from `{url}`\n\n{text}"
    except Exception as e:  # noqa: BLE001
        return f"Error fetching {url}: {e}"


# Tool definitions for MCP
TOOLS = [
    {
        "name": "searxng_web_search",
        "description": "Perform a private live web search using local SearXNG to look up framework documentation, APIs, and code examples.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query keywords"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "fetch_web_page",
        "description": "Fetch documentation and web page contents from a specific URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to fetch"
                }
            },
            "required": ["url"]
        }
    },
    {
        "name": "search_knowledge_base",
        "description": "Search the local project knowledge base (.knowledge_base/) for architectural patterns, component standards, and conventions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords or topic to look up in the project knowledge base"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "brain_kb_search",
        "description": "Search the unified br.ai.n Knowledge Base for reusable skills, tools, subagents, prompts, and reference docs across the entire system.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keywords"},
                "kind": {"type": "string", "description": "Optional filter: skill, tool, subagent, prompt, or doc"},
                "namespace": {"type": "string", "description": "Optional namespace filter"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "brain_kb_save",
        "description": "Save a new reusable skill, tool, subagent definition, prompt, or doc into the unified br.ai.n Knowledge Base for future builds and chats.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Concise title"},
                "content": {"type": "string", "description": "Full skill instructions, Python tool code, subagent prompt, or documentation"},
                "kind": {"type": "string", "description": "One of: skill, tool, subagent, prompt, doc"},
                "namespace": {"type": "string", "description": "Target KB namespace (default: builder)"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional search tags"}
            },
            "required": ["title", "content"]
        }
    }
]


SUPPORTED_MCP_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_MCP_VERSION = "2025-11-25"


def handle_request(req: dict) -> dict | None:
    """Handle incoming JSON-RPC 2.0 MCP request."""
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        req_ver = str((req.get("params") or {}).get("protocolVersion") or "").strip()
        negotiated = req_ver if req_ver in SUPPORTED_MCP_VERSIONS else DEFAULT_MCP_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {}
                },
                "serverInfo": {
                    "name": "brain-mcp-server",
                    "version": "1.0.0"
                }
            }
        }
    elif method == "notifications/initialized":
        return None
    elif method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": TOOLS
            }
        }
    elif method == "tools/call":
        params = req.get("params", {})
        tool_name = params.get("name")
        args = params.get("arguments", {})

        result_text = ""
        if tool_name == "searxng_web_search":
            query = args.get("query", "")
            result_text = execute_web_search(query)
        elif tool_name == "fetch_web_page":
            url = args.get("url", "")
            result_text = execute_fetch_page(url)
        elif tool_name == "search_knowledge_base":
            query = args.get("query", "")
            result_text = search_kb(query)
        elif tool_name == "brain_kb_search":
            result_text = execute_brain_kb_search(
                query=str(args.get("query", "")),
                kind=str(args.get("kind", "")),
                namespace=str(args.get("namespace", "")),
            )
        elif tool_name == "brain_kb_save":
            result_text = execute_brain_kb_save(
                title=str(args.get("title", "")),
                content=str(args.get("content", "")),
                kind=str(args.get("kind", "skill")),
                namespace=str(args.get("namespace", "builder")),
                tags=args.get("tags"),
            )
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": f"Tool not found: {tool_name}"
                }
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": result_text
                    }
                ]
            }
        }
    elif method == "ping":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {}
        }
    else:
        if req_id is not None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not supported: {method}"
                }
            }
        return None


def main():
    """Main stdio loop for MCP server."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
        except Exception as e:  # noqa: BLE001
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32700,
                    "message": f"Parse error: {e}"
                }
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
