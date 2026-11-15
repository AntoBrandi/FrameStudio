"""stable-diffusion.cpp as a supervised local engine (plan step M3.8).

The supervisor starts ``sd-server`` on 127.0.0.1 with FrameStudio's model
library as its model root (the same folders ComfyUI reads), keeps its log,
and stops it with the backend. A run is an ``EngineRun`` whose workflow holds
the model selection (``load``: a built-in recipe and a file per slot) and the
native image request (``request``): the model is loaded through the server's
model API only when the selection changed, then the request becomes an async
job that is polled for progress ("Step n of N", as ComfyUI reports it) until
it ends. Cancelling cancels the job; releasing unloads the model; an
allocation failure becomes ``OutOfMemory``.

In the offline demo and the tests the same supervisor runs ``fake_server``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from framestudio.engines.base import EngineResult, EngineRun, EngineState, EngineStatus
from framestudio.engines.comfyui.engine import free_port
from framestudio.engines.sdcpp.install import install_sdcpp
from framestudio.engines.sdcpp.plan import (
    BACKEND_NAMES,
    RELEASE,
    EnginePaths,
    VulkanDevice,
    install_plan,
    server_args,
    vulkan_devices,
)
from framestudio.jobs.base import JobError
from framestudio.net import loopback_client
from framestudio.providers.base import GenerationOutput, ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

log = logging.getLogger("framestudio")
START_TIMEOUT = 60.0
#: Loading a large model from disk (or the OS cache) can take minutes on a CPU.
LOAD_TIMEOUT = 900.0
POLL = 0.25
LOG_TAIL = 200
SECRETS = ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
#: ggml's allocation failures: CUDA, Vulkan, Metal and the CPU allocator.
OOM = re.compile(
    r"out of memory|ErrorOutOfDeviceMemory|failed to allocate|cudaMalloc failed|"
    r"alloc_tensor_range: failed|not enough memory|insufficient memory",
    re.IGNORECASE,
)
STAGES = {
    "conditioning": "Reading the prompt",
    "vae_decode": "Decoding",
    "encoding": "Saving",
    "preparing": "Preparing",
}


class OutOfMemory(ProviderError):
    """stable-diffusion.cpp could not allocate memory for the run."""


def is_out_of_memory(text: str) -> bool:
    return bool(OOM.search(text))


class SdcppEngine:
    id = "sdcpp"
    name = "stable-diffusion.cpp"

    def __init__(self, services: Services, *, fake: bool = False, root: Path | None = None) -> None:
        self._services = services
        self.fake = fake
        self.paths = EnginePaths(root or services.paths.root / "engines" / "sdcpp")
        self._process: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._reader: asyncio.Task[None] | None = None
        self._status: EngineStatus | None = None
        self._message: str | None = None
        self._loaded: str | None = None
        self._selection: str | None = None
        #: The Vulkan devices the Vulkan build sees (None: not probed, or no Vulkan build).
        self._vulkan: list[VulkanDevice] | None = None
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

    def plan(self) -> Any:
        return install_plan(self._services.hardware.profile())

    def args(self) -> list[str]:
        plan = self.plan()
        return server_args(
            self._services.hardware.profile(),
            plan.build,
            port=self._port or 0,
            models=self._services.paths.models,
            vulkan=self._vulkan,
        )

    async def _probe(self) -> None:
        """Which Vulkan devices the installed Vulkan build sees (once per start)."""
        manifest = self.manifest() or {}
        if manifest.get("fake") or manifest.get("backend") != "vulkan":
            self._vulkan = None
            return
        command, env = self._command(["--list-devices"])
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=self.paths.root,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await asyncio.wait_for(process.communicate(), timeout=60)
        except (OSError, TimeoutError):
            self._vulkan = None
            return
        self._vulkan = vulkan_devices(out.decode(errors="replace"))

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
            backend = BACKEND_NAMES.get(str(manifest.get("backend")), manifest.get("backend"))
            version = f"stable-diffusion.cpp {manifest.get('release', RELEASE)} · {backend}"
            if manifest.get("fake"):
                version += " (offline demo)"
        plan = self.plan()
        return EngineState(
            id=self.id,
            name=self.name,
            status=status,
            version=version,
            dynamic_vram=None,
            flags=_shown(self.args()),
            message=self._message or (plan.note if manifest is None else self._mismatch(manifest)),
            loaded=self._loaded,
            runs=self._runs,
            loads=self._loads,
            install_bytes=(manifest or {}).get("bytes") or plan.estimated_bytes,
            install_job_id=self.install_job_id,
        )

    def _mismatch(self, manifest: dict[str, Any]) -> str | None:
        """When the installed build is not the one this machine would get, or
        Vulkan finds no discrete GPU."""
        build = self.plan().build
        have = manifest.get("backend")
        if self._vulkan is not None and have == "vulkan":
            if not self._vulkan:
                return "Vulkan found no GPU here; stable-diffusion.cpp runs on the CPU."
            if all(device.integrated for device in self._vulkan):
                names = ", ".join(sorted({d.name for d in self._vulkan}))
                return (
                    f"Vulkan finds only an integrated GPU ({names}); it runs the models and the "
                    "CPU decodes the pictures, which that GPU's driver can get wrong."
                )
        if manifest.get("fake") or build is None or have == build.backend:
            return None
        return (
            f"This is the {BACKEND_NAMES.get(str(have), have)} build; this machine can use the "
            f"{BACKEND_NAMES[build.backend]} build: remove it and install again."
        )

    # ------------------------------------------------------------ install

    async def install(self, ctx: JobContext) -> None:
        self._status, self._message = "installing", None
        try:
            if self.fake:
                await self._install_fake(ctx)
            else:
                await install_sdcpp(self._services, self.plan(), self.paths, ctx)
            self._status = None
        except BaseException as exc:
            self._status = "failed" if not isinstance(exc, asyncio.CancelledError) else None
            self._message = getattr(exc, "message", None) or str(exc) or None
            raise

    async def _install_fake(self, ctx: JobContext) -> None:
        self.paths.root.mkdir(parents=True, exist_ok=True)
        pause = float(os.environ.get("FRAMESTUDIO_FAKE_SDCPP_INSTALL_SECONDS", "0.2"))
        for index, step in enumerate(("Downloading stable-diffusion.cpp", "Unpacking")):
            await asyncio.sleep(pause)
            ctx.progress((index + 1) / 2, step)
        build = self.plan().build
        manifest = {
            "engine": "sdcpp",
            "fake": True,
            "release": RELEASE,
            "backend": build.backend if build else "cpu",
            "installed_at": time.time(),
            "bytes": 0,
        }
        self.paths.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    async def uninstall(self) -> None:
        await self.stop()
        if self.paths.root.exists():
            await asyncio.to_thread(shutil.rmtree, self.paths.root)
        self._status = self._message = None

    # ------------------------------------------------------------ process

    def _command(self, args: list[str]) -> tuple[list[str], dict[str, str]]:
        env = {k: v for k, v in os.environ.items() if k not in SECRETS}
        if self.fake or (self.manifest() or {}).get("fake"):
            return [sys.executable, "-m", "framestudio.engines.sdcpp.fake_server", *args], env
        windows = os.name == "nt"
        library = str(self.paths.bin)
        if windows:
            env["PATH"] = library + os.pathsep + env.get("PATH", "")
        else:
            key = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
            env[key] = library + (os.pathsep + env[key] if env.get(key) else "")
        return [str(self.paths.server(windows)), *args], env

    async def start(self) -> None:
        async with self._lock:
            if self.running and await self._alive():
                return
            if not self.installed:
                raise ProviderError(
                    "unavailable",
                    "Install stable-diffusion.cpp first (Settings › Machine).",
                    provider=self.id,
                    code="not_installed",
                )
            await self._stop_process()
            self._status, self._message = "starting", None
            self._runs = self._loads = 0
            self.tail.clear()
            self.paths.logs.mkdir(parents=True, exist_ok=True)
            self._services.paths.models.mkdir(parents=True, exist_ok=True)
            await self._probe()
            self._port = free_port()
            command, env = self._command(self.args())
            self._process = await asyncio.create_subprocess_exec(
                *command,
                cwd=self.paths.root,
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
            self._publish()

    async def _read_output(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        with (self.paths.logs / "sd-server.log").open("ab") as out:
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                out.write(raw)
                out.flush()
                self.tail.append(raw.decode(errors="replace").rstrip())

    @property
    def _base(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    async def _alive(self) -> bool:
        if not self.running:
            return False
        try:
            async with loopback_client(self._base, timeout=5) as client:
                return (await client.get("/sdcpp/v1/models/status")).is_success
        except httpx2.HTTPError:
            return False

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self._process is None or self._process.returncode is not None:
                raise ProviderError(
                    "unavailable",
                    f"stable-diffusion.cpp stopped while starting: {self._last_lines()}",
                    provider=self.id,
                    code="start_failed",
                )
            if await self._alive():
                return
            await asyncio.sleep(0.2)
        raise ProviderError(
            "unavailable",
            "stable-diffusion.cpp did not start in time.",
            provider=self.id,
            code="start_timeout",
        )

    def _last_lines(self, count: int = 3) -> str:
        return " / ".join(line for line in list(self.tail)[-count:] if line.strip())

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
        self._loaded = self._selection = None

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_process()
        self._publish()

    def _publish(self) -> None:
        self._services.events.publish("engine.updated", self.state().model_dump(mode="json"))

    # ------------------------------------------------------------ running

    async def release(self) -> None:
        """Unload the model (another consumer takes the GPU)."""
        if not self.running:
            return
        with contextlib.suppress(httpx2.HTTPError):
            async with loopback_client(self._base, timeout=60) as client:
                await client.post("/sdcpp/v1/models/unload")
        self._loaded = self._selection = None
        self._publish()

    async def run(self, job: EngineRun, ctx: JobContext) -> EngineResult:
        await self.start()
        selection = json.dumps(job.workflow["load"], sort_keys=True)
        reused = selection == self._selection
        async with loopback_client(self._base, timeout=LOAD_TIMEOUT) as client:
            if not reused:
                ctx.progress(0.02, "Loading the model")
                await self._load(client, job.workflow["load"])
                self._selection = selection
            response = await client.post("/sdcpp/v1/img_gen", json=job.workflow["request"])
            if response.status_code != 202:
                raise ProviderError(
                    "invalid_params",
                    _error_text(response) or "stable-diffusion.cpp refused the request.",
                    provider=self.id,
                    code="request",
                )
            job_id = response.json()["id"]
            try:
                result = await self._follow(client, job_id, ctx)
            except asyncio.CancelledError:
                with contextlib.suppress(httpx2.HTTPError):
                    await client.post(f"/sdcpp/v1/jobs/{job_id}/cancel")
                raise
        outputs = await asyncio.to_thread(self._collect, result)
        self._loaded = job.model
        self._runs += 1
        self._loads += 0 if reused else 1
        self._publish()
        return EngineResult(outputs=outputs, reused_model=reused)

    async def _load(self, client: httpx2.AsyncClient, selection: dict[str, Any]) -> None:
        for _ in range(40):  # 409 while a previous job winds down
            response = await client.post("/sdcpp/v1/models/load", json=selection)
            if response.status_code != 409:
                break
            await asyncio.sleep(0.25)
        if response.is_success:
            return
        text = _error_text(response) or self._last_lines() or "loading failed"
        self._selection = self._loaded = None
        if is_out_of_memory(text) or is_out_of_memory(self._last_lines(20)):
            raise OutOfMemory("unavailable", text, provider=self.id, code="out_of_memory")
        raise ProviderError(
            "unavailable",
            f"stable-diffusion.cpp could not load the model: {text}",
            provider=self.id,
            code="load_failed",
        )

    async def _follow(
        self, client: httpx2.AsyncClient, job_id: str, ctx: JobContext
    ) -> dict[str, Any]:
        while True:
            if self._process is None or self._process.returncode is not None:
                self._selection = self._loaded = None
                tail = self._last_lines(20)
                if is_out_of_memory(tail):
                    raise OutOfMemory(
                        "unavailable", "Out of memory.", provider=self.id, code="out_of_memory"
                    )
                raise ProviderError(
                    "unknown",
                    f"stable-diffusion.cpp stopped: {self._last_lines()}",
                    provider=self.id,
                    code="engine_crashed",
                )
            response = await client.get(f"/sdcpp/v1/jobs/{job_id}")
            response.raise_for_status()
            job = response.json()
            status = job.get("status")
            if status == "completed":
                return job.get("result") or {}
            if status in ("failed", "cancelled"):
                error = job.get("error") or {}
                text = str(error.get("message") or status)
                if status == "cancelled":
                    raise ProviderError(
                        "unknown", "The run was cancelled.", provider=self.id, code="interrupted"
                    )
                if is_out_of_memory(text) or is_out_of_memory(self._last_lines(20)):
                    raise OutOfMemory("unavailable", text, provider=self.id, code="out_of_memory")
                raise ProviderError("unknown", text, provider=self.id, code="engine_error")
            self._report(job.get("progress") or {}, ctx)
            await asyncio.sleep(POLL)

    @staticmethod
    def _report(progress: dict[str, Any], ctx: JobContext) -> None:
        stage = progress.get("stage")
        done, total = progress.get("completed"), progress.get("total")
        if stage == "sampling" and isinstance(done, int) and isinstance(total, int) and total:
            ctx.progress(0.05 + 0.9 * done / total, f"Step {done} of {total}")
        elif stage in STAGES:
            ctx.progress(0.97 if stage in ("vae_decode", "encoding") else 0.04, STAGES[stage])

    def _collect(self, result: dict[str, Any]) -> list[GenerationOutput]:
        outputs = []
        ext = str(result.get("output_format") or "png").lower()
        for image in result.get("images") or []:
            data = base64.b64decode(image.get("b64_json") or "")
            if not data:
                continue
            target = self._services.media.temp_path(f".{ext}")
            target.write_bytes(data)
            mime = f"image/{'jpeg' if ext == 'jpg' else ext}"
            outputs.append(GenerationOutput(target, ext, mime, "image"))
        if not outputs:
            raise JobError("no_output", "stable-diffusion.cpp finished without a picture.")
        return outputs


def _shown(args: list[str]) -> list[str]:
    """The flags worth showing: not the address or the model folder."""
    hidden = {"--listen-ip", "--listen-port", "--model-dir"}
    shown: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in hidden:
            skip = True
        else:
            shown.append(arg)
    return shown


def _error_text(response: httpx2.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "")
    return str(error or body.get("message") or "")[:300] if isinstance(body, dict) else ""
