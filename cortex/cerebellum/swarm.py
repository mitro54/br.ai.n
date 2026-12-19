"""Provider-aware sequential & parallel subagent swarm runner (`cortex/cerebellum/swarm.py`).

Respects hardware constraints automatically:
- Tasks routed to `local` (single 24 GB GPU) run through a bounded local semaphore (default 1)
  so concurrent subagents never OOM or fight over VRAM.
- Tasks routed to `paid` cloud APIs fan out cleanly in parallel up to `swarm_cloud_concurrency`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from cortex.prefrontal.config import get_config
from cortex.thalamus.policy import RouteDecision, resolve_route

SwarmMode = Literal["sequential", "parallel"]


@dataclass
class SwarmTask:
    """One unit of work assigned to a subagent worker."""

    id: str
    role: str
    prompt: str
    subsystem: str = "builder_coder"
    files_scope: list[str] = field(default_factory=list)


@dataclass
class SwarmWorkerResult:
    """Outcome of a single subagent worker."""

    task_id: str
    role: str
    target: str  # "local" | "paid"
    provider_name: str | None
    ok: bool
    output: str = ""
    error: str = ""
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SwarmReport:
    """Aggregated outcome of a sequential or parallel swarm run."""

    mode: SwarmMode
    results: list[SwarmWorkerResult] = field(default_factory=list)
    total_duration_ms: int = 0

    @property
    def all_ok(self) -> bool:
        return all(r.ok for r in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "all_ok": self.all_ok,
            "total_duration_ms": self.total_duration_ms,
            "results": [r.to_dict() for r in self.results],
        }


WorkerCallback = Callable[[SwarmTask, RouteDecision, str], Awaitable[str]]


class SwarmRunner:
    """Executes subagent tasks in sequential or provider-aware parallel mode."""

    def __init__(
        self,
        *,
        local_concurrency: int | None = None,
        cloud_concurrency: int | None = None,
    ) -> None:
        cfg = get_config()
        self.local_concurrency = max(1, local_concurrency or cfg.builder.swarm_local_concurrency)
        self.cloud_concurrency = max(1, cloud_concurrency or cfg.builder.swarm_cloud_concurrency)

    async def run(
        self,
        tasks: list[SwarmTask],
        worker_fn: WorkerCallback,
        *,
        mode: SwarmMode = "sequential",
        shared_context: str = "",
    ) -> SwarmReport:
        """Execute `tasks` sequentially (passing prior outputs forward) or in parallel."""
        t0 = time.monotonic()

        if mode == "sequential":
            results: list[SwarmWorkerResult] = []
            running_ctx = shared_context
            for task in tasks:
                decision = resolve_route(task.subsystem)
                res = await self._run_one(task, decision, worker_fn, running_ctx)
                results.append(res)
                if res.ok and res.output:
                    running_ctx = f"{running_ctx}\n\n[{task.role} ({task.id})]:\n{res.output}".strip()
                elif not res.ok:
                    break
            return SwarmReport(
                mode="sequential",
                results=results,
                total_duration_ms=int((time.monotonic() - t0) * 1000),
            )

        # Parallel mode with separate semaphores for local GPU vs cloud APIs
        local_sem = asyncio.Semaphore(self.local_concurrency)
        cloud_sem = asyncio.Semaphore(self.cloud_concurrency)

        async def _guarded(task: SwarmTask) -> SwarmWorkerResult:
            decision = resolve_route(task.subsystem)
            sem = cloud_sem if decision.target == "paid" else local_sem
            async with sem:
                return await self._run_one(task, decision, worker_fn, shared_context)

        results = list(await asyncio.gather(*(_guarded(t) for t in tasks)))
        return SwarmReport(
            mode="parallel",
            results=results,
            total_duration_ms=int((time.monotonic() - t0) * 1000),
        )

    @staticmethod
    async def _run_one(
        task: SwarmTask,
        decision: RouteDecision,
        worker_fn: WorkerCallback,
        context: str,
    ) -> SwarmWorkerResult:
        t0 = time.monotonic()
        try:
            output = await worker_fn(task, decision, context)
            return SwarmWorkerResult(
                task_id=task.id,
                role=task.role,
                target=decision.target,
                provider_name=decision.provider_name,
                ok=True,
                output=output,
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
        except Exception as e:  # noqa: BLE001
            return SwarmWorkerResult(
                task_id=task.id,
                role=task.role,
                target=decision.target,
                provider_name=decision.provider_name,
                ok=False,
                error=str(e),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
