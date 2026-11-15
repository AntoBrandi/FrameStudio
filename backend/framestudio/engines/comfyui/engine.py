"""ComfyUI as a supervised local engine (plan step M3.3).

The supervisor starts ComfyUI (headless, listening on 127.0.0.1 only) with the
flags derived from the hardware profile, keeps its log, reads from it whether
Dynamic VRAM came up, and stops it with the backend. A run queues a workflow
through ComfyUI's HTTP API and follows its WebSocket: progress goes to the
job, cancelling interrupts ComfyUI, nodes ComfyUI served from its cache tell
that the model was still loaded, and an out-of-memory error becomes advice.
Results are read from ComfyUI's output folder.

In the offline demo and the tests (``FRAMESTUDIO_FAKE_PROVIDERS=1``) the same
supervisor runs ``fake_server`` instead: same API, no PyTorch.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import socket
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from framestudio.engines.base import EngineResult, EngineRun, EngineState, EngineStatus
from framestudio.engines.comfyui.flags import (
    LaunchPlan,
    LogReading,
    acceleration_flags,
    is_out_of_memory,
    launch_args,
    model_paths_yaml,
    read_log_line,
)
from framestudio.engines.comfyui.install import install_comfyui, tree_bytes
from framestudio.engines.comfyui.plan import EnginePaths, InstallPlan, install_plan
from framestudio.jobs.base import JobError
from framestudio.net import loopback_client, loopback_websocket
from framestudio.providers.base import GenerationOutput, ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

log = logging.getLogger("framestudio")
#: Clips ComfyUI's SaveVideo writes (reported under "images", animated).
VIDEO_MIME = {
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "mkv": "video/x-matroska",
}
#: How long ComfyUI may take to come up (importing PyTorch is slow the first time).
START_TIMEOUT = 300.0
LOG_TAIL = 200


class OutOfMemory(ProviderError):
    """ComfyUI ran out of GPU memory; carries the model it was running."""


def jit_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """PyTorch 2.14 swaps some operations (a batched matmul in the text
    encoders, for one) for Triton kernels compiled on first use, and Triton
    builds a small helper with the system's C compiler. Without one (common
    on desktop Linux; Windows ships no Triton) those operations fail, so
    PyTorch's own switch turns the swap off and its regular kernels run."""
    environ = dict(os.environ) if environ is None else environ
    if os.name == "nt" or environ.get("CC") or "TORCH_DISABLE_NATIVE_JIT" in environ:
        return {}
    if any(shutil.which(c, path=environ.get("PATH")) for c in ("cc", "gcc", "clang")):
        return {}
    return {"TORCH_DISABLE_NATIVE_JIT": "1"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ComfyEngine:
    id = "comfyui"
    name = "ComfyUI"

    def __init__(self, services: Services, *, fake: bool = False, root: Path | None = None) -> None:
        self._services = services
        self.fake = fake
        self.paths = EnginePaths(root or services.paths.root / "engines" / "comfyui")
        self._process: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._reader: asyncio.Task[None] | None = None
        self._reading = LogReading()
        self._launch: LaunchPlan | None = None
        self._status: EngineStatus | None = None
        self._message: str | None = None
        self._loaded: str | None = None
        self._runs = self._loads = 0
        self._lock = asyncio.Lock()
        self.tail: deque[str] = deque(maxlen=LOG_TAIL)
        self.install_job_id: str | None = None

    # ------------------------------------------------------------ state

    def manifest(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.paths.manifest.read_text(encoding="utf-8"))  # type: ignore[no-any-return]
        except (OSError, ValueError):
            return None

    @property
    def installed(self) -> bool:
        return self.manifest() is not None

    @property
    def running(self) -> bool:
        return (
            self._process is not None
            and self._process.returncode is None
            and self._port is not None
        )

    def plan(self) -> InstallPlan:
        """What an install brings on this machine (the PyTorch build), and its size."""
        return install_plan(self._services.hardware.profile())

    def launch_plan(self) -> LaunchPlan:
        profile = self._services.hardware.profile()
        return launch_args(
            profile,
            port=self._port or 0,
            paths_config=self.paths.model_paths,
            folders={k: self.paths.work(k) for k in ("input", "output", "temp", "user")},
        )

    def state(self) -> EngineState:
        manifest = self.manifest()
        if self._status in ("installing", "starting", "failed"):
            status: EngineStatus = self._status
        elif self.running:
            status = "running"
        elif manifest is not None:
            status = "installed"
        else:
            status = "missing"
        version = None
        if manifest is not None:
            version = f"ComfyUI {manifest['comfyui']['version']}"
            if manifest.get("torch"):
                version += f" · PyTorch {manifest['torch']}"
            if manifest.get("fake"):
                version += " (offline demo)"
        plan = install_plan(self._services.hardware.profile())
        return EngineState(
            id=self.id,
            name=self.name,
            status=status,
            version=version,
            dynamic_vram=self._reading.dynamic_vram,
            flags=acceleration_flags(self._services.hardware.profile()).args,
            message=self._message or (plan.note if manifest is None else None),
            loaded=self._loaded,
            runs=self._runs,
            loads=self._loads,
            install_bytes=(manifest or {}).get("bytes") or plan.estimated_bytes,
            install_job_id=self.install_job_id,
        )

    # ------------------------------------------------------------ install

    async def install(self, ctx: JobContext) -> None:
        self._status, self._message = "installing", None
        try:
            if self.fake:
                await self._install_fake(ctx)
            else:
                plan = install_plan(self._services.hardware.profile())
                await install_comfyui(self._services, plan, self.paths, ctx)
            self._status = None
        except BaseException as exc:
            self._status = "failed" if not isinstance(exc, asyncio.CancelledError) else None
            self._message = getattr(exc, "message", None) or str(exc) or None
            raise

    async def _install_fake(self, ctx: JobContext) -> None:
        """The offline demo's engine: nothing to download."""
        self.paths.root.mkdir(parents=True, exist_ok=True)
        steps = 4
        for index in range(steps):
            await asyncio.sleep(
                float(os.environ.get("FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS", "0.2"))
            )
            ctx.progress(
                (index + 1) / steps,
                [
                    "Downloading ComfyUI",
                    "Creating the environment",
                    "Installing PyTorch",
                    "Checking the installation",
                ][index],
            )
        self.paths.model_paths.write_text(
            model_paths_yaml(self._services.paths.models), encoding="utf-8"
        )
        manifest = {
            "engine": "comfyui",
            "fake": True,
            "comfyui": {"version": "v0.45.0", "repo": "Comfy-Org/ComfyUI", "commit": "fake"},
            "torch": None,
            "installed_at": time.time(),
            "bytes": 0,
        }
        self.paths.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    async def uninstall(self) -> None:
        await self.stop()
        if self.paths.root.exists():
            await asyncio.to_thread(shutil.rmtree, self.paths.root)
        self._status = self._message = None
        self._reading = LogReading()

    # ------------------------------------------------------------ process

    def _command(self, args: list[str]) -> list[str]:
        if self.fake or (self.manifest() or {}).get("fake"):
            return [sys.executable, "-m", "framestudio.engines.comfyui.fake_server", *args]
        return [str(self.paths.python), str(self.paths.src / "main.py"), *args]

    async def start(self) -> None:
        async with self._lock:
            if self.running and await self._alive():
                return
            if not self.installed:
                raise ProviderError(
                    "unavailable",
                    "Install ComfyUI first (Settings › Machine).",
                    provider=self.id,
                    code="not_installed",
                )
            await self._stop_process()
            self._status, self._message = "starting", None
            self._reading = LogReading()
            self._runs = self._loads = 0
            self.tail.clear()
            for name in ("input", "output", "temp", "user"):
                self.paths.work(name).mkdir(parents=True, exist_ok=True)
            self.paths.logs.mkdir(parents=True, exist_ok=True)
            self.paths.model_paths.write_text(
                model_paths_yaml(self._services.paths.models), encoding="utf-8"
            )
            self._port = free_port()
            self._launch = self.launch_plan()
            env = {
                **os.environ,
                "PYTHONUNBUFFERED": "1",
                "HF_HUB_OFFLINE": "1",  # ComfyUI gets its models from FrameStudio's library
                "DO_NOT_TRACK": "1",
                **jit_env(),
            }
            for secret in (
                "HF_TOKEN",
                "HUGGING_FACE_HUB_TOKEN",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
            ):
                env.pop(secret, None)
            cwd = self.paths.src if self.paths.src.is_dir() else self.paths.root
            self._process = await asyncio.create_subprocess_exec(
                *self._command(self._launch.args),
                cwd=cwd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self._reader = asyncio.create_task(self._read_output(self._process))
            try:
                await self._wait_ready()
            except BaseException:
                self._status = "failed"
                await self._stop_process()
                raise
            self._status = None
            self._services.gpu.register(self.id, self.release)
            if self._launch.dynamic_expected and self._reading.dynamic_vram is False:
                self._message = (
                    f"Dynamic VRAM is not active ({self._reading.reason}); ComfyUI uses its "
                    "legacy loader, so large models may not fit as well. Reinstalling the "
                    "engine may fix it."
                )
            self._publish()

    async def _read_output(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        path = self.paths.logs / "comfyui.log"
        with path.open("ab") as out:
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                out.write(raw)
                out.flush()
                line = raw.decode(errors="replace").rstrip()
                self.tail.append(line)
                read_log_line(line, self._reading)

    async def _alive(self) -> bool:
        if not self.running:
            return False
        try:
            async with loopback_client(self._base, timeout=5) as client:
                return (await client.get("/system_stats")).is_success
        except httpx2.HTTPError:
            return False

    @property
    def _base(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self._process is None or self._process.returncode is not None:
                last = " / ".join(list(self.tail)[-3:])
                raise ProviderError(
                    "unavailable",
                    f"ComfyUI stopped while starting: {last}",
                    provider=self.id,
                    code="start_failed",
                )
            if await self._alive():
                return
            await asyncio.sleep(0.25)
        raise ProviderError(
            "unavailable", "ComfyUI did not start in time.", provider=self.id, code="start_timeout"
        )

    async def health(self) -> bool:
        return await self._alive()

    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self._reader is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(self._reader, timeout=5)
            self._reader = None
        self._port = None
        self._loaded = None

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_process()
        self._publish()

    def _publish(self) -> None:
        self._services.events.publish("engine.updated", self.state().model_dump(mode="json"))

    # ------------------------------------------------------------ running

    async def release(self) -> None:
        """Unload models and free GPU memory (another consumer takes the GPU)."""
        if not self.running:
            return
        async with loopback_client(self._base, timeout=30) as client:
            await client.post("/free", json={"unload_models": True, "free_memory": True})
        self._loaded = None
        self._publish()

    async def run(self, job: EngineRun, ctx: JobContext) -> EngineResult:
        await self.start()
        client_id = uuid.uuid4().hex
        ws_url = f"ws://127.0.0.1:{self._port}/ws?clientId={client_id}"
        cached: list[str] = []
        async with (
            loopback_websocket(ws_url) as socket_,
            loopback_client(self._base, timeout=60) as client,
        ):
            response = await client.post(
                "/prompt", json={"prompt": job.workflow, "client_id": client_id}
            )
            if response.status_code == 400:
                detail = response.json()
                message = (detail.get("error") or {}).get(
                    "message"
                ) or "ComfyUI refused the workflow."
                raise ProviderError("invalid_params", message, provider=self.id, code="workflow")
            response.raise_for_status()
            prompt_id = response.json()["prompt_id"]
            try:
                await self._follow(socket_, prompt_id, cached, ctx)
            except asyncio.CancelledError:
                with contextlib.suppress(httpx2.HTTPError):
                    await client.post("/interrupt", json={"prompt_id": prompt_id})
                raise
            history = (await client.get(f"/history/{prompt_id}")).json().get(prompt_id, {})
        outputs = await asyncio.to_thread(self._collect, history)
        reused = self._loaded == job.model and bool(cached)
        self._loaded = job.model
        self._runs += 1
        self._loads += 0 if reused else 1
        self._publish()
        return EngineResult(outputs=outputs, reused_model=reused, cached_nodes=cached)

    async def _follow(
        self, socket_: Any, prompt_id: str, cached: list[str], ctx: JobContext
    ) -> None:
        async for raw in socket_:
            if isinstance(raw, bytes):
                continue  # preview images
            message = json.loads(raw)
            kind, data = message.get("type"), message.get("data") or {}
            if data.get("prompt_id") not in (None, prompt_id):
                continue
            if kind == "execution_cached":
                cached.extend(str(n) for n in data.get("nodes", []))
            elif kind == "progress" and data.get("max"):
                ctx.progress(
                    0.05 + 0.9 * data["value"] / data["max"],
                    f"Step {data['value']} of {data['max']}",
                )
            elif (
                kind == "executing"
                and data.get("node") is None
                and data.get("prompt_id") == prompt_id
            ) or kind == "execution_success":
                return
            elif kind == "execution_interrupted":
                raise ProviderError(
                    "unknown", "ComfyUI stopped the run.", provider=self.id, code="interrupted"
                )
            elif kind == "execution_error":
                exception_type = str(data.get("exception_type", ""))
                text = str(data.get("exception_message", "")).strip()
                if is_out_of_memory(exception_type, text):
                    raise OutOfMemory(
                        "unavailable",
                        text or "Out of GPU memory.",
                        provider=self.id,
                        code="out_of_memory",
                    )
                raise ProviderError(
                    "unknown",
                    text or exception_type or "ComfyUI failed.",
                    provider=self.id,
                    code="engine_error",
                )

    def stage_input(self, source: Path | None, stem: str) -> str | None:
        """Copy a picture into ComfyUI's input folder for a LoadImage node;
        returns the name to give it (None when there is no picture)."""
        if source is None:
            return None
        folder = self.paths.work("input")
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{stem}{source.suffix.lower() or '.png'}"
        shutil.copyfile(source, folder / name)
        return name

    def unstage_input(self, name: str | None) -> None:
        if name is not None:
            (self.paths.work("input") / name).unlink(missing_ok=True)

    def _collect(self, history: dict[str, Any]) -> list[GenerationOutput]:
        outputs = []
        root = self.paths.work("output").resolve()
        for node in (history.get("outputs") or {}).values():
            for image in node.get("images", []):
                if image.get("type") != "output":
                    continue
                path = (root / image.get("subfolder", "") / image["filename"]).resolve()
                if root not in path.parents:
                    continue
                target = self._services.media.temp_path(path.suffix.lower() or ".png")
                shutil.move(str(path), target)
                ext = target.suffix.lstrip(".") or "png"
                if ext in VIDEO_MIME:
                    outputs.append(GenerationOutput(target, ext, VIDEO_MIME[ext], "video"))
                else:
                    mime = f"image/{'jpeg' if ext == 'jpg' else ext}"
                    outputs.append(GenerationOutput(target, ext, mime, "image"))
        if not outputs:
            raise JobError("no_output", "ComfyUI finished without a file.")
        return outputs

    def installed_bytes(self) -> int:
        return tree_bytes(self.paths.root) if self.paths.root.exists() else 0
