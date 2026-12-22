"""Pluggable Tool Registry for `cortex.cerebellum` coding & automation agents.

Allows registering new tools via `@build_tool_registry.register(...)` without modifying
core step-executor dispatch logic - making the build pipeline cleanly extensible as the
project scales up.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class ToolContext:
    """Execution context passed to every registered coding/automation tool."""

    project_dir: str
    touched_files: set[str]


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[str]]


@dataclass
class RegisteredTool:
    """Metadata + OpenAI function schema + async handler for one registered tool."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Extensible registry of OpenAI-compatible function tools."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(
        self,
        name: str,
        *,
        description: str,
        parameters: dict[str, Any],
    ) -> Callable[[ToolHandler], ToolHandler]:
        """Decorator registering an async tool handler under `name`."""
        def _decorator(fn: ToolHandler) -> ToolHandler:
            self._tools[name] = RegisteredTool(
                name=name,
                description=description,
                parameters=parameters,
                handler=fn,
            )
            return fn
        return _decorator

    def register_tool(self, tool: RegisteredTool) -> None:
        """Programmatically register a `RegisteredTool` instance."""
        self._tools[tool.name] = tool

    def list_names(self) -> list[str]:
        return list(self._tools.keys())

    def openai_schemas(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    async def dispatch(self, name: str, args: dict[str, Any], ctx: ToolContext) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: Unknown tool '{name}'."
        try:
            return await tool.handler(args, ctx)
        except (PermissionError, ValueError, TypeError, OSError) as e:
            return f"Error: {e}"


build_tool_registry = ToolRegistry()
