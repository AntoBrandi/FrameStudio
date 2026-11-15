"""ComfyUI's start-up flags from the hardware profile, and what its log says
(plan step M3.3).

- NVIDIA on Windows and Linux (not WSL): ComfyUI's Dynamic VRAM, the default
  since early 2026, loads weights per layer on demand; FrameStudio leaves it
  on, keeps some headroom on small cards (the display and the OS use some
  VRAM too), adds the FP8 fast path on cards with FP8 compute, and checks at
  start-up that Dynamic VRAM really is active rather than the legacy loader.
- AMD, Apple, WSL: ComfyUI's legacy loader; on small GPUs ``--lowvram``
  (text encoders on the CPU) and a tiled VAE decode in the workflows.
- CPU only, or a GPU whose driver is too old for any CUDA build (the
  installer then chose PyTorch's CPU build): ``--cpu``.

Flag names are those of ComfyUI v0.45.0 (``comfy/cli_args.py``); the log
lines are those of its ``main.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from framestudio.engines.comfyui.plan import torch_choice
from framestudio.hardware import HardwareProfile

#: ComfyUI's line when Dynamic VRAM is on, and the one when it fell back.
DYNAMIC_ON = "DynamicVRAM support detected and enabled"
LEGACY_FALLBACK = "Falling back to legacy ModelPatcher"
#: VRAM kept free for the display and the OS on cards this small (GB).
SMALL_CARD_GB = 8
HEADROOM_GB = 0.5


@dataclass(frozen=True)
class LaunchPlan:
    args: list[str]
    #: Whether Dynamic VRAM should come up (None: not applicable).
    dynamic_expected: bool | None
    #: Decode in tiles (legacy path on small GPUs).
    tiled_vae: bool
    notes: list[str] = field(default_factory=list)


def acceleration_flags(profile: HardwareProfile) -> LaunchPlan:
    """The flags that depend on the machine (see the module notes)."""
    accelerator = profile.accelerator
    vram = profile.vram_gb
    # A small NVIDIA card (tier "cpu": tools only) still runs the tools on its GPU.
    if accelerator in ("cpu", "vulkan"):
        return LaunchPlan(["--cpu"], None, False, ["Runs on the CPU (small tools only)."])
    torch_key, why = torch_choice(profile)
    if torch_key == "cpu":
        return LaunchPlan(["--cpu"], None, False, [why or "Runs on the CPU (small tools only)."])
    if accelerator == "cuda" and not profile.wsl:
        args: list[str] = []
        if vram <= SMALL_CARD_GB:
            args += ["--vram-headroom", f"{HEADROOM_GB:g}"]
        if profile.gpu is not None and profile.gpu.fp8:
            args += ["--fast", "fp8_matrix_mult"]
        return LaunchPlan(args, True, False)
    # Legacy loader: AMD (ROCm before 7.14), Apple, WSL.
    small = (vram * 0.7 if profile.unified_memory else vram) <= 12
    args = ["--lowvram"] if small else []
    notes = ["Uses ComfyUI's whole-model offload (no Dynamic VRAM on this platform)."]
    return LaunchPlan(args, None, small, notes)


def launch_args(
    profile: HardwareProfile, *, port: int, paths_config: Path, folders: dict[str, Path]
) -> LaunchPlan:
    """Every flag: this machine's, plus where ComfyUI listens and keeps files.
    It listens on this machine only."""
    plan = acceleration_flags(profile)
    base = [
        "--listen", "127.0.0.1",
        "--port", str(port),
        "--disable-auto-launch",
        "--extra-model-paths-config", str(paths_config),
        "--output-directory", str(folders["output"]),
        "--input-directory", str(folders["input"]),
        "--temp-directory", str(folders["temp"]),
        "--user-directory", str(folders["user"]),
    ]  # fmt: skip
    return LaunchPlan([*base, *plan.args], plan.dynamic_expected, plan.tiled_vae, plan.notes)


def model_paths_yaml(models: Path) -> str:
    """ComfyUI's extra_model_paths.yaml: FrameStudio's models folder, in
    ComfyUI's own layout (M3.4 downloads into it)."""
    folders = [
        "checkpoints", "diffusion_models", "text_encoders", "vae", "loras", "upscale_models",
        "latent_upscale_models", "background_removal", "frame_interpolation",
        "geometry_estimation", "audio_encoders", "model_patches", "clip_vision",
    ]  # fmt: skip
    lines = ["framestudio:", f"    base_path: {models.as_posix()}", "    is_default: true"]
    lines += [f"    {name}: {name}/" for name in folders]
    return "\n".join(lines) + "\n"


@dataclass
class LogReading:
    dynamic_vram: bool | None = None
    reason: str | None = None


_FALLBACK_REASONS = (
    ("Unsupported Pytorch", "PyTorch is older than 2.8"),
    ("No working comfy-aimdo", "its memory helper (comfy-aimdo) did not load"),
)


def read_log_line(line: str, reading: LogReading) -> LogReading:
    """Follow ComfyUI's start-up log: is Dynamic VRAM active, and if not, why."""
    if DYNAMIC_ON in line:
        reading.dynamic_vram, reading.reason = True, None
    elif LEGACY_FALLBACK in line:
        reading.dynamic_vram = False
        reading.reason = next(
            (why for marker, why in _FALLBACK_REASONS if marker in line),
            "ComfyUI fell back to its legacy loader",
        )
    return reading


#: PyTorch's messages, and Dynamic VRAM's own (comfy-aimdo: "VRAM grow
#: failed: <bytes> bytes", seen on the RTX 3060 laptop with the GPU nearly full).
_OOM = re.compile(
    r"OutOfMemoryError|out of memory|Allocation on device|HIP out of memory"
    r"|MPS backend out of memory|VRAM grow failed",
    re.IGNORECASE,
)


def is_out_of_memory(exception_type: str, message: str) -> bool:
    return bool(_OOM.search(exception_type) or _OOM.search(message))
