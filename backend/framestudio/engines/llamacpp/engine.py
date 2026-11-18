"""llama.cpp as a supervised local engine for language models (plan step M6.7).

The supervisor runs ``llama-server`` on 127.0.0.1 with one model (and its
vision projector) at a time, keeps its log, and stops it with the backend.
The language-model adapter (``llm.local_api``) asks :meth:`LlamaEngine.ensure`
for a server with the model it needs: started if stopped, restarted when
another model is loaded. On larger tiers the model runs on the GPU and claims
the GPU lane (another consumer taking it stops the server, freeing its
memory); on small tiers it runs on the CPU and leaves the lane alone.

In the offline demo and the tests the same supervisor runs ``fake_server``,
which answers like the scripted offline Director.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from framestudio.engines.base import EngineResult, EngineRun, EngineState, EngineStatus
from framestudio.engines.comfyui.engine import free_port
from framestudio.engines.llamacpp.install import install_llamacpp
from framestudio.engines.llamacpp.plan import (
    BACKEND_NAMES,
    RELEASE,
    EnginePaths,
    InstallPlan,
    install_plan,
    server_args,
)
from framestudio.engines.sdcpp.engine import OOM, SECRETS
from framestudio.net import loopback_client
from framestudio.providers.base import ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

log = logging.getLogger("framestudio")
#: Loading a 4B model from disk on a CPU takes seconds; a cold disk, minutes.
START_TIMEOUT = 300.0
LOG_TAIL = 200


@dataclass(frozen=True)
class LocalLLMChoice:
    """An installed language model this machine can serve."""

    model_id: str
    variant_id: str
    name: str
    weights: Path
    mmproj: Path | None

    @property
    def key(self) -> str:
        return f"{self.model_id}/{self.variant_id}"


def installed_llms(services: Services) -> list[LocalLLMChoice]:
    """Language models of the local catalog that llama.cpp can run and whose
    files are all on disk, in catalog order (the best first)."""
    library = services.model_library
    catalog = services.local_catalog
    present = library.present()
    out = []
    for model_id, model in catalog.models.items():
        if model.kind != "llm":
            continue
        for variant_id, variant in model.variants.items():
            if "llamacpp" not in variant.engines:
                continue
            if not library.ready_for(model_id, variant_id, "llamacpp", present):
                continue
            files = variant.files_for("llamacpp")
            mmproj = next((f for f in files if "mmproj" in f), None)
            weights = next((f for f in files if f != mmproj), None)
            if weights is None:
                continue
            out.append(
                LocalLLMChoice(
                    model_id=model_id,
                    variant_id=variant_id,
                    name=model.name,
                    weights=library.path(weights),
                    mmproj=library.path(mmproj) if mmproj else None,
                )
            )
            break  # one variant per model: the first installed
    return out


class LlamaEngine:
    id = "llamacpp"
    name = "llama.cpp"

    def __init__(self, services: Services, *, fake: bool = False, root: Path | None = None) -> None:
        self._services = services
        self.fake = fake
        self.paths = EnginePaths(root or services.paths.root / "engines" / "llamacpp")
        self._process: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._reader: asyncio.Task[None] | None = None
        self._status: EngineStatus | None = None
        self._message: str | None = None
        self._serving: LocalLLMChoice | None = None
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

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def plan(self) -> InstallPlan:
        return install_plan(self._services.hardware.profile())

    @property
    def on_gpu(self) -> bool:
        return self.plan().placement == "gpu"

    def args(self, choice: LocalLLMChoice | None) -> list[str]:
        profile = self._services.hardware.profile()
        if choice is None:
            return ["--jinja", "-ngl", "99" if self.on_gpu else "0"]
        return server_args(
            profile,
            self.plan().placement,
            port=self._port or 0,
            model=choice.weights,
            mmproj=choice.mmproj,
            alias=choice.model_id,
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
            backend = BACKEND_NAMES.get(str(manifest.get("backend")), manifest.get("backend"))
            version = f"llama.cpp {manifest.get('release', RELEASE)} · {backend}"
            if manifest.get("fake"):
                version += " (offline demo)"
        plan = self.plan()
        return EngineState(
            id=self.id,
            name=self.name,
            status=status,
            version=version,
            dynamic_vram=None,
            flags=_shown(self.args(self._serving)),
            message=self._message or plan.note,
            loaded=self._serving.name if self._serving and self.running else None,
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
                await install_llamacpp(self._services, self.plan(), self.paths, ctx)
            self._status = None
            self._services.llm_registry.rebuild()
        except BaseException as exc:
            self._status = "failed" if not isinstance(exc, asyncio.CancelledError) else None
            self._message = getattr(exc, "message", None) or str(exc) or None
            raise

    async def _install_fake(self, ctx: JobContext) -> None:
        self.paths.root.mkdir(parents=True, exist_ok=True)
        pause = float(os.environ.get("FRAMESTUDIO_FAKE_LLAMA_INSTALL_SECONDS", "0.2"))
        for index, step in enumerate(("Downloading llama.cpp", "Unpacking")):
            await asyncio.sleep(pause)
            ctx.progress((index + 1) / 2, step)
        plan = self.plan()
        manifest = {
            "engine": "llamacpp",
            "fake": True,
            "release": RELEASE,
            "backend": plan.build.backend if plan.build else "cpu",
            "placement": plan.placement,
            "installed_at": time.time(),
            "bytes": 0,
        }
        self.paths.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    async def uninstall(self) -> None:
        await self.stop()
        if self.paths.root.exists():
            await asyncio.to_thread(shutil.rmtree, self.paths.root)
        self._status = self._message = None
        self._services.llm_registry.rebuild()

    # ------------------------------------------------------------ process

    def _command(self, args: list[str]) -> tuple[list[str], dict[str, str]]:
        env = {k: v for k, v in os.environ.items() if k not in SECRETS}
        if self.fake or (self.manifest() or {}).get("fake"):
            return [sys.executable, "-m", "framestudio.engines.llamacpp.fake_server", *args], env
        windows = os.name == "nt"
        library = str(self.paths.bin)
        if windows:
            env["PATH"] = library + os.pathsep + env.get("PATH", "")
        else:
            key = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
            env[key] = library + (os.pathsep + env[key] if env.get(key) else "")
        return [str(self.paths.server(windows)), *args], env

    async def start(self) -> None:
        """Start with the best installed model (Settings › Machine's Start)."""
        choices = await asyncio.to_thread(installed_llms, self._services)
        if not choices:
            raise ProviderError(
                "unavailable",
                "Download a model of the Offline Director pack first (Settings › Models).",
                provider=self.id,
                code="no_model",
            )
        await self.ensure(choices[0])

    async def ensure(self, choice: LocalLLMChoice) -> str:
        """A running server with ``choice`` loaded; returns its base URL."""
        if self.on_gpu:
            await self._services.gpu.claim(self.id)
        async with self._lock:
            if self.running and self._serving == choice and await self._alive():
                self._runs += 1
                return self.base_url
            if not self.installed:
                raise ProviderError(
                    "unavailable",
                    "Install llama.cpp first (Settings › Machine).",
                    provider=self.id,
                    code="not_installed",
                )
            await self._stop_process()
            self._status, self._message = "starting", None
            self.tail.clear()
            self.paths.logs.mkdir(parents=True, exist_ok=True)
            self._port = free_port()
            command, env = self._command(self.args(choice))
            self._process = await asyncio.create_subprocess_exec(
                *command,
                cwd=self.paths.root,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self._reader = asyncio.create_task(self._read_output(self._process))
            self._serving = choice
            self._publish()
            try:
                await self._wait_ready()
            except BaseException:
                self._status = "failed"
                await self._stop_process()
                self._publish()
                raise
            self._status = None
            self._loads += 1
            self._runs += 1
            self._services.gpu.register(self.id, self.release)
            self._publish()
            return self.base_url

    async def _read_output(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        with (self.paths.logs / "llama-server.log").open("ab") as out:
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                out.write(raw)
                out.flush()
                self.tail.append(raw.decode(errors="replace").rstrip())

    async def _alive(self) -> bool:
        if not self.running:
            return False
        try:
            async with loopback_client(self.base_url, timeout=5) as client:
                response = await client.get("/health")
                return response.is_success  # 503 while the model loads
        except httpx2.HTTPError:
            return False

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self._process is None or self._process.returncode is not None:
                text = self._last_lines()
                code = "out_of_memory" if OOM.search(" ".join(self.tail)) else "start_failed"
                raise ProviderError(
                    "unavailable",
                    f"llama.cpp stopped while loading the model: {text}",
                    provider=self.id,
                    code=code,
                )
            if await self._alive():
                return
            await asyncio.sleep(0.25)
        raise ProviderError(
            "unavailable", "llama.cpp did not load the model in time.", provider=self.id,
            code="start_timeout",
        )  # fmt: skip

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
        self._serving = None

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_process()
        self._publish()

    async def release(self) -> None:
        """Another consumer takes the GPU: stop, which frees the model's memory
        (on the CPU nothing needs freeing)."""
        if self.running and self.on_gpu:
            await self.stop()

    async def run(self, job: EngineRun, ctx: JobContext) -> EngineResult:
        raise ProviderError(
            "invalid_params",
            "llama.cpp runs language models (the Director), not pictures or clips.",
            provider=self.id,
            code="not_a_generator",
        )

    def _publish(self) -> None:
        self._services.events.publish("engine.updated", self.state().model_dump(mode="json"))


def _shown(args: list[str]) -> list[str]:
    """The flags worth showing: not the address, port or model paths."""
    hidden = {"--host", "--port", "-m", "--mmproj", "--alias"}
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
