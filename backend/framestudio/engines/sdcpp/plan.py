"""stable-diffusion.cpp builds (plan step M3.8, decision D3).

The project publishes prebuilt binaries for every commit on master; one is
pinned here with each archive's size and SHA-256 (GitHub's asset digest), so
an install fetches exactly what was tested. The build follows the machine:

- Apple Silicon: the macOS arm64 build (Metal);
- Linux and Windows on x86-64 with a GPU: the Vulkan build (it also carries
  the CPU backends, so it falls back to the CPU when no Vulkan device works);
- without a GPU: the CPU build.

CUDA builds exist for Windows only and are optional (ComfyUI is preferred on
NVIDIA); ROCm builds are not offered (ComfyUI covers ROCm). The Linux builds
are made on Ubuntu 26.04 and need its C library (glibc 2.43): on an older
Linux the plan offers nothing and says why.
"""

from __future__ import annotations

import platform
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from framestudio.hardware import HardwareProfile

REPO = "leejet/stable-diffusion.cpp"
RELEASE = "master-1104-5dcfa79"
COMMIT = "5dcfa79801213f23e27b3e83617350ebb8ea93aa"
#: The C library the Linux builds were linked against (Ubuntu 26.04).
MIN_GLIBC = (2, 43)
Backend = Literal["cpu", "vulkan", "metal"]
BACKEND_NAMES = {"cpu": "CPU", "vulkan": "Vulkan", "metal": "Metal"}


@dataclass(frozen=True)
class Build:
    os: Literal["linux", "windows", "macos"]
    arch: Literal["x86_64", "arm64"]
    backend: Backend
    asset: str
    bytes: int
    sha256: str
    #: Unpacked size (measured for Linux, about 2.5x the archive otherwise).
    unpacked: int

    @property
    def url(self) -> str:
        return f"https://github.com/{REPO}/releases/download/{RELEASE}/{self.asset}"


BUILDS: tuple[Build, ...] = (
    Build("linux", "x86_64", "cpu", "sd-master-5dcfa79-bin-Linux-Ubuntu-26.04-x86_64.zip",
          29_248_439, "4233a04e347238d2579771197c348659887dad06fdd1a586e330c28d5a4527ce",
          75_013_528),
    Build("linux", "x86_64", "vulkan",
          "sd-master-5dcfa79-bin-Linux-Ubuntu-26.04-x86_64-vulkan.zip",
          42_338_205, "b92a0759eaf524ba3b256df80d72249ce5bef68e74edf92e17fbddd541ef82d1",
          117_017_944),
    Build("windows", "x86_64", "cpu", "sd-master-5dcfa79-bin-win-cpu-x64.zip",
          18_279_511, "b5297bea319d6247e95e9a6834c190047ab0a493a29539b41f217e9cc440025a",
          46_000_000),
    Build("windows", "x86_64", "vulkan", "sd-master-5dcfa79-bin-win-vulkan-x64.zip",
          30_234_176, "7cec077a90a97ccb4b8988b6e590a470bfe84d839f4c6eccf4d8d08fd2a10771",
          76_000_000),
    Build("macos", "arm64", "metal", "sd-master-5dcfa79-bin-Darwin-macOS-26.7.2-arm64.zip",
          38_234_884, "c1d93bfc0bdcddbf3e62d41dd63597cae69ec712804993bd4ad11599bbdcdd4b",
          96_000_000),
)  # fmt: skip


def _arch(profile: HardwareProfile) -> str:
    arch = profile.arch.lower()
    if arch in ("arm64", "aarch64"):
        return "arm64"
    if arch in ("x86_64", "amd64", "x64", ""):
        return "x86_64"
    return arch


@dataclass(frozen=True)
class InstallPlan:
    build: Build | None
    note: str | None

    @property
    def estimated_bytes(self) -> int:
        return self.build.unpacked if self.build else 0

    def describe(self) -> str:
        if self.build is None:
            return f"stable-diffusion.cpp {RELEASE}: no prebuilt build for this machine"
        size = self.build.bytes / 1e6
        return (
            f"stable-diffusion.cpp {RELEASE} · {BACKEND_NAMES[self.build.backend]} build "
            f"({size:.0f} MB download)"
        )


