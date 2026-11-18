"""Checking a local language model's tool use (plan step M6.7): the
tool-call check (``director.toolcalls``) as a job, and what Settings shows
about the models on this machine."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel

from framestudio.director import toolcalls
from framestudio.jobs.base import JobContext, JobError, JobKind, JobSnapshot
from framestudio.llm.local_api import PROVIDER, LocalLLM

if TYPE_CHECKING:
    from framestudio.services import Services


class LocalModelCheck(BaseModel):
    valid: float
    right: float
    passed: bool
    checked_at: str
    seconds: float
    #: "this machine", or "bundled" for a result that ships with the app.
    source: str


class LocalModelOut(BaseModel):
    model_id: str
    variant_id: str
    name: str
    vision: bool
    #: The Director and the other tasks can use it (installed and checked).
    offered: bool
    check: LocalModelCheck | None


class LocalModels(BaseModel):
    #: llama.cpp is installed.
    engine_installed: bool
    #: Where the model runs here: "cpu" (the GPU stays free) or "gpu".
    placement: str
    models: list[LocalModelOut]
    #: The tool-call check's pass mark (share of valid calls).
    pass_mark: float


def checks_folder(services: Services) -> Any:
    return services.paths.root / "director-checks"


def local_llm(services: Services) -> LocalLLM:
    engine = services.engines.get("llamacpp")
    if engine is None:
        raise JobError("no_engine", "llama.cpp is not available here.")
    return LocalLLM(services, engine)  # type: ignore[arg-type]


def local_models(services: Services) -> LocalModels:
    llm = local_llm(services)
    folder = checks_folder(services)
    out = []
    for choice in llm.choices():
        check = toolcalls.load(f"{PROVIDER}/{choice.model_id}", folder)
        out.append(
            LocalModelOut(
                model_id=choice.model_id,
                variant_id=choice.variant_id,
                name=choice.name,
                vision=choice.mmproj is not None,
                offered=bool(check and check.passed),
                check=LocalModelCheck(
                    valid=check.valid,
                    right=check.right,
                    passed=check.passed,
                    checked_at=check.checked_at.isoformat(),
                    seconds=check.seconds,
                    source=check.source,
                )
                if check
                else None,
            )
        )
    return LocalModels(
        engine_installed=llm.engine.installed,
        placement=llm.engine.plan().placement,
        models=out,
        pass_mark=toolcalls.PASS,
    )


class _Unchecked:
    """The local adapter, allowed to talk to a model that has not passed yet."""

    def __init__(self, llm: LocalLLM) -> None:
        self.llm = llm
        self.id = llm.id

    async def list_models(self) -> Any:
        return await self.llm.list_models()

    def stream(self, request: Any) -> Any:
        return self.llm.stream(request, unchecked=True)

    async def complete(self, request: Any) -> Any:
        return await self.llm.complete(request, unchecked=True)


class ToolCheckJob(JobKind):
    kind: ClassVar[str] = "llm.toolcheck"
    lane = "cpu"

    def title(self, payload: dict[str, Any]) -> str:
        return f"Check tool use: {payload.get('name', payload.get('model_id', 'local model'))}"

    async def run(self, ctx: JobContext) -> dict[str, Any]:
        model_id = ctx.payload["model_id"]
        llm = local_llm(ctx.services)
        if not any(c.model_id == model_id for c in await asyncio.to_thread(llm.choices)):
            raise JobError("not_installed", f"{model_id} is not installed for llama.cpp.")
        ctx.progress(0.01, "Loading the model")

        def progress(done: int, total: int) -> None:
            ctx.progress(0.02 + 0.97 * done / total, f"Turn {done} of {total}")

        check = await toolcalls.run_check(
            _Unchecked(llm),
            model_id,
            progress=progress,  # type: ignore[arg-type]
        )
        check = check.model_copy(update={"model": f"{PROVIDER}/{model_id}"})
        await asyncio.to_thread(toolcalls.save, check, checks_folder(ctx.services))
        return {"model": check.model, "valid": check.valid, "passed": check.passed}

    def on_change(self, services: Services, job: JobSnapshot) -> None:
        if job.state in ("succeeded", "failed"):
            services.events.publish("connections.changed", {"provider": PROVIDER})
