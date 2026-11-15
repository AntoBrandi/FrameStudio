"""Reading the real machine (plan step M3.1).

No PyTorch here: the backend does not ship it (the local engines get their own
environments in M3.3), so the profile comes from what the OS and drivers say:
``nvidia-smi`` for NVIDIA cards, sysfs on Linux and the registry on Windows for
every PCI GPU (AMD, Intel), ``sysctl`` on macOS. Every probe is short, has a
timeout and never raises: a machine that cannot be read is a CPU machine with
a note, not an error.

The PCI inventory (sysfs and registry readers, the vendor table, the Intel
iGPU address) is adapted from VoiceStudio's ``core/gpu_inventory.py`` and its
driver floor and WSL path from ``core/nvidia_smi.py`` and the setup wizard
(VoiceStudio, AGPL-3.0, like FrameStudio).
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from framestudio.hardware import (
    GPU,
    Accelerator,
    HardwareProfile,
    Vendor,
    finish,
    fp8_capable,
)

Runner = Callable[[Sequence[str]], tuple[int, str]]

_PCI_VENDORS: dict[str, Vendor] = {"10de": "nvidia", "1002": "amd", "8086": "intel"}
_WSL_NVIDIA_SMI = "/usr/lib/wsl/lib/nvidia-smi"
# Display adapter device-setup class (GUID_DEVCLASS_DISPLAY): every graphics
# driver is a numbered subkey under it.
_WIN_DISPLAY_CLASS = (
    r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
)
_INTEL_IGPU_BDF = "0000:00:02.0"
_GB = 1024**3


def run(args: Sequence[str], timeout: float = 4.0) -> tuple[int, str]:
    """Run a probe; (-1, "") when it is missing, fails to start or hangs."""
    try:
        out = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return out.returncode, out.stdout
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return -1, ""


# ------------------------------------------------------------------ NVIDIA


def find_nvidia_smi() -> str | None:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    if sys.platform == "win32":
        for root in (
            os.environ.get("PROGRAMW6432"),
            os.environ.get("PROGRAMFILES"),
            r"C:\Program Files",
        ):
            if root:
                candidate = Path(root) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"
                if candidate.is_file():
                    return str(candidate)
    return _WSL_NVIDIA_SMI if Path(_WSL_NVIDIA_SMI).is_file() else None


_NVIDIA_FIELDS = "name,memory.total,driver_version,compute_cap"


def parse_nvidia_smi(text: str) -> list[GPU]:
    """Rows of ``--query-gpu=name,memory.total,driver_version[,compute_cap]
    --format=csv,noheader,nounits`` (memory in MiB)."""
    gpus = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or not parts[0]:
            continue
        name, memory, driver = parts[0], parts[1], parts[2]
        capability = parts[3] if len(parts) > 3 and parts[3] not in ("", "[N/A]", "N/A") else None
        try:
            vram = round(float(memory) / 1024, 1)
        except ValueError:
            vram = 0.0
        gpus.append(
            GPU(
                vendor="nvidia",
                name=name,
                vram_gb=vram,
                compute_capability=capability,
                fp8=fp8_capable(capability),
                driver=driver if driver not in ("", "[N/A]", "N/A") else None,
                discrete=True,
            )
        )
    return gpus


def nvidia_gpus(runner: Runner = run) -> list[GPU]:
    smi = find_nvidia_smi()
    if smi is None:
        return []
    args = ["--format=csv,noheader,nounits"]
    code, out = runner([smi, f"--query-gpu={_NVIDIA_FIELDS}", *args])
    if code != 0 or "not a valid field" in out:
        # Drivers older than about 510 have no compute_cap field.
        code, out = runner([smi, "--query-gpu=name,memory.total,driver_version", *args])
    return parse_nvidia_smi(out) if code == 0 else []


# ------------------------------------------------------------ PCI inventory


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def linux_gpus(drm: Path = Path("/sys/class/drm")) -> list[GPU]:
    """Every AMD, NVIDIA and Intel GPU in sysfs (cards, not connectors)."""
    try:
        entries = sorted(os.listdir(drm))
    except OSError:
        return []
    gpus = []
    for entry in entries:
        if not entry.startswith("card") or not entry[4:].isdigit():
            continue  # "card0-DP-1", "renderD128" are connectors and nodes
        device = drm / entry / "device"
        vendor = _PCI_VENDORS.get(_read(device / "vendor").lower().removeprefix("0x"))
        if vendor is None:
            continue
        vram_raw = _read(device / "mem_info_vram_total")
        vram = round(int(vram_raw) / _GB, 1) if vram_raw.isdigit() else 0.0
        # Intel's integrated GPU always sits at PCI 00:02.0; elsewhere it is an Arc card.
        address = os.path.basename(os.path.realpath(device))
        discrete = vram >= 2 or (vendor == "intel" and address != _INTEL_IGPU_BDF)
        if vendor == "nvidia":
            discrete = True  # NVIDIA's sysfs has no memory size; nvidia-smi gives it
        name = _read(device / "product_name") or {
            "amd": "AMD Radeon Graphics" if not discrete else "AMD Radeon GPU",
            "intel": "Intel Arc GPU" if discrete else "Intel Graphics",
            "nvidia": "NVIDIA GPU",
        }.get(vendor, "GPU")
        gpus.append(GPU(vendor=vendor, name=name, vram_gb=vram, discrete=discrete))
    return gpus


def windows_gpus() -> list[GPU]:  # pragma: no cover - Windows only
    import winreg  # type: ignore[import-not-found,unused-ignore]

    gpus: list[GPU] = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _WIN_DISPLAY_CLASS) as cls:  # type: ignore[attr-defined,unused-ignore]
        index = 0
        while True:
            try:
                sub = winreg.EnumKey(cls, index)  # type: ignore[attr-defined,unused-ignore]
            except OSError:
                break
            index += 1
            if not sub.isdigit():
                continue
            try:
                with winreg.OpenKey(cls, sub) as key:  # type: ignore[attr-defined,unused-ignore]

                    def value(name: str, default: Any = "", key: Any = key) -> Any:
                        try:
                            return winreg.QueryValueEx(key, name)[0]  # type: ignore[attr-defined,unused-ignore]
                        except OSError:
                            return default

                    matching = str(value("MatchingDeviceId")).upper()
                    vendor = _PCI_VENDORS.get(matching.partition("VEN_")[2][:4].lower())
                    if vendor is None:
                        continue  # Basic Display, Hyper-V and remote adapters
                    raw = value("HardwareInformation.qwMemorySize", 0)
                    if isinstance(raw, bytes | bytearray):
                        raw = int.from_bytes(bytes(raw), "little")
                    try:
                        vram = round(int(raw) / _GB, 1)
                    except (TypeError, ValueError):
                        vram = 0.0
                    name = str(value("DriverDesc") or value("HardwareInformation.AdapterString"))
                    gpus.append(
                        GPU(
                            vendor=vendor,
                            name=name.strip() or f"{vendor.upper()} GPU",
                            vram_gb=vram,
                            discrete=vram >= 2,
                        )
                    )
            except OSError:
                continue
    return gpus


# ------------------------------------------------------------ the rest


def cpu_name(runner: Runner | None = None) -> str:
    """The processor's name ("AMD Ryzen 7 5800H with Radeon Graphics"), or ""."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        elif sys.platform == "darwin" and runner is not None:
            code, out = runner(["sysctl", "-n", "machdep.cpu.brand_string"])
            return out.strip() if code == 0 else ""
        elif os.name == "nt":
            import winreg  # type: ignore[import-not-found,unused-ignore]

            with winreg.OpenKey(  # type: ignore[attr-defined,unused-ignore]
                winreg.HKEY_LOCAL_MACHINE,  # type: ignore[attr-defined,unused-ignore]
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()  # type: ignore[attr-defined,unused-ignore]
    except Exception:
        return ""
    return platform.processor() or ""


def ram_gb() -> float:
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024**2, 1)
        if sys.platform == "darwin":
            code, out = run(["sysctl", "-n", "hw.memsize"])
            if code == 0 and out.strip().isdigit():
                return round(int(out.strip()) / _GB, 1)
        if sys.platform == "win32":  # pragma: no cover - Windows only

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined,unused-ignore]
                return round(status.ullTotalPhys / _GB, 1)
    except (OSError, ValueError):
        pass
    return 0.0


