"""This machine's hardware profile and tier (M3.1)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel

from framestudio.api.deps import ServicesDep
from framestudio.hardware import TIERS, HardwareProfile, Tier

router = APIRouter(prefix="/api", tags=["hardware"])


class HardwareReport(BaseModel):
    profile: HardwareProfile
    #: Every tier, for the manual override (setting ``hardware_tier``).
    tiers: list[Tier]
    #: Whether the profile is simulated (``FRAMESTUDIO_FAKE_HW``).
    simulated: bool


@router.get("/hardware")
async def hardware(services: ServicesDep, refresh: bool = False) -> HardwareReport:
    """The machine as the local models see it: accelerator, GPU, memory, disk,
    OS and the tier variants are chosen for. ``refresh`` reads it again."""
    profile = await asyncio.to_thread(services.hardware.profile, refresh)
    return HardwareReport(profile=profile, tiers=list(TIERS), simulated=services.hardware.simulated)
