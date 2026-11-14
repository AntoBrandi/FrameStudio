"""Setup's preflight (plan step M3.2): what the machine can and cannot do,
in plain words, with what to do about it. No network check: FrameStudio
calls nothing until a provider or a download is chosen (local-first)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict

from framestudio.hardware import MIN_NVIDIA_DRIVER, HardwareProfile
from framestudio.local_models.fit import ACCELERATOR_NAMES
from framestudio.media.tools import ffmpeg_path
from framestudio.services import Services

_ALWAYS = ConfigDict(json_schema_serialization_defaults_required=True)
#: RAM below which local models are refused, and below which they are tight.
RAM_FAIL_GB, RAM_WARN_GB = 8.0, 16.0
#: Free disk below which nothing can be downloaded, and below which little can.
DISK_FAIL_GB, DISK_WARN_GB = 10.0, 30.0


class Check(BaseModel):
    model_config = _ALWAYS

    id: Literal["system", "gpu", "driver", "ram", "disk", "ffmpeg", "data"]
    label: str
    status: Literal["pass", "warn", "fail"]
    detail: str
    fix: str | None = None


class Preflight(BaseModel):
    model_config = _ALWAYS

    profile: HardwareProfile
    checks: list[Check]
    #: Nothing failed (warnings allowed).
    ok: bool


def _gpu(profile: HardwareProfile) -> Check:
    gpu = profile.gpu
    if gpu is None or profile.detected_tier == "cpu":
        detail = (
            f"{gpu.name} has {profile.vram_gb:g} GB, too little for local image models"
            if gpu
            else "No GPU the local models can use"
        )
        return Check(
            id="gpu",
            label="Graphics",
            status="warn",
            detail=detail,
            fix="Hosted models do the generating; small tools still run on the CPU.",
        )
    memory = (
        f"{profile.vram_gb:g} GB unified memory"
        if profile.unified_memory
        else f"{profile.vram_gb:g} GB"
    )
    return Check(
        id="gpu",
        label="Graphics",
        status="pass",
        detail=f"{gpu.name} · {ACCELERATOR_NAMES[profile.accelerator]} · {memory}",
    )


def preflight(services: Services, profile: HardwareProfile) -> Preflight:
    checks: list[Check] = []
    system = f"{profile.os_version or profile.os} ({profile.arch})"
    checks.append(
        Check(
            id="system",
            label="System",
            status="pass",
            detail=system + (" under WSL" if profile.wsl else ""),
        )
    )
    checks.append(_gpu(profile))
    if profile.gpu is not None and profile.gpu.vendor == "nvidia":
        floor = ".".join(
            map(str, MIN_NVIDIA_DRIVER["windows" if profile.os == "windows" else "linux"])
        )
        old = profile.driver_ok is False
        checks.append(
            Check(
                id="driver",
                label="NVIDIA driver",
                status="fail" if old else "pass",
                detail=f"{profile.gpu.driver or 'unknown'}"
                + (f", older than {floor}" if old else ""),
                fix=f"Update the NVIDIA driver to {floor} or newer to use the GPU."
                if old
                else None,
            )
        )
    ram = profile.ram_gb
    checks.append(
        Check(
            id="ram",
            label="Memory",
            status="fail" if ram < RAM_FAIL_GB else "warn" if ram < RAM_WARN_GB else "pass",
            detail=f"{ram:g} GB",
            fix=(
                f"Local models need {RAM_WARN_GB:g} GB or more (32 GB for local video); "
                "hosted models work with any amount."
                if ram < RAM_WARN_GB
                else None
            ),
        )
    )
    free = profile.disk_free_gb
    checks.append(
        Check(
            id="disk",
            label="Disk",
            status="fail" if free < DISK_FAIL_GB else "warn" if free < DISK_WARN_GB else "pass",
            detail=f"{free:g} GB free in {services.paths.root}",
            fix=(
                "Local models take 10 to 100 GB; free some space, or keep to hosted models."
                if free < DISK_WARN_GB
                else None
            ),
        )
    )
    has_ffmpeg = ffmpeg_path() is not None
    checks.append(
        Check(
            id="ffmpeg",
            label="ffmpeg",
            status="pass" if has_ffmpeg else "warn",
            detail="Found" if has_ffmpeg else "Not found",
            fix=None if has_ffmpeg else "Install ffmpeg for video, previews and grading.",
        )
    )
    probe = services.paths.root / f".write-check-{uuid.uuid4().hex}"
    try:
        probe.write_text("ok")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    checks.append(
        Check(
            id="data",
            label="Data folder",
            status="pass" if writable else "fail",
            detail=str(services.paths.root),
            fix=None if writable else "Choose a data folder FrameStudio can write to.",
        )
    )
    return Preflight(profile=profile, checks=checks, ok=all(c.status != "fail" for c in checks))
