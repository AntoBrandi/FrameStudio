"""Installing a local engine as a job (M3.3), on the download lane."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from framestudio.jobs.base import JobContext, JobError, JobKind, JobSnapshot

if TYPE_CHECKING:
    from framestudio.services import Services


class EngineInstallJob(JobKind):
    kind: ClassVar[str] = "engine.install"
    lane = "download"

    def title(self, payload: dict[str, Any]) -> str:
        return str(payload.get("title", "Install a local engine"))

    async def run(self, ctx: JobContext) -> dict[str, Any] | None:
        engine = ctx.services.engines.get(ctx.payload.get("engine", ""))
        if engine is None:
            raise JobError("unknown_engine", "No such engine.")
        await engine.install(ctx)
        return {"engine": engine.id}

    def on_change(self, services: Services, job: JobSnapshot) -> None:
        engine = services.engines.get((job.payload or {}).get("engine", ""))
        if engine is not None:
            services.events.publish("engine.updated", engine.state().model_dump(mode="json"))
