"""Local engines (M3.3): state, install, start, stop, release, uninstall."""

from __future__ import annotations

import asyncio
import shutil

from fastapi import APIRouter, HTTPException, status

from framestudio.api.deps import ServicesDep
from framestudio.engines.base import EngineState
from framestudio.engines.comfyui.engine import ComfyEngine
from framestudio.engines.jobs import EngineInstallJob
from framestudio.engines.llamacpp.engine import LlamaEngine
from framestudio.engines.sdcpp.engine import SdcppEngine
from framestudio.providers.base import ProviderError

router = APIRouter(prefix="/api", tags=["engines"])
HEADROOM = 2 * 1024**3
#: The engines with an installer (the mock engine has none).
LocalEngine = ComfyEngine | SdcppEngine | LlamaEngine


class EngineOut(EngineState):
    #: What an install would bring on this machine, and its estimated size.
    plan: str
    plan_note: str | None
    #: An install can bring something on this machine (a build exists for it).
    installable: bool
    #: Installed, but installing again would bring a better build for how it
    #: is set up (llama.cpp's GPU build once the model should run on the GPU).
    outdated: bool = False


def _out(services: ServicesDep, engine: LocalEngine) -> EngineOut:
    plan = engine.plan()
    installable = getattr(plan, "build", True) is not None
    return EngineOut(
        **engine.state().model_dump(),
        plan=plan.describe(),
        plan_note=plan.note,
        installable=installable,
        outdated=bool(getattr(engine, "outdated", False)),
    )


def _engine(services: ServicesDep, engine_id: str) -> LocalEngine:
    engine = services.engines.get(engine_id)
    if not isinstance(engine, ComfyEngine | SdcppEngine | LlamaEngine):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such engine.")
    return engine


@router.get("/engines")
def engines(services: ServicesDep) -> list[EngineOut]:
    """The local engines: ComfyUI, then stable-diffusion.cpp (M3.8)."""
    return [
        _out(services, e)
        for e in services.engines.values()
        if isinstance(e, ComfyEngine | SdcppEngine | LlamaEngine)
    ]


async def start_engine_install(services: ServicesDep, engine: LocalEngine) -> EngineOut:
    """Queue the engine's install (once), only when the person asks: ComfyUI
    is several GB from GitHub, PyPI and PyTorch's index; stable-diffusion.cpp
    a prebuilt archive of tens of MB from GitHub. 507 without the room, 409
    when GitHub is switched off or no build exists for this machine."""
    outdated = bool(getattr(engine, "outdated", False))
    if engine.installed or engine.install_job_id:
        current = engine.install_job_id and await services.jobs.get(engine.install_job_id)
        if (engine.installed and not outdated) or (
            current and current.state in ("queued", "running")
        ):
            return _out(services, engine)
    plan = engine.plan()
    if getattr(plan, "build", True) is None:
        raise HTTPException(409, plan.note or f"{engine.name} has no build for this machine.")
    if not engine.fake:
        need = plan.estimated_bytes + HEADROOM
        engine.paths.root.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(engine.paths.root).free
        if need > free:
            raise HTTPException(
                507,
                f"Installing {engine.name} needs about {need / 1e9:.1f} GB free; "
                f"{free / 1e9:.1f} GB is.",
            )
        try:
            await asyncio.to_thread(services.connections.allow_download, "github")
        except Exception as exc:  # switched off by the user
            raise HTTPException(409, str(exc)) from None
    title = f"Install {engine.name}"
    job = await services.jobs.submit(
        EngineInstallJob.kind, {"engine": engine.id, "title": title}, title=title
    )
    engine.install_job_id = job.id
    return _out(services, engine)


@router.post("/engines/{engine_id}/install", status_code=status.HTTP_202_ACCEPTED,
             responses={404: {}, 409: {}, 507: {}})  # fmt: skip
async def install_engine(engine_id: str, services: ServicesDep) -> EngineOut:
    """Install the engine (ComfyUI with PyTorch for this GPU, or the
    stable-diffusion.cpp or llama.cpp build for this machine) as a job; an
    ``outdated`` installation is replaced."""
    return await start_engine_install(services, _engine(services, engine_id))


@router.post("/engines/{engine_id}/start", responses={404: {}, 409: {}})
async def start_engine(engine_id: str, services: ServicesDep) -> EngineOut:
    engine = _engine(services, engine_id)
    try:
        await engine.start()
    except ProviderError as exc:
        raise HTTPException(409, exc.message) from None
    return _out(services, engine)


@router.post("/engines/{engine_id}/stop", responses={404: {}})
async def stop_engine(engine_id: str, services: ServicesDep) -> EngineOut:
    engine = _engine(services, engine_id)
    await engine.stop()
    return _out(services, engine)


@router.post("/engines/{engine_id}/release", responses={404: {}})
async def release_engine(engine_id: str, services: ServicesDep) -> EngineOut:
    """Unload its models and free GPU memory now."""
    engine = _engine(services, engine_id)
    await engine.release()
    return _out(services, engine)


@router.delete("/engines/{engine_id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: {}})
async def uninstall_engine(engine_id: str, services: ServicesDep) -> None:
    """Remove the engine and its environment (downloaded models stay)."""
    engine = _engine(services, engine_id)
    await engine.uninstall()
    services.events.publish("engine.updated", engine.state().model_dump(mode="json"))
