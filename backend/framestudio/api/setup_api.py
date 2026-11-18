"""Setup: preflight, recommendations and the local models (M3.2)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from framestudio.api.deps import ServicesDep
from framestudio.api.engines_api import EngineOut, start_engine_install
from framestudio.engines.comfyui.engine import ComfyEngine
from framestudio.engines.llamacpp.engine import LlamaEngine
from framestudio.engines.sdcpp.engine import SdcppEngine
from framestudio.hardware import Tier, with_tier
from framestudio.local_models.library import InstallOut, LibraryError, LibraryModel
from framestudio.local_models.preflight import Preflight, preflight
from framestudio.local_models.recommend import Recommendation, recommend

router = APIRouter(prefix="/api", tags=["setup"])


@router.get("/setup/preflight")
async def setup_preflight(services: ServicesDep) -> Preflight:
    """What this machine can do for local models, with fixes for what holds it back."""
    profile = await asyncio.to_thread(services.hardware.profile)
    return await asyncio.to_thread(preflight, services, profile)


@router.get("/setup/recommendations")
async def setup_recommendations(
    services: ServicesDep,
    tier: Annotated[Tier | None, Query(description="Preview another tier")] = None,
) -> Recommendation:
    """The packs setup preselects for this machine (or for ``tier``), what
    runs locally and which hosted providers to connect for the rest."""
    profile = await asyncio.to_thread(services.hardware.profile)
    if tier is not None:
        profile = with_tier(profile, tier)
    return await asyncio.to_thread(recommend, services.local_catalog, profile, services.timings)


# ------------------------------------------------------------ first-run setup (M3.5)

#: Engines FrameStudio can run models on (llama.cpp for the offline Director, M6.7).
ENGINES_READY = {"comfyui", "sdcpp", "llamacpp"}


class SetupSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Pack ids from the recommendations.
    packs: list[str] = []
    #: Another variant than the recommended one, per model id.
    variants: dict[str, str] = {}
    #: The person accepted the licenses of the chosen models that need it.
    accept_licenses: bool = False


class SetupApplied(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    installs: list[InstallOut]
    #: The local engines the chosen models run on here, installing or installed.
    engines: list[EngineOut]
    #: Still to download (models and, when it is new, the engine).
    bytes: int


@router.post("/setup/apply", responses={404: {}, 409: {}, 422: {}, 507: {}})
async def setup_apply(body: SetupSelection, services: ServicesDep) -> SetupApplied:
    """Start what setup's "Choose models" step chose: the local engine when a
    chosen model needs it and it is missing, then every chosen variant. The
    downloads run as jobs on the download lane, in that order; the app stays
    usable meanwhile."""
    catalog = services.local_catalog
    profile = await asyncio.to_thread(services.hardware.profile)
    advice = await asyncio.to_thread(recommend, catalog, profile)
    packs = {p.id: p for p in advice.packs}
    unknown = [p for p in body.packs if p not in packs]
    if unknown:
        raise HTTPException(404, f"No pack {', '.join(unknown)}.")
    chosen: dict[str, str] = {}
    for pack_id in body.packs:
        for choice in packs[pack_id].models:
            variant = body.variants.get(choice.model_id, choice.variant.variant_id)
            if variant not in catalog.models[choice.model_id].variants:
                raise HTTPException(422, f"{choice.name} has no variant {variant}.")
            chosen[choice.model_id] = variant
    needed: dict[str, None] = {}  # ordered set: the engines the choice runs on here
    for model_id, variant_id in chosen.items():
        variant = catalog.models[model_id].variants[variant_id]
        here = services.model_library.engine_for(variant)
        if here not in ENGINES_READY:
            name = catalog.models[model_id].name
            raise HTTPException(409, f"{name} needs an engine FrameStudio does not run yet.")
        needed[here] = None
    if not body.accept_licenses:
        accepted = await asyncio.to_thread(services.model_library.accepted_licenses)
        pending = {
            catalog.licenses[m.license].name
            for m in (catalog.models[i] for i in chosen)
            if catalog.licenses[m.license].accept and m.license not in accepted
        }
        if pending:
            raise HTTPException(409, f"Accept the licenses first: {', '.join(sorted(pending))}.")
    engines_out: list[EngineOut] = []
    to_fetch = 0
    for engine_id in needed:
        engine = services.engines.get(engine_id)
        if not isinstance(engine, ComfyEngine | SdcppEngine | LlamaEngine):
            continue
        if not engine.installed and not engine.fake:  # the demo's stand-ins fetch nothing
            to_fetch += engine.state().install_bytes or 0
        engines_out.append(await start_engine_install(services, engine))
    installs = []
    for model_id, variant_id in chosen.items():
        try:
            out = await services.model_library.start(model_id, variant_id, body.accept_licenses)
        except LibraryError as exc:
            raise _library_error(exc) from None
        installs.append(out)
        to_fetch += max(0, out.bytes_total - out.bytes_done) if out.status != "installed" else 0
    return SetupApplied(installs=installs, engines=engines_out, bytes=to_fetch)


# ------------------------------------------------------------ the library (M3.4)


def _library_error(exc: LibraryError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


@router.get("/local-models")
async def local_models(services: ServicesDep) -> list[LibraryModel]:
    """Every local model: its variants rated for this machine, its installs,
    and whether its license is accepted."""
    return await asyncio.to_thread(services.model_library.models)


@router.get("/local-models/installs")
async def model_installs(services: ServicesDep) -> list[InstallOut]:
    return await asyncio.to_thread(services.model_library.installs)


class InstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Accept the model's license (for licenses that limit use).
    accept_license: bool = False


@router.post(
    "/local-models/{model_id}/variants/{variant_id}/install",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        404: {},
        409: {"description": "License or connection"},
        507: {"description": "Disk"},
    },
)
async def install_model(
    model_id: str, variant_id: str, body: InstallRequest, services: ServicesDep
) -> InstallOut:
    """Download a variant (from Hugging Face, through the outbound policy):
    queued on the download lane after the license and disk checks."""
    try:
        return await services.model_library.start(model_id, variant_id, body.accept_license)
    except LibraryError as exc:
        raise _library_error(exc) from None


@router.post("/local-models/installs/{install_id}/pause", responses={404: {}, 409: {}})
async def pause_install(install_id: str, services: ServicesDep) -> InstallOut:
    try:
        return await services.model_library.pause(install_id)
    except LibraryError as exc:
        raise _library_error(exc) from None


@router.post("/local-models/installs/{install_id}/resume", responses={404: {}, 409: {}, 507: {}})
async def resume_install(install_id: str, services: ServicesDep) -> InstallOut:
    """Continue from the finished byte ranges."""
    try:
        return await services.model_library.resume(install_id)
    except LibraryError as exc:
        raise _library_error(exc) from None


@router.post("/local-models/installs/{install_id}/verify", responses={404: {}, 409: {}})
async def verify_install(install_id: str, services: ServicesDep) -> InstallOut:
    """Check every file against its SHA-256 again."""
    try:
        return await services.model_library.verify(install_id)
    except LibraryError as exc:
        raise _library_error(exc) from None


@router.delete(
    "/local-models/installs/{install_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {}},
)
async def remove_install(install_id: str, services: ServicesDep) -> None:
    """Remove a variant; files another variant uses stay."""
    try:
        await services.model_library.remove(install_id)
    except LibraryError as exc:
        raise _library_error(exc) from None
