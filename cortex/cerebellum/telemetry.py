"""Live agent & subagent swarm activity telemetry hub (`cortex/cerebellum/telemetry.py`).

Tracks real-time per-agent status cards (role, model, current tool/file, elapsed time)
and a bounded live event stream that can be inspected as a quick checkpoint JSON snapshot
or subscribed to via Server-Sent Events (SSE) in the Dashboard and external clients.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class AgentStatusCard:
    """Current live state of one build/swarm agent or subagent."""

    agent_id: str
    project_name: str
    step_id: str
    role: str
    model: str
    target: str  # "local" | "paid"
    status: str  # "queued" | "thinking" | "tool_call" | "verifying" | "completed" | "failed" | "paused"
    current_action: str = ""
    current_file: str = ""
    tool_calls_count: int = 0
    started_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        now = time.time()
        end_ref = self.updated_at if self.status in ("completed", "failed", "paused") else now
        d["elapsed_s"] = round(max(0.0, end_ref - self.started_at), 1) if self.started_at else 0.0
        return d


@dataclass
class ActivityEvent:
    """Single timestamped entry in the live swarm/agent activity feed."""

    id: int
    ts: float
    project_name: str
    agent_id: str
    role: str
    kind: str  # "agent_started" | "thinking" | "tool_call" | "verifying" | "escalation" | "checkpoint" | "completed" | "failed" | "swarm_batch"
    message: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AgentActivityHub:
    """In-memory pub/sub hub for real-time agent & swarm observability."""

    def __init__(self, max_events: int = 200, max_agents: int = 60) -> None:
        self._agents: dict[str, AgentStatusCard] = {}
        self._events: deque[ActivityEvent] = deque(maxlen=max_events)
        self._max_agents = max_agents
        self._seq = 0
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def _broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(payload)
            except (asyncio.QueueFull, asyncio.QueueEmpty):
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def _prune_old_agents(self) -> None:
        if len(self._agents) <= self._max_agents:
            return
        terminal = [
            (card.updated_at, aid)
            for aid, card in self._agents.items()
            if card.status in ("completed", "failed", "paused")
        ]
        terminal.sort()
        for _, aid in terminal[: len(self._agents) - self._max_agents]:
            self._agents.pop(aid, None)

    def upsert_agent(
        self,
        *,
        agent_id: str,
        project_name: str,
        step_id: str,
        role: str,
        model: str,
        target: str,
        status: str,
        current_action: str = "",
        current_file: str = "",
        tool_calls_count: int | None = None,
    ) -> AgentStatusCard:
        now = time.time()
        existing = self._agents.get(agent_id)
        if existing is None:
            card = AgentStatusCard(
                agent_id=agent_id,
                project_name=project_name,
                step_id=step_id,
                role=role,
                model=model,
                target=target,
                status=status,
                current_action=current_action,
                current_file=current_file,
                tool_calls_count=tool_calls_count or 0,
                started_at=now,
                updated_at=now,
            )
            self._agents[agent_id] = card
        else:
            existing.role = role or existing.role
            existing.model = model or existing.model
            existing.target = target or existing.target
            existing.status = status
            if current_action:
                existing.current_action = current_action
            if current_file:
                existing.current_file = current_file
            if tool_calls_count is not None:
                existing.tool_calls_count = tool_calls_count
            existing.updated_at = now
            card = existing

        self._prune_old_agents()
        self._broadcast({"type": "agent", "agent": card.to_dict()})
        return card

    def emit(
        self,
        *,
        project_name: str,
        agent_id: str,
        role: str,
        kind: str,
        message: str,
        detail: str = "",
    ) -> ActivityEvent:
        self._seq += 1
        ev = ActivityEvent(
            id=self._seq,
            ts=time.time(),
            project_name=project_name,
            agent_id=agent_id,
            role=role,
            kind=kind,
            message=message[:400],
            detail=detail[:800],
        )
        self._events.append(ev)
        self._broadcast({"type": "event", "event": ev.to_dict()})
        return ev

    def snapshot(self, project_name: str | None = None, limit: int = 80) -> dict[str, Any]:
        agents = [
            c.to_dict()
            for c in sorted(self._agents.values(), key=lambda a: a.updated_at, reverse=True)
            if not project_name or c.project_name == project_name
        ]
        events = [
            e.to_dict()
            for e in self._events
            if not project_name or e.project_name == project_name
        ][-limit:]
        active_count = sum(1 for a in agents if a["status"] in ("queued", "thinking", "tool_call", "verifying"))
        return {
            "active_count": active_count,
            "agents": agents,
            "events": events,
            "ts": time.time(),
        }

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def clear(self, project_name: str | None = None) -> None:
        if project_name is None:
            self._agents.clear()
            self._events.clear()
        else:
            for aid in [k for k, v in self._agents.items() if v.project_name == project_name]:
                self._agents.pop(aid, None)
            self._events = deque(
                (e for e in self._events if e.project_name != project_name),
                maxlen=self._events.maxlen,
            )


activity_hub = AgentActivityHub()
