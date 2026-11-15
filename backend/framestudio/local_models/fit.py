"""How a variant suits a machine (plan step M3.2).

- ``fits``: everything on the GPU (or a tool that runs well on the CPU);
- ``offload``: above the minimum GPU memory, with enough RAM for the rest
  (on NVIDIA, ComfyUI's Dynamic VRAM streams weights in per layer);
- ``experimental``: should work but slowly or unverified: heavy offload,
  an accelerator nobody has verified it on, a Mac using nearly all its memory,
  or a slow CPU path;
- ``wont_fit``: with the reason, in plain words.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from framestudio.hardware import HardwareProfile
from framestudio.local_models import (
    ENGINE_ACCELERATORS,
    ENGINE_PREFERENCE,
    Engine,
    LocalCatalog,
    Variant,
)

Rating = Literal["fits", "offload", "experimental", "wont_fit"]
#: Better first.
RANK: dict[str, int] = {"fits": 0, "offload": 1, "experimental": 2, "wont_fit": 3}
#: The share of unified memory Metal gives a model on Apple Silicon (macOS
#: keeps the rest for itself and other apps).
APPLE_GPU_SHARE = 0.7
ACCELERATOR_NAMES = {
    "cuda": "NVIDIA CUDA",
    "rocm": "ROCm",
    "mps": "Apple Metal",
    "vulkan": "Vulkan",
    "cpu": "the CPU",
}


class Fit(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    rating: Rating
    #: The engine that would run it here (None when nothing can).
    engine: Engine | None
    #: Runs on the CPU rather than the GPU.
    on_cpu: bool = False
    reason: str


def _gb(value: float) -> str:
    return f"{value:g} GB"


def _engine_for(variant: Variant, accelerator: str) -> Engine | None:
    """The engine that runs ``variant`` on ``accelerator``, by ENGINE_PREFERENCE."""
    order = ENGINE_PREFERENCE.get(accelerator, ())
    ranked = sorted(variant.engines, key=lambda e: order.index(e) if e in order else len(order))
    return next((e for e in ranked if accelerator in ENGINE_ACCELERATORS[e]), None)


def engine_here(variant: Variant, profile: HardwareProfile) -> Engine | None:
    """The engine this machine would run ``variant`` with (None: none can)."""
    return rate(variant, profile).engine


def _on_cpu(variant: Variant, profile: HardwareProfile, why: str) -> Fit:
    engine = _engine_for(variant, "cpu")
    if variant.cpu == "no" or engine is None:
        return Fit(rating="wont_fit", engine=None, reason=why)
    if profile.ram_gb < variant.ram_gb:
        return Fit(
            rating="wont_fit",
            engine=None,
            reason=f"Needs {_gb(variant.ram_gb)} of RAM; this machine has {_gb(profile.ram_gb)}.",
        )
    if variant.cpu == "yes":
        return Fit(rating="fits", engine=engine, on_cpu=True, reason="Runs on the CPU.")
    slow = "Runs on the CPU, slowly (minutes per picture)."
    if profile.accelerator != "cpu":  # say why the GPU is not used
        slow = f"{why} Meanwhile it runs on the CPU, slowly (minutes per picture)."
    return Fit(rating="experimental", engine=engine, on_cpu=True, reason=slow)


def _compute(value: str | None) -> tuple[int, int] | None:
    major, _, minor = (value or "").partition(".")
    if not major.isdigit():
        return None
    return int(major), int(minor) if minor.isdigit() else 0


def rate(variant: Variant, profile: HardwareProfile) -> Fit:
    """How ``variant`` suits ``profile`` (see the module notes)."""
    accelerator = profile.accelerator
    if accelerator == "cpu":
        return _on_cpu(variant, profile, "Needs a GPU.")
    if accelerator == "cuda" and profile.driver_ok is False:
        return _on_cpu(variant, profile, "The NVIDIA driver is too old; update it to use the GPU.")
    if accelerator == "cuda" and variant.min_compute and profile.gpu is not None:
        have = _compute(profile.gpu.compute_capability)
        if have is not None and have < _compute(variant.min_compute):  # type: ignore[operator]
            return _on_cpu(
                variant,
                profile,
                f"Needs an NVIDIA GPU of compute {variant.min_compute} or newer "
                f"(RTX 20-series and up); this one is {profile.gpu.compute_capability}.",
            )
    engine = _engine_for(variant, accelerator) if accelerator in variant.accelerators else None
    if engine is None:
        return _on_cpu(
            variant, profile, f"No engine runs it on {ACCELERATOR_NAMES[accelerator]} yet."
        )

    fit = _on_gpu(variant, profile, engine)
    if fit.rating in ("fits", "offload") and accelerator in variant.experimental_on:
        fit = Fit(
            rating="experimental",
            engine=engine,
            reason=f"Not verified on {ACCELERATOR_NAMES[accelerator]} yet.",
        )
    if fit.rating in ("experimental", "wont_fit") and variant.cpu == "yes":
        return _on_cpu(variant, profile, fit.reason)
    return fit


def _on_gpu(variant: Variant, profile: HardwareProfile, engine: Engine) -> Fit:
    if profile.unified_memory:
        usable = round(profile.vram_gb * APPLE_GPU_SHARE, 1)
        if profile.vram_gb < variant.ram_gb:
            return Fit(
                rating="wont_fit",
                engine=None,
                reason=(
                    f"Needs {_gb(variant.ram_gb)} of memory; this Mac has {_gb(profile.vram_gb)}."
                ),
            )
        if usable >= variant.vram_gb:
            return Fit(rating="fits", engine=engine, reason="Fits in memory.")
        if profile.vram_gb >= variant.vram_gb:
            return Fit(
                rating="experimental",
                engine=engine,
                reason=f"Needs {_gb(variant.vram_gb)}, nearly all of this Mac's memory.",
            )
        return Fit(
            rating="wont_fit",
            engine=None,
            reason=(
                f"Needs {_gb(variant.vram_gb)} for the GPU; "
                f"this Mac can give it about {_gb(usable)}."
            ),
        )

    vram, ram = profile.vram_gb, profile.ram_gb
    if ram < variant.ram_gb:
        return Fit(
            rating="wont_fit",
            engine=None,
            reason=f"Needs {_gb(variant.ram_gb)} of RAM; this machine has {_gb(ram)}.",
        )
    if vram >= variant.vram_gb:
        return Fit(rating="fits", engine=engine, reason="Fits in GPU memory.")
    if vram >= variant.vram_min_gb and ram >= variant.offload_ram:
        return Fit(
            rating="offload",
            engine=engine,
            reason=f"Part of it waits in RAM (needs {_gb(variant.offload_ram)}); a little slower.",
        )
    experimental = variant.experimental_vram_gb
    if experimental is not None and vram >= experimental and ram >= variant.offload_ram:
        return Fit(
            rating="experimental",
            engine=engine,
            reason=(
                "Most of it waits in RAM; slow, and may run out of memory "
                f"below {_gb(variant.vram_min_gb)}."
            ),
        )
    if experimental is not None and vram >= experimental:  # RAM is what is missing
        return Fit(
            rating="wont_fit",
            engine=None,
            reason=(
                f"Needs {_gb(variant.offload_ram)} of RAM to run with {_gb(vram)} of GPU "
                f"memory; this machine has {_gb(ram)}."
            ),
        )
    if vram < variant.vram_min_gb:
        return Fit(
            rating="wont_fit",
            engine=None,
            reason=(
                f"Needs at least {_gb(variant.vram_min_gb)} of GPU memory; "
                f"this GPU has {_gb(vram)}."
            ),
        )
    return Fit(
        rating="wont_fit",
        engine=None,
        reason=f"Needs {_gb(variant.offload_ram)} of RAM to offload; this machine has {_gb(ram)}.",
    )


def rated_profile(profile: HardwareProfile, catalog: LocalCatalog) -> HardwareProfile:
    """The profile ratings use. With the tier set by hand, the GPU memory (and,
    for Apple tiers, the memory) is that tier's weakest machine: the person
    says the reading is wrong, or wants to see what that tier would get."""
    if not profile.tier_overridden:
        return profile
    floor = catalog.tier_floors[profile.tier]
    unified = floor.accelerator == "mps"
    if floor.accelerator in ("cpu", "mps") or profile.accelerator in ("cpu", "mps"):
        accelerator = floor.accelerator
    else:
        accelerator = profile.accelerator
    return profile.model_copy(
        update={
            "accelerator": accelerator,
            "unified_memory": unified,
            "vram_gb": floor.unified_gb if unified else floor.vram_gb,
            "ram_gb": floor.unified_gb if unified else profile.ram_gb,
            "driver_ok": profile.driver_ok if accelerator == "cuda" else None,
        }
    )
