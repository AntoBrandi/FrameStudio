"""The machine FrameStudio runs on, and the tier it falls in (plan step M3.1).

A hardware profile says which accelerator the local engines can use (CUDA,
ROCm, Apple's Metal, Vulkan, or only the CPU), the GPU's name, memory, compute
capability and FP8 support, the driver, RAM, free disk, the OS and whether it
is WSL. The tier condenses that into what model variants are curated for
(plan decision D2: hardware support is data, never a code path):

- ``cpu`` and ``6gb`` … ``32gb+`` by dedicated GPU memory (CUDA, ROCm, Vulkan);
- ``apple-8gb`` … ``apple-64gb+`` by unified memory on Apple Silicon.

Tags add the accelerator family where it matters to a variant: ``rocm``,
``vulkan`` or ``apple-unified`` (CUDA is the default and has no tag).

Detection lives in ``hardware.detect``; ``FRAMESTUDIO_FAKE_HW`` replaces it
with a simulated profile from ``simulated.yaml`` (tests, support), and the
``hardware_tier`` setting overrides the tier by hand.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

Accelerator = Literal["cuda", "rocm", "mps", "vulkan", "cpu"]
Vendor = Literal["nvidia", "amd", "intel", "apple", "other"]
Tier = Literal[
    "cpu",
    "6gb",
    "8gb",
    "12gb",
    "16gb",
    "24gb",
    "32gb+",
    "apple-8gb",
    "apple-16gb",
    "apple-24gb",
    "apple-32gb",
    "apple-48gb",
    "apple-64gb+",
]
TIERS: tuple[Tier, ...] = (
    "cpu", "6gb", "8gb", "12gb", "16gb", "24gb", "32gb+",
    "apple-8gb", "apple-16gb", "apple-24gb", "apple-32gb", "apple-48gb", "apple-64gb+",
)  # fmt: skip

#: Lower bounds of the GPU tiers in GB of dedicated memory. Cards report a
#: little less than their nominal size (a "6 GB" laptop part shows 6144 MiB,
#: some drivers less), so each bound sits below the nominal size; a 10 GB
#: card lands in 8gb and an 11 GB one in 12gb's company only from 11 GB up.
GPU_TIERS: tuple[tuple[float, Tier], ...] = (
    (30.0, "32gb+"),
    (22.0, "24gb"),
    (15.0, "16gb"),
    (11.0, "12gb"),
    (7.5, "8gb"),
    (5.5, "6gb"),
)
#: Apple Silicon by unified memory (GB). Metal may use roughly two thirds to
#: three quarters of it, which the variants' requirements account for.
APPLE_TIERS: tuple[tuple[float, Tier], ...] = (
    (60.0, "apple-64gb+"),
    (44.0, "apple-48gb"),
    (30.0, "apple-32gb"),
    (22.0, "apple-24gb"),
    (14.0, "apple-16gb"),
    (0.0, "apple-8gb"),
)

#: The oldest NVIDIA drivers that run CUDA 12.x builds (minor-version
#: compatibility), compared as full versions: a Windows 527.x driver is not
#: enough. From VoiceStudio's setup checks.
MIN_NVIDIA_DRIVER = {"linux": (525, 60, 13), "windows": (528, 33)}


# Responses always carry every field, so the schema marks them required.
_ALWAYS = ConfigDict(json_schema_serialization_defaults_required=True)


class GPU(BaseModel):
    model_config = _ALWAYS

    vendor: Vendor
    name: str
    #: Dedicated memory in GB (0 for integrated GPUs and Apple Silicon).
    vram_gb: float = 0.0
    #: NVIDIA compute capability, such as "8.6".
    compute_capability: str | None = None
    #: Hardware FP8 (NVIDIA Ada, Hopper and newer: compute capability 8.9 and up).
    fp8: bool = False
    driver: str | None = None
    #: A dedicated card rather than an integrated GPU.
    discrete: bool = True


class HardwareProfile(BaseModel):
    model_config = _ALWAYS

    accelerator: Accelerator
    #: The GPU the local engines use, if any.
    gpu: GPU | None = None
    #: Every GPU found, the one used first.
    gpus: list[GPU] = Field(default_factory=list)
    #: Memory available to models on the GPU (unified memory on Apple Silicon).
    vram_gb: float = 0.0
    unified_memory: bool = False
    ram_gb: float
    #: Free space on the drive that holds the data folder (models go there).
    disk_free_gb: float
    os: Literal["linux", "windows", "macos", "other"]
    os_version: str = ""
    arch: str = ""
    #: The processor's name, for CPU-only hardware reports (M3.8).
    cpu: str = ""
    wsl: bool = False
    #: NVIDIA: whether the driver can run CUDA 12 builds (None when unknown).
    driver_ok: bool | None = None
    #: Things worth knowing, in plain words (an old driver, an unused GPU, …).
    notes: list[str] = Field(default_factory=list)
    #: The tier from the hardware, and the one in use (the setting may override it).
    detected_tier: Tier
    tier: Tier
    tier_overridden: bool = False
    tags: list[str]
    #: "detected" on a real machine; the profile's name when simulated.
    source: str = "detected"


def gpu_tier(vram_gb: float) -> Tier:
    for floor, tier in GPU_TIERS:
        if vram_gb >= floor:
            return tier
    return "cpu"


def apple_tier(unified_gb: float) -> Tier:
    return next(tier for floor, tier in APPLE_TIERS if unified_gb >= floor)


def tier_for(accelerator: Accelerator, vram_gb: float, unified: bool) -> Tier:
    if accelerator == "cpu":
        return "cpu"
    if unified:
        return apple_tier(vram_gb)
    return gpu_tier(vram_gb)


def tags_for(tier: Tier, accelerator: Accelerator) -> list[str]:
    tags: list[str] = [tier]
    if tier == "cpu":
        return tags
    if tier.startswith("apple-"):
        tags.append("apple-unified")
    elif accelerator in ("rocm", "vulkan"):
        tags.append(accelerator)
    return tags


def driver_ok(driver: str | None, os: str) -> bool | None:
    """Whether an NVIDIA driver meets the CUDA 12 floor; None when the version
    is missing or not a dotted number ("N/A"), so a working GPU is not failed
    on missing metadata."""
    parts = (driver or "").strip().split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    floor = MIN_NVIDIA_DRIVER["windows" if os == "windows" else "linux"]
    return tuple(int(p) for p in parts) >= floor


def fp8_capable(compute_capability: str | None) -> bool:
    """Hardware FP8 tensor cores: Ada (8.9), Hopper (9.0), Blackwell (10.x, 12.x)."""
    try:
        major, _, minor = (compute_capability or "").partition(".")
        return (int(major), int(minor or 0)) >= (8, 9)
    except ValueError:
        return False


def with_tier(profile: HardwareProfile, override: str | None) -> HardwareProfile:
    """The profile with the tier in use: the detected one, or ``override``."""
    tier: Tier = override if override in TIERS else profile.detected_tier  # type: ignore[assignment]
    accelerator: Accelerator = profile.accelerator
    return profile.model_copy(
        update={
            "tier": tier,
            "tier_overridden": tier != profile.detected_tier,
            "tags": tags_for(tier, accelerator),
        }
    )


def finish(profile: HardwareProfile) -> HardwareProfile:
    """Fill in the derived fields: tier, tags, driver check, notes."""
    detected = tier_for(profile.accelerator, profile.vram_gb, profile.unified_memory)
    notes = list(profile.notes)
    ok = profile.driver_ok
    if profile.gpu and profile.gpu.vendor == "nvidia" and ok is None:
        ok = driver_ok(profile.gpu.driver, profile.os)
    if ok is False and profile.gpu is not None:
        floor = ".".join(
            map(str, MIN_NVIDIA_DRIVER["windows" if profile.os == "windows" else "linux"])
        )
        notes.append(
            f"The NVIDIA driver {profile.gpu.driver} is older than {floor}; "
            "local models need a newer driver to run on the GPU."
        )
    if profile.accelerator != "cpu" and detected == "cpu" and profile.gpu is not None:
        notes.append(
            f"{profile.gpu.name} has {profile.vram_gb:g} GB, less than the 6 GB local image models "
            "need; they would run on the CPU, so hosted models are suggested instead."
        )
    return profile.model_copy(
        update={
            "detected_tier": detected,
            "tier": detected,
            "tier_overridden": False,
            "tags": tags_for(detected, profile.accelerator),
            "driver_ok": ok,
            "notes": list(dict.fromkeys(notes)),
        }
    )


SIMULATED = Path(__file__).with_name("simulated.yaml")


@cache
def simulated_profiles() -> dict[str, HardwareProfile]:
    """The simulated machines (``FRAMESTUDIO_FAKE_HW``), by name, finished.
    Each entry's ``expect`` (the tier it is meant to land in) is for tests."""
    raw = yaml.safe_load(SIMULATED.read_text(encoding="utf-8"))
    out: dict[str, HardwareProfile] = {}
    for name, entry in raw["profiles"].items():
        entry = {k: v for k, v in entry.items() if k != "expect"}
        gpus = [
            GPU(**{"fp8": fp8_capable(g.get("compute_capability")), **g})
            for g in entry.pop("gpus", [])
        ]
        used = gpus[0] if gpus and entry.get("accelerator") != "cpu" else None
        if entry.get("unified_memory"):
            entry.setdefault("vram_gb", entry["ram_gb"])
        else:
            entry.setdefault("vram_gb", used.vram_gb if used else 0.0)
        profile = HardwareProfile(
            gpu=used, gpus=gpus, detected_tier="cpu", tier="cpu", tags=["cpu"], source=name, **entry
        )
        out[name] = finish(profile)
    return out
