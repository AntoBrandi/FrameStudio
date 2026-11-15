"""Installing ComfyUI (plan step M3.3), after VoiceStudio's sidecar installer
(``services/sidecar_install.py``, AGPL-3.0): a pinned source tarball, a
dedicated Python environment made by uv, the PyTorch build for this machine
from PyTorch's own index, then ComfyUI's requirements, and a probe that PyTorch
imports and sees the GPU. Nothing is written as installed until every step
worked (``install.json`` comes last).

Downloads of source go through the outbound policy (provider ``github``); uv
fetches Python and packages itself, as a child process, only during an
install the person started.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from framestudio.engines.comfyui.flags import model_paths_yaml
from framestudio.engines.comfyui.plan import PYPI, EnginePaths, InstallPlan, tarball_url
from framestudio.jobs.base import JobError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

Runner = Callable[[list[str], Path, Path], Awaitable[int]]
PROBE = (
    "import json, torch; "
    "mps = getattr(torch.backends, 'mps', None); "
    "print(json.dumps({'torch': torch.__version__, 'cuda': torch.cuda.is_available(), "
    "'hip': getattr(torch.version, 'hip', None), "
    "'mps': bool(mps and mps.is_available()), "
    "'device': torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}))"
)


def find_uv() -> str | None:
    """uv: ``FRAMESTUDIO_UV``, PATH, the user's local bin, or next to Python."""
    candidates = [os.environ.get("FRAMESTUDIO_UV"), shutil.which("uv")]
    candidates.append(str(Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv")))
    candidates.append(str(Path(sys.executable).parent / ("uv.exe" if os.name == "nt" else "uv")))
    return next((c for c in candidates if c and Path(c).is_file()), None)


async def run_command(args: list[str], cwd: Path, log: Path) -> int:
    """Run a command, its output appended to ``log``; killed if cancelled."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        out.write(f"\n$ {' '.join(args)}\n".encode())
        out.flush()
        process = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, stdout=out, stderr=asyncio.subprocess.STDOUT
        )
        try:
            return await process.wait()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise


def safe_extract(data: bytes, dest: Path) -> None:
    """Unpack a GitHub source tarball into ``dest`` without its top folder,
    refusing links and paths that would land outside ``dest``."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive.getmembers():
            parts = Path(member.name).parts[1:]  # drop "<repo>-<commit>/"
            if not parts:
                continue
            if member.issym() or member.islnk() or member.isdev():
                continue
            target = (dest / Path(*parts)).resolve()
            if root not in target.parents and target != root:
                raise JobError(
                    "unsafe_archive", f"The archive tried to write outside: {member.name}"
                )
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            source = archive.extractfile(member)
            if source is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read())
            if member.mode & 0o111:
                target.chmod(0o755)


def tree_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


async def install_comfyui(
    services: Services,
    plan: InstallPlan,
    paths: EnginePaths,
    ctx: JobContext,
    run: Runner = run_command,
) -> dict[str, Any]:
    """Install ComfyUI per ``plan`` into ``paths``; returns the manifest."""
    uv = find_uv()
    if uv is None:
        raise JobError("uv_missing", "uv was not found; FrameStudio needs it to set up engines.")
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.manifest.unlink(missing_ok=True)  # not installed until the end
    log = paths.logs / "install.log"
    steps = 6

    def step(number: int, message: str) -> None:
        ctx.progress((number - 1) / steps, message)

    async def fetch(repo: str, commit: str) -> bytes:
        async with services.outbound.client("github", timeout=300, follow_redirects=True) as client:
            response = await client.get(tarball_url(repo, commit))
            if not response.is_success:
                raise JobError(
                    "download", f"GitHub answered HTTP {response.status_code} for {repo}."
                )
            return response.content

    async def must(args: list[str], what: str) -> None:
        code = await run(args, paths.root, log)
        if code != 0:
            raise JobError("install_failed", f"{what} failed (exit {code}); see {log}.")

    step(1, f"Downloading ComfyUI {plan.comfyui['version']}")
    source = await fetch(plan.comfyui["repo"], plan.comfyui["commit"])
    await asyncio.to_thread(safe_extract, source, paths.src)
    step(2, "Downloading add-ons")
    for node in plan.nodes:
        data = await fetch(node["repo"], node["commit"])
        await asyncio.to_thread(safe_extract, data, paths.src / "custom_nodes" / node["name"])

    step(3, f"Creating a Python {plan.python} environment")
    if paths.venv.exists():
        await asyncio.to_thread(shutil.rmtree, paths.venv)
    await must([uv, "venv", "--python", plan.python, str(paths.venv)], "Creating the environment")
    python = str(paths.python)

    step(4, f"Installing {plan.torch.label}")
    torch_args = [uv, "pip", "install", "--python", python, *plan.torch.packages]
    if plan.torch.index:
        torch_args += [
            "--index-url", plan.torch.index,
            "--extra-index-url", PYPI,
            "--index-strategy", "unsafe-best-match",
        ]  # fmt: skip
    await must(torch_args, f"Installing {plan.torch.label}")

    step(5, "Installing ComfyUI's requirements")
    requirements = [paths.src / "requirements.txt"]
    requirements += [
        paths.src / "custom_nodes" / n["name"] / "requirements.txt" for n in plan.nodes
    ]
    args = [uv, "pip", "install", "--python", python]
    for req in requirements:
        if req.is_file():
            args += ["-r", str(req)]
    await must(args, "Installing ComfyUI's requirements")

    step(6, "Checking the installation")
    code = await run([python, "-c", PROBE], paths.root, log)  # prints one JSON line
    found: dict[str, Any] = {}
    if code == 0:
        lines = [
            line for line in log.read_text(errors="replace").splitlines() if line.startswith("{")
        ]
        if lines:
            found = json.loads(lines[-1])
    if code != 0 or not found:
        raise JobError(
            "install_failed", f"PyTorch did not start in the new environment; see {log}."
        )
    wants_gpu = plan.torch_key not in ("cpu",)
    if wants_gpu and not (found.get("cuda") or found.get("mps")):
        raise JobError(
            "no_gpu",
            f"PyTorch installed but sees no GPU ({plan.torch.label}); check the driver. See {log}.",
        )
    paths.model_paths.write_text(model_paths_yaml(services.paths.models), encoding="utf-8")
    manifest = {
        "engine": "comfyui",
        "comfyui": plan.comfyui,
        "nodes": plan.nodes,
        "python": plan.python,
        "torch_key": plan.torch_key,
        "torch": found.get("torch"),
        "device": found.get("device"),
        "installed_at": time.time(),
        "bytes": await asyncio.to_thread(tree_bytes, paths.root),
    }
    paths.manifest.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    ctx.progress(1.0, "Installed")
    return manifest
