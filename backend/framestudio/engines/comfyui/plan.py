"""What ComfyUI is installed and started with (plan step M3.3).

Pinned: ComfyUI at a release commit, its custom nodes at commits, Python and
PyTorch versions, chosen per machine from the hardware profile (decision D2:
data, not code paths). The choice of PyTorch build follows ComfyUI's own
guidance for v0.45.0 and NVIDIA's driver table (checked 2026-11-14):

- NVIDIA RTX 20-series and newer (compute 7.5+) with a driver of the R580
  branch or newer: CUDA 13.0 (ComfyUI: "cu130 or above is required on Nvidia
  20 series and above");
- the same with a CUDA 12 driver (525 to 579): CUDA 12.8, whose last PyTorch
  is 2.11 (still 2.8+, so Dynamic VRAM works);
- older NVIDIA (10-series and before): CUDA 12.6;
- AMD on Linux: ROCm 7.2; Apple Silicon: PyPI's build (Metal); everything
  else (CPU-only, Vulkan cards): the CPU build, for small tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from framestudio.hardware import HardwareProfile

COMFYUI = {
    "repo": "Comfy-Org/ComfyUI",
    "version": "v0.45.0",
    "commit": "989d93d0d968e704c589ce0146bb18c77f6b50cc",
}
#: Custom nodes, pinned. ComfyUI-GGUF loads the GGUF variants (the M3.6
#: benchmark decides whether they stay).
CUSTOM_NODES = [
    {
        "name": "ComfyUI-GGUF",
        "repo": "city96/ComfyUI-GGUF",
        "commit": "6ea2651e7df66d7585f6ffee804b20e92fb38b8a",
    },
]
PYTHON = "3.13"
TORCH_INDEX = "https://download.pytorch.org/whl"
PYPI = "https://pypi.org/simple"


@dataclass(frozen=True)
class TorchChoice:
    label: str
    #: A PyTorch index (None: PyPI).
    index: str | None
    packages: tuple[str, ...]
    #: Estimated size of the whole environment on disk (PyTorch and its GPU
    #: libraries dominate), for the disk check and the person's consent.
    #: Measured on 15 Nov 2026 (whole install, with ComfyUI's requirements):
    #: cu130 7.1 GB, cpu 2.4 GB; the others are estimates until measured.
    env_bytes: int


GIB = 1024**3

TORCH: dict[str, TorchChoice] = {
    "cu130": TorchChoice(
        "PyTorch 2.14.1 for CUDA 13.0",
        f"{TORCH_INDEX}/cu130",
        ("torch==2.14.1+cu130", "torchvision==0.29.1+cu130"),
        int(5.5 * GIB),
    ),
    "cu128": TorchChoice(
        "PyTorch 2.11.0 for CUDA 12.8",
        f"{TORCH_INDEX}/cu128",
        ("torch==2.11.0+cu128", "torchvision==0.26.0+cu128"),
        int(5.5 * GIB),
    ),
    "cu126": TorchChoice(
        "PyTorch 2.14.1 for CUDA 12.6",
        f"{TORCH_INDEX}/cu126",
        ("torch==2.14.1+cu126", "torchvision==0.29.1+cu126"),
        int(6 * GIB),
    ),
    "rocm7.2": TorchChoice(
        "PyTorch 2.14.1 for ROCm 7.2",
        f"{TORCH_INDEX}/rocm7.2",
        ("torch==2.14.1+rocm7.2", "torchvision==0.29.1+rocm7.2"),
        int(12 * GIB),
    ),
    "mps": TorchChoice(
        "PyTorch 2.14.1 for Apple Metal", None, ("torch==2.14.1", "torchvision==0.29.1"), 2 * GIB
    ),
    "cpu": TorchChoice(
        "PyTorch 2.14.1 for the CPU",
        f"{TORCH_INDEX}/cpu",
        ("torch==2.14.1+cpu", "torchvision==0.29.1+cpu"),
        int(1 * GIB),
    ),
}
#: ComfyUI's own requirements and the custom nodes' (frontend, transformers…).
REQUIREMENTS_BYTES = int(1.5 * GIB)


def driver_major(driver: str | None) -> int | None:
    head = (driver or "").split(".")[0]
    return int(head) if head.isdigit() else None


def _capability(value: str | None) -> tuple[int, int]:
    major, _, minor = (value or "0.0").partition(".")
    try:
        return int(major), int(minor or 0)
    except ValueError:
        return 0, 0


def torch_choice(profile: HardwareProfile) -> tuple[str, str | None]:
    """The PyTorch build for this machine, and why a better one is not used
    (None when nothing holds it back)."""
    accelerator = profile.accelerator
    gpu = profile.gpu
    if accelerator == "cuda" and gpu is not None:
        major = driver_major(gpu.driver)
        if _capability(gpu.compute_capability) < (7, 5) and gpu.compute_capability:
            return "cu126", None
        if major is None or major >= 580:
            return "cu130", None
        if major >= 525:
            return "cu128", (
                f"The NVIDIA driver {gpu.driver} predates CUDA 13; PyTorch 2.11 for CUDA 12.8 "
                "is used. A driver of the 580 series or newer gets the current PyTorch."
            )
        return "cpu", f"The NVIDIA driver {gpu.driver} is too old for the GPU; update it."
    if accelerator == "rocm":
        return "rocm7.2", None
    if accelerator == "mps":
        return "mps", None
    return "cpu", None


def tarball_url(repo: str, commit: str) -> str:
    return f"https://codeload.github.com/{repo}/tar.gz/{commit}"


@dataclass(frozen=True)
class InstallPlan:
    torch_key: str
    torch: TorchChoice
    note: str | None
    python: str = PYTHON
    comfyui: dict[str, str] = field(default_factory=lambda: dict(COMFYUI))
    nodes: list[dict[str, str]] = field(default_factory=lambda: [dict(n) for n in CUSTOM_NODES])

    @property
    def estimated_bytes(self) -> int:
        return self.torch.env_bytes + REQUIREMENTS_BYTES

    def describe(self) -> str:
        return f"ComfyUI {self.comfyui['version']} · {self.torch.label}"


def install_plan(profile: HardwareProfile) -> InstallPlan:
    key, note = torch_choice(profile)
    return InstallPlan(torch_key=key, torch=TORCH[key], note=note)


@dataclass(frozen=True)
class EnginePaths:
    root: Path

    @property
    def src(self) -> Path:
        return self.root / "src"

    @property
    def venv(self) -> Path:
        return self.root / "venv"

    @property
    def python(self) -> Path:
        windows = self.venv / "Scripts" / "python.exe"
        return windows if windows.exists() else self.venv / "bin" / "python"

    @property
    def manifest(self) -> Path:
        """What is installed (written last, so its presence means complete)."""
        return self.root / "install.json"

    @property
    def model_paths(self) -> Path:
        return self.root / "extra_model_paths.yaml"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def work(self, name: str) -> Path:
        """ComfyUI's input, output, temp and user folders."""
        return self.root / name
