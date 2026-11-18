"""llama.cpp builds and where it runs (plan step M6.7, offline Director).

llama.cpp publishes prebuilt binaries for every commit; one is pinned here
(``b12360``, the commit tagged v1.0.0) with each archive's size and SHA-256
(GitHub's asset digest), so an install fetches exactly what was tested.

Where the model runs follows the plan: on small tiers (CPU-only machines and
GPUs of 8 GB or less, 8 GB Macs) on the CPU, so the GPU stays free for image
and video models; on larger tiers on the GPU (Vulkan on Linux and Windows,
which drives NVIDIA, AMD and Intel cards alike; Metal on Apple Silicon). The
build follows the placement: the CPU build for the CPU, the Vulkan or macOS
build for the GPU.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from framestudio.hardware import HardwareProfile

REPO = "ggml-org/llama.cpp"
RELEASE = "b12360"
COMMIT = "2d8a32502909ca065c41c4cf5f2fb1c427c047fc"
Backend = Literal["cpu", "vulkan", "metal"]
Placement = Literal["cpu", "gpu"]
BACKEND_NAMES = {"cpu": "CPU", "vulkan": "Vulkan", "metal": "Metal"}
#: Tiers where the language model stays on the CPU (the GPU is for pictures).
CPU_TIERS = frozenset({"cpu", "6gb", "8gb", "apple-8gb"})
#: Context window: the Director's instructions and tools (about 9k tokens)
#: plus a conversation; llama-server keeps the shared prefix cached.
CONTEXT = 16384


@dataclass(frozen=True)
class Build:
    os: Literal["linux", "windows", "macos"]
    arch: Literal["x86_64", "arm64"]
    backend: Backend
    asset: str
    bytes: int
    sha256: str
    #: Unpacked size (measured for the Linux CPU build, estimated otherwise).
    unpacked: int

    @property
    def url(self) -> str:
        return f"https://github.com/{REPO}/releases/download/{RELEASE}/{self.asset}"


BUILDS: tuple[Build, ...] = (
    Build("linux", "x86_64", "cpu", "llama-b12360-bin-ubuntu-x64.tar.gz",
          23_310_281, "b60dc211e4ba206bb04bbc9eb06294364c43d0aab8fc308c44a361477466ba4c",
          58_730_510),
    Build("linux", "x86_64", "vulkan", "llama-b12360-bin-ubuntu-vulkan-x64.tar.gz",
          36_152_335, "2133682fba36e101ec1059ee646287bd1768916d3d0479fa4d6135f40f02e309",
          92_000_000),
    Build("linux", "arm64", "cpu", "llama-b12360-bin-ubuntu-arm64.tar.gz",
          18_949_522, "a8e2783d74e3e77c4f5e31fbe88e6365c98dffbeb203a1031737121764b62a2a",
          48_000_000),
    Build("windows", "x86_64", "cpu", "llama-b12360-bin-win-cpu-x64.zip",
          25_097_627, "eae1726047e0eaa707b1302929d196c999b96c2f243b21aea6e93bcebacc4e17",
          63_000_000),
    Build("windows", "x86_64", "vulkan", "llama-b12360-bin-win-vulkan-x64.zip",
          38_090_978, "42a6f9df608b99c1c83fcaf77284a516e3f167b32a4690f4e4e364c377547055",
          96_000_000),
    Build("macos", "arm64", "metal", "llama-b12360-bin-macos-arm64.tar.gz",
          16_908_185, "e815561e9621c606388d4538101d56fcf317cdec6ce8f2bbd1bf14f0df29925e",
          43_000_000),
)  # fmt: skip


def _arch(profile: HardwareProfile) -> str:
    arch = profile.arch.lower()
    if arch in ("arm64", "aarch64"):
        return "arm64"
    if arch in ("x86_64", "amd64", "x64", ""):
        return "x86_64"
    return arch


def placement(profile: HardwareProfile) -> Placement:
    """CPU on small tiers (the GPU stays free); the GPU where there is room."""
    if profile.gpu is None or profile.accelerator == "cpu" or profile.tier in CPU_TIERS:
        return "cpu"
    return "gpu"


@dataclass(frozen=True)
class InstallPlan:
    build: Build | None
    placement: Placement
    note: str | None

    @property
    def estimated_bytes(self) -> int:
        return self.build.unpacked if self.build else 0

    def describe(self) -> str:
        if self.build is None:
            return f"llama.cpp {RELEASE}: no prebuilt build for this machine"
        size = self.build.bytes / 1e6
        where = "on the GPU" if self.placement == "gpu" else "on the CPU"
        return (
            f"llama.cpp {RELEASE} · {BACKEND_NAMES[self.build.backend]} build "
            f"({size:.0f} MB download), runs {where}"
        )


def install_plan(profile: HardwareProfile) -> InstallPlan:
    where = placement(profile)
    arch = _arch(profile)
    if profile.os == "macos":
        backend: Backend = "metal"
    else:
        backend = "vulkan" if where == "gpu" else "cpu"
    build = next(
        (b for b in BUILDS if (b.os, b.arch, b.backend) == (profile.os, arch, backend)), None
    )
    if build is None and backend == "vulkan":  # no Vulkan build for this OS and arch
        build = next(
            (b for b in BUILDS if (b.os, b.arch, b.backend) == (profile.os, arch, "cpu")), None
        )
        where = "cpu"
    if build is None:
        return InstallPlan(
            None,
            where,
            f"llama.cpp publishes no build for {profile.os} on {arch}; the Director can use "
            "a hosted model instead.",
        )
    if where == "cpu" and profile.gpu is not None and profile.accelerator != "cpu":
        note = (
            "The language model runs on the CPU here, so the GPU stays free for pictures and "
            "clips; replies are slower than on a hosted model."
        )
    elif where == "cpu":
        note = "Runs on the CPU; replies are slower than on a hosted model."
    else:
        note = None
    return InstallPlan(build, where, note)


@dataclass(frozen=True)
class EnginePaths:
    root: Path

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def manifest(self) -> Path:
        return self.root / "install.json"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def server(self, windows: bool) -> Path:
        return self.bin / ("llama-server.exe" if windows else "llama-server")


def threads(logical: int | None = None) -> int:
    """Worker threads: the physical cores (about half the logical ones),
    leaving one for the app."""
    logical = logical or os.cpu_count() or 4
    return max(1, logical // 2 - (1 if logical >= 8 else 0))


def server_args(
    profile: HardwareProfile,
    where: Placement,
    *,
    port: int,
    model: Path,
    mmproj: Path | None,
    alias: str,
) -> list[str]:
    """llama-server's command line: 127.0.0.1 only, one model with its vision
    projector, the model's own chat template (``--jinja``: tool calls), one
    conversation at a time, every layer on the GPU or none."""
    args = [
        "--host", "127.0.0.1",
        "--port", str(port),
        "-m", str(model),
        "--alias", alias,
        "--jinja",
        "-c", str(CONTEXT),
        "-np", "1",
        "-ngl", "99" if where == "gpu" else "0",
        "--no-webui",
    ]  # fmt: skip
    if mmproj is not None:
        args += ["--mmproj", str(mmproj)]
        if where == "cpu":
            args.append("--no-mmproj-offload")
    if where == "cpu":
        args += ["-t", str(threads())]
    return args
