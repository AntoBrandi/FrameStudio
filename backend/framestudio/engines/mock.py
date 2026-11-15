"""The mock engine behind the engine interface (decision D8): it is always
installed and running, draws the mock engine's placeholder pictures and clips,
reports progress, can be cancelled, and counts releases (tests check the GPU
lane asks it to release)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from framestudio.engines.base import EngineResult, EngineRun, EngineState
from framestudio.providers.base import GenerationRequest
from framestudio.providers.mock import render_output

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext


class MockEngine:
    id = "mock"
    name = "Mock engine"

    def __init__(self) -> None:
        self.loaded: str | None = None
        self.releases = 0
        self.runs = 0

    def state(self) -> EngineState:
        return EngineState(
            id=self.id, name=self.name, status="running", loaded=self.loaded, runs=self.runs
        )

    async def install(self, ctx: JobContext) -> None:
        return None

    async def start(self) -> None:
        return None

    async def health(self) -> bool:
        return True

    async def run(self, job: EngineRun, ctx: JobContext) -> EngineResult:
        """``job.workflow`` holds a mock request: prompt, seed, mode, params."""
        spec: dict[str, Any] = job.workflow
        reused = self.loaded == job.model
        steps = int(spec.get("steps", 4))
        for step in range(steps):
            await asyncio.sleep(float(spec.get("step_seconds", 0.01)))
            ctx.progress((step + 1) / steps * 0.9, f"Step {step + 1} of {steps}")
        request = GenerationRequest(
            mode=spec.get("mode", "image"),
            prompt=spec.get("prompt", ""),
            seed=int(spec.get("seed", 0)),
            params=spec.get("params", {}),
        )
        output = await render_output(request, ctx.services.media)
        self.loaded = job.model
        self.runs += 1
        return EngineResult(outputs=[output], reused_model=reused)

    async def release(self) -> None:
        self.releases += 1
        self.loaded = None

    async def stop(self) -> None:
        self.loaded = None
