"""The local engine interface (plan step M3.3, decision D3).

Every local engine (ComfyUI first, stable-diffusion.cpp in M3.8, the mock
engine for tests) offers the same life cycle: it can be installed, started and
checked, it runs a job with progress and can be cancelled midway, it releases
GPU memory when another consumer needs the lane, and it stops. Engines keep
their models loaded between jobs; :class:`GpuLane` asks the current holder to
release only when a different consumer claims the GPU.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.providers.base import GenerationOutput

log = logging.getLogger("framestudio")

EngineStatus = Literal["missing", "installing", "installed", "starting", "running", "failed"]


class EngineState(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    id: str
    name: str
    status: EngineStatus
    #: What is installed, in a few words ("ComfyUI v0.45.0 · PyTorch 2.14.1+cu130").
    version: str | None = None
    #: NVIDIA's on-demand weight loading: True active, False fell back to the
    #: legacy loader, None not applicable or not known yet.
    dynamic_vram: bool | None = None
    #: The start-up flags derived from the hardware profile.
    flags: list[str] = []
    #: Something the person should know (a fallback, a failed start).
    message: str | None = None
    #: The model kept loaded between jobs, if any.
    loaded: str | None = None
    #: Since the engine started: jobs finished, and how many of them had to
    #: load their model (the rest found it still loaded).
    runs: int = 0
    loads: int = 0
    #: Disk the installation takes (or would take, as an estimate).
    install_bytes: int | None = None
    install_job_id: str | None = None


@dataclass
class EngineRun:
    """One job for an engine: a workflow (or equivalent) and what produced it."""

    workflow: dict[str, Any]
    #: A short name of the model it loads, for "loaded" and reuse reports.
    model: str
    #: Where its outputs are written by the engine (read back after the run).
    output_prefix: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class EngineResult:
    outputs: list[GenerationOutput]
    #: The model was already loaded from an earlier job (no reload).
    reused_model: bool = False
    #: Node ids the engine served from its cache.
    cached_nodes: list[str] = field(default_factory=list)


@runtime_checkable
class Engine(Protocol):
    id: str
    name: str

    def state(self) -> EngineState: ...

    async def install(self, ctx: JobContext) -> None: ...

    async def start(self) -> None: ...

    async def health(self) -> bool: ...

    async def run(self, job: EngineRun, ctx: JobContext) -> EngineResult: ...

    async def release(self) -> None: ...

    async def stop(self) -> None: ...


class GpuLane:
    """Who holds the GPU. Engines keep their models loaded between jobs; when
    a different consumer (another engine, VoiceStudio, a local LLM) claims the
    lane, the holder is asked to release its memory first.

    Work in progress holds the lane (:meth:`use`): a picture being made, a
    language model's reply. Another consumer's claim waits until that work
    ends, so turns are taken between jobs and replies, never in the middle of
    one (the Director on the GPU and an image job alternate cleanly)."""

    def __init__(self) -> None:
        self.holder: str | None = None
        self._release: dict[str, Callable[[], Awaitable[None]]] = {}
        self._busy: dict[str, int] = {}
        self._changed = asyncio.Condition()

    def register(self, consumer: str, release: Callable[[], Awaitable[None]]) -> None:
        self._release[consumer] = release

    def busy(self, consumer: str | None = None) -> bool:
        """Someone (or ``consumer``) is working on the GPU right now."""
        if consumer is not None:
            return self._busy.get(consumer, 0) > 0
        return any(self._busy.values())

    def _others_busy(self, consumer: str) -> bool:
        return any(count for name, count in self._busy.items() if name != consumer)

    async def _take(self, consumer: str) -> None:
        """Under the lock, once no one else is working: the holder releases."""
        await self._changed.wait_for(lambda: not self._others_busy(consumer))
        if self.holder is not None and self.holder != consumer:
            release = self._release.get(self.holder)
            if release is not None:
                try:
                    await release()
                except Exception:
                    log.warning("%s could not release the GPU", self.holder, exc_info=True)
        self.holder = consumer

    async def claim(self, consumer: str) -> None:
        """Hold the GPU: wait for other work on it to end, then the holder
        releases its memory (the same consumer keeps its model loaded)."""
        async with self._changed:
            await self._take(consumer)

    @asynccontextmanager
    async def use(self, consumer: str) -> AsyncIterator[None]:
        """Claim the GPU and keep it for the work inside the block; other
        claims wait until it ends. The model stays loaded afterwards."""
        async with self._changed:
            await self._take(consumer)
            self._busy[consumer] = self._busy.get(consumer, 0) + 1
        try:
            yield
        finally:
            async with self._changed:
                self._busy[consumer] -= 1
                self._changed.notify_all()