def disk_free_gb(path: Path) -> float:
    """Free space on the volume holding ``path`` (or its nearest existing parent)."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return round(shutil.disk_usage(probe).free / _GB, 1)
    except OSError:
        return 0.0


def is_wsl() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    return "microsoft" in _read(Path("/proc/sys/kernel/osrelease")).lower()


def has_rocm() -> bool:
    """A ROCm userspace (what PyTorch's ROCm build needs) on Linux."""
    return Path("/opt/rocm").is_dir() or shutil.which("rocminfo") is not None


def has_vulkan() -> bool:
    """A Vulkan loader the Vulkan engines (stable-diffusion.cpp, M3.8) can use."""
    if sys.platform == "win32":
        return (
            Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "vulkan-1.dll"
        ).is_file()
    if sys.platform == "darwin":
        return False  # Metal is used instead
    code, out = run(["ldconfig", "-p"])
    if code == 0:
        return "libvulkan.so.1" in out
    return any(
        Path(d, "libvulkan.so.1").exists()
        for d in ("/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu")
    )


def _os() -> tuple[str, str]:
    if sys.platform.startswith("linux"):
        pretty = ""
        for line in _read(Path("/etc/os-release")).splitlines():
            if line.startswith("PRETTY_NAME="):
                pretty = line.split("=", 1)[1].strip().strip('"')
        return "linux", pretty or platform.platform(terse=True)
    if sys.platform == "darwin":
        return "macos", f"macOS {platform.mac_ver()[0]}".strip()
    if sys.platform == "win32":
        return "windows", f"Windows {platform.release()}"
    return "other", platform.platform(terse=True)


def detect(data_dir: Path, runner: Runner = run) -> HardwareProfile:
    """This machine's profile. Never raises."""
    os_name, os_version = _os()
    arch = platform.machine()
    notes: list[str] = []
    nvidia = nvidia_gpus(runner)
    try:
        pci = linux_gpus() if os_name == "linux" else windows_gpus() if os_name == "windows" else []
    except Exception:
        pci = []
    others = [g for g in pci if g.vendor != "nvidia"]
    accelerator: Accelerator = "cpu"
    gpu: GPU | None = None
    unified = False
    vram = 0.0
    gpus: list[GPU] = []

    if os_name == "macos":
        if arch == "arm64":
            code, out = runner(["sysctl", "-n", "machdep.cpu.brand_string"])
            name = out.strip() if code == 0 and out.strip() else "Apple Silicon"
            gpu = GPU(vendor="apple", name=name, discrete=False)
            gpus = [gpu]
            accelerator, unified = "mps", True
    elif nvidia:
        gpus = [*nvidia, *others]
        gpu = max(nvidia, key=lambda g: g.vram_gb)
        accelerator, vram = "cuda", gpu.vram_gb
        if len(nvidia) > 1:
            notes.append(f"{len(nvidia)} NVIDIA GPUs found; local models use {gpu.name}.")
    else:
        dedicated = [g for g in others if g.discrete]
        gpus = sorted(others, key=lambda g: (not g.discrete, -g.vram_gb))
        if dedicated:
            gpu = max(dedicated, key=lambda g: g.vram_gb)
            vram = gpu.vram_gb
            if gpu.vendor == "amd" and os_name == "linux" and has_rocm():
                accelerator = "rocm"
            elif has_vulkan():
                accelerator = "vulkan"
                if gpu.vendor == "amd" and os_name == "linux":
                    notes.append(
                        f"{gpu.name} has no ROCm installed; only Vulkan engines can use it."
                    )
            else:
                notes.append(f"{gpu.name} was found, but no ROCm or Vulkan to drive it.")
                gpu = None
                vram = 0.0
    ram = ram_gb()
    profile = HardwareProfile(
        accelerator=accelerator,
        gpu=gpu,
        gpus=gpus,
        vram_gb=ram if unified else vram,
        unified_memory=unified,
        ram_gb=ram,
        disk_free_gb=disk_free_gb(data_dir),
        os=os_name,  # type: ignore[arg-type]
        os_version=os_version,
        arch=arch,
        cpu=cpu_name(runner),
        wsl=is_wsl(),
        notes=notes,
        detected_tier="cpu",
        tier="cpu",
        tags=["cpu"],
    )
    return finish(profile)
