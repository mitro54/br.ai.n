"""Live agent & subagent swarm activity checkpoint + SSE streaming routes."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from cortex.cerebellum.telemetry import activity_hub

router = APIRouter()


@router.get("/swarm/activity")
async def control_swarm_activity(project: str | None = None, limit: int = 80):
    """Return an instant checkpoint snapshot of all live/recent build & swarm agents."""
    return JSONResponse(content=activity_hub.snapshot(project_name=project or None, limit=max(1, min(limit, 200))))


@router.get("/swarm/events")
async def control_swarm_events(request: Request, project: str | None = None):
    """Server-Sent Events (SSE) live activity stream for active agents & subagent swarms."""
    proj_filter = (project or "").strip() or None

    async def _stream():
        snap = activity_hub.snapshot(project_name=proj_filter)
        yield f"event: snapshot\ndata: {json.dumps(snap)}\n\n".encode()

        q = activity_hub.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=10.0)
                except TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                if proj_filter:
                    item = msg.get("agent") or msg.get("event") or {}
                    if item.get("project_name") != proj_filter:
                        continue
                ev_type = msg.get("type", "event")
                yield f"event: {ev_type}\ndata: {json.dumps(msg)}\n\n".encode()
        except asyncio.CancelledError:
            pass
        finally:
            activity_hub.unsubscribe(q)

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
