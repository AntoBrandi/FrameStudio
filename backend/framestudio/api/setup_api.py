"""Setup: preflight, recommendations and the local models (M3.2)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from framestudio.api.deps import ServicesDep
from framestudio.hardware import Tier, with_tier
from framestudio.local_models import local_catalog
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
    return await asyncio.to_thread(recommend, local_catalog(), profile)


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
