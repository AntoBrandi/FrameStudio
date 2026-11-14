"""Setup: preflight, recommendations and the local models (M3.2)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Query

from framestudio.api.deps import ServicesDep
from framestudio.hardware import Tier, with_tier
from framestudio.local_models import local_catalog
from framestudio.local_models.preflight import Preflight, preflight
from framestudio.local_models.recommend import (
    ModelChoice,
    Recommendation,
    all_models,
    recommend,
)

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


@router.get("/local-models")
async def local_models(services: ServicesDep) -> list[ModelChoice]:
    """Every local model, its variants rated for this machine."""
    profile = await asyncio.to_thread(services.hardware.profile)
    return await asyncio.to_thread(all_models, local_catalog(), profile)