def system_glibc() -> tuple[int, ...] | None:
    """This system's glibc version, None elsewhere (musl, macOS, Windows)."""
    name, version = platform.libc_ver()
    if name != "glibc" or not version:
        return None
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def install_plan(profile: HardwareProfile, glibc: tuple[int, ...] | None = None) -> InstallPlan:
    """The build for ``profile``, or None with the reason (``glibc``: the C
    library to check Linux builds against, this system's by default)."""
    arch = _arch(profile)
    if profile.os == "macos":
        backend: Backend = "metal"
    elif profile.accelerator == "cpu" or profile.gpu is None:
        backend = "cpu"
    else:
        backend = "vulkan"
    build = next(
        (b for b in BUILDS if (b.os, b.arch, b.backend) == (profile.os, arch, backend)), None
    )
    if build is None:
        return InstallPlan(
            None,
            f"stable-diffusion.cpp publishes no build for {profile.os} on {arch}; "
            "ComfyUI or hosted models can still be used.",
        )
    note = None
    if profile.os == "linux":
        have = glibc or system_glibc()
        if have is None or have < MIN_GLIBC:
            found = ".".join(map(str, have)) if have else "another C library"
            return InstallPlan(
                None,
                "stable-diffusion.cpp's Linux builds need glibc 2.43 (Ubuntu 26.04 or newer); "
                f"this system has {found}. ComfyUI or hosted models can still be used.",
            )
    if backend == "vulkan" and profile.accelerator == "cuda":
        note = "On NVIDIA it runs through Vulkan; ComfyUI is usually faster on this GPU."
    return InstallPlan(build, note)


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
        return self.bin / ("sd-server.exe" if windows else "sd-server")


@dataclass(frozen=True)
class VulkanDevice:
    index: int
    name: str
    #: Shares the system's memory (an integrated GPU).
    integrated: bool


_VULKAN = re.compile(r"ggml_vulkan: (\d+) = (.+?) \| uma: (\d)")


def vulkan_devices(listing: str) -> list[VulkanDevice]:
    """The Vulkan devices in ``sd-server --list-devices`` output."""
    found = []
    for line in listing.splitlines():
        match = _VULKAN.search(line)
        if match:
            name = re.sub(r" \([^)]*\)", "", match.group(2)).strip()
            found.append(VulkanDevice(int(match.group(1)), name, match.group(3) == "1"))
    return found


def server_args(
    profile: HardwareProfile,
    build: Build | None,
    *,
    port: int,
    models: Path,
    vulkan: list[VulkanDevice] | None = None,
) -> list[str]:
    """sd-server's command line for ``profile``: on 127.0.0.1 only, models
    from FrameStudio's library (the same folders ComfyUI reads). The CPU build,
    a machine without a GPU, or a Vulkan build that finds no Vulkan device runs
    everything on the CPU. When Vulkan finds only integrated GPUs, pictures are
    decoded on the CPU: on a Radeon Renoir (RADV) FLUX.2's decoder came out
    corrupted at 1024x1024 and the GPU was lost without flash attention, and on
    shared memory the CPU decodes at little cost. Otherwise sd.cpp's auto-fit
    places each part on the GPU, in RAM or on disk."""
    args = ["--listen-ip", "127.0.0.1", "--listen-port", str(port), "--model-dir", str(models)]
    if profile.accelerator == "cpu" or (build is not None and build.backend == "cpu"):
        args += ["--backend", "cpu"]
    elif build is not None and build.backend == "vulkan" and vulkan is not None:
        if not vulkan:
            args += ["--backend", "cpu"]
        elif all(device.integrated for device in vulkan):
            args += ["--backend", "vae=cpu"]
    return args
