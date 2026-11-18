"""M3.3: the local engine. Flags and the PyTorch build per simulated machine,
reading ComfyUI's log, the workflow binding (golden workflows), the installer
with a fake runner, and the supervisor against the stand-in ComfyUI: start,
progress, Cancel, model reuse, release on a GPU claim, out-of-memory advice,
the legacy-loader warning and the routes."""

from __future__ import annotations

import io
import json
import os
import sys
import tarfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient

from framestudio.app import create_app
from framestudio.catalog import load_catalog, validate_params
from framestudio.config import Config
from framestudio.engines.base import EngineRun, GpuLane
from framestudio.engines.comfyui.binding import SIZES, BindingError, bind, template
from framestudio.engines.comfyui.engine import ComfyEngine, jit_env
from framestudio.engines.comfyui.flags import (
    LogReading,
    acceleration_flags,
    is_out_of_memory,
    launch_args,
    model_paths_yaml,
    read_log_line,
)
from framestudio.engines.comfyui.install import install_comfyui, safe_extract
from framestudio.engines.comfyui.plan import (
    COMFYUI,
    CUSTOM_NODES,
    GIB,
    EnginePaths,
    install_plan,
)
from framestudio.engines.comfyui.provider import ComfyProvider
from framestudio.engines.mock import MockEngine
from framestudio.hardware import simulated_profiles
from framestudio.jobs.base import JobContext, JobError
from framestudio.local_models import local_catalog
from framestudio.net import loopback_client
from framestudio.providers.base import GenerationRequest, ProviderError
from framestudio.services import Services

from .comfy_fixtures import fake_engine, mark_installed
from .conftest import AUTH, BASE_URL, wait_until

GOLDEN = Path(__file__).parent / "golden" / "comfy"
UPDATE = os.environ.get("FRAMESTUDIO_UPDATE_GOLDEN") == "1"

# ---------------------------------------------------------------- flags and plan

#: Per simulated machine: PyTorch build, ComfyUI flags, Dynamic VRAM expected,
#: tiled VAE decode.
EXPECTED: dict[str, tuple[str, list[str], bool | None, bool]] = {
    "cpu-only": ("cpu", ["--cpu"], None, False),
    "laptop-rtx3060-6gb": ("cu130", ["--vram-headroom", "0.5"], True, False),
    "desktop-rtx4060-8gb": (
        "cu130",
        ["--vram-headroom", "0.5", "--fast", "fp8_matrix_mult"],
        True,
        False,
    ),
    "gtx1650-4gb": ("cu128", ["--vram-headroom", "0.5"], True, False),
    "rtx3080-10gb": ("cu130", [], True, False),
    "rtx3060-12gb": ("cu130", [], True, False),
    "wsl-rtx4070-12gb": ("cu130", ["--lowvram"], None, True),
    "rtx4080-16gb": ("cu130", ["--fast", "fp8_matrix_mult"], True, False),
    "rtx4090-24gb": ("cu130", ["--fast", "fp8_matrix_mult"], True, False),
    "rtx5090-32gb": ("cu130", ["--fast", "fp8_matrix_mult"], True, False),
    "old-driver-rtx2070-8gb": ("cpu", ["--cpu"], None, False),
    "rx7900xtx-rocm-24gb": ("rocm7.2", [], None, False),
    "rx7800xt-vulkan-16gb": ("cpu", ["--cpu"], None, False),
    "arc-a770-vulkan-16gb": ("cpu", ["--cpu"], None, False),
    "m1-8gb": ("mps", ["--lowvram"], None, True),
    "m3-pro-18gb": ("mps", [], None, False),
    "m4-pro-24gb": ("mps", [], None, False),
    "m3-max-36gb": ("mps", [], None, False),
    "m4-max-48gb": ("mps", [], None, False),
    "m2-ultra-128gb": ("mps", [], None, False),
    "intel-mac-16gb": ("cpu", ["--cpu"], None, False),
}


def test_every_simulated_machine_has_an_expectation() -> None:
    assert set(EXPECTED) == set(simulated_profiles())


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_flags_and_pytorch_per_simulated_machine(name: str) -> None:
    profile = simulated_profiles()[name]
    torch_key, args, dynamic, tiled = EXPECTED[name]
    assert install_plan(profile).torch_key == torch_key
    plan = acceleration_flags(profile)
    assert plan.args == args
    assert plan.dynamic_expected is dynamic
    assert plan.tiled_vae is tiled


def test_old_drivers_get_an_older_build_with_a_reason() -> None:
    profiles = simulated_profiles()
    cuda12 = install_plan(profiles["gtx1650-4gb"])
    assert cuda12.torch.label == "PyTorch 2.11.0 for CUDA 12.8"
    assert cuda12.note and "580" in cuda12.note
    too_old = install_plan(profiles["old-driver-rtx2070-8gb"])
    assert too_old.note and "too old" in too_old.note
    assert install_plan(profiles["laptop-rtx3060-6gb"]).note is None


def test_install_sizes_are_estimated_per_build() -> None:
    profiles = simulated_profiles()
    nvidia = install_plan(profiles["laptop-rtx3060-6gb"]).estimated_bytes
    apple = install_plan(profiles["m3-pro-18gb"]).estimated_bytes
    assert nvidia == 7 * GIB  # measured 7.1 GB (6.6 GiB) on the RTX 3060 laptop
    assert GIB < apple < nvidia
    assert install_plan(profiles["rx7900xtx-rocm-24gb"]).estimated_bytes > nvidia


def test_launch_listens_on_this_machine_only(tmp_path: Path) -> None:
    profile = simulated_profiles()["desktop-rtx4060-8gb"]
    folders = {k: tmp_path / k for k in ("input", "output", "temp", "user")}
    plan = launch_args(profile, port=8123, paths_config=tmp_path / "x.yaml", folders=folders)
    args = plan.args
    assert args[args.index("--listen") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8123"
    assert "--disable-auto-launch" in args
    assert args[args.index("--output-directory") + 1] == str(tmp_path / "output")
    assert args[-4:] == ["--vram-headroom", "0.5", "--fast", "fp8_matrix_mult"]


def test_model_paths_point_comfyui_at_the_library(tmp_path: Path) -> None:
    config = yaml.safe_load(model_paths_yaml(tmp_path / "models"))["framestudio"]
    assert config["base_path"] == (tmp_path / "models").as_posix()
    assert config["is_default"] is True
    assert config["diffusion_models"] == "diffusion_models/"
    assert config["text_encoders"] == "text_encoders/"


def test_pins_are_full_commits() -> None:
    for pin in [COMFYUI, *CUSTOM_NODES]:
        assert len(pin["commit"]) == 40 and int(pin["commit"], 16) >= 0


# ---------------------------------------------------------------- log reading

ON = "DynamicVRAM support detected and enabled"
NO_AIMDO = (
    "No working comfy-aimdo install detected. DynamicVRAM support disabled. "
    "Falling back to legacy ModelPatcher. VRAM estimates may be unreliable"
)
OLD_TORCH = (
    "Unsupported Pytorch detected. DynamicVRAM support requires Pytorch version 2.8 or "
    "later. Falling back to legacy ModelPatcher. VRAM estimates may be unreliable"
)


def test_log_says_whether_dynamic_vram_came_up() -> None:
    reading = LogReading()
    read_log_line("Total VRAM 8188 MB, total RAM 32000 MB", reading)
    assert reading.dynamic_vram is None
    assert read_log_line(ON, reading).dynamic_vram is True
    legacy = read_log_line(NO_AIMDO, LogReading())
    assert legacy.dynamic_vram is False and legacy.reason and "comfy-aimdo" in legacy.reason
    old = read_log_line(OLD_TORCH, LogReading())
    assert old.reason == "PyTorch is older than 2.8"
    other = read_log_line("Falling back to legacy ModelPatcher.", LogReading())
    assert other.reason == "ComfyUI fell back to its legacy loader"


@pytest.mark.parametrize(
    ("kind", "message", "expected"),
    [
        ("torch.OutOfMemoryError", "CUDA out of memory. Tried to allocate 2.00 GiB", True),
        ("RuntimeError", "HIP out of memory. Tried to allocate 1 GiB", True),
        ("RuntimeError", "MPS backend out of memory (MPS allocated: 9 GB)", True),
        ("RuntimeError", "Allocation on device 0 would exceed allowed memory", True),
        ("RuntimeError", "VRAM grow failed: 777912320 bytes", True),  # Dynamic VRAM
        ("RuntimeError", "Error while encoding the prompt.", False),
        ("ValueError", "", False),
    ],
)
def test_out_of_memory_is_recognised(kind: str, message: str, expected: bool) -> None:
    assert is_out_of_memory(kind, message) is expected


@pytest.mark.skipif(os.name == "nt", reason="Windows ships no Triton")
def test_without_a_c_compiler_pytorch_skips_its_triton_kernels(tmp_path: Path) -> None:
    """Found on the RTX 3060 laptop: PyTorch 2.14 compiles some kernels with
    Triton, which needs a C compiler the machine did not have."""
    empty = str(tmp_path)
    assert jit_env({"PATH": empty}) == {"TORCH_DISABLE_NATIVE_JIT": "1"}
    assert jit_env({"PATH": empty, "CC": "/opt/cc"}) == {}
    assert jit_env({"PATH": empty, "TORCH_DISABLE_NATIVE_JIT": "0"}) == {}
    (tmp_path / "gcc").write_text("#!/bin/sh\n")
    (tmp_path / "gcc").chmod(0o755)
    assert jit_env({"PATH": empty}) == {}


# ---------------------------------------------------------------- binding


@pytest.fixture
def services(config: Config) -> Iterator[Services]:
    config.fake_hw = "desktop-rtx4060-8gb"
    app = create_app(config)
    yield app.state.services
    app.state.services.db.dispose()


def _request(services: Services, prompt: str = "a lighthouse at dusk", **params: Any) -> Any:
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    return GenerationRequest(
        mode="image",
        prompt=prompt,
        seed=1234,
        params=validate_params(spec, "image", params),
        model=spec.id,
    )


def _local_cases() -> list[Any]:
    """Every catalog model that runs on ComfyUI, with every variant of its
    local model; video models also from a start picture; one tiled decode."""
    catalog, local = load_catalog(), local_catalog()
    cases = []
    for spec in catalog.all():
        if spec.template is None or spec.local_model is None:
            continue
        for variant in local.models[spec.local_model].variants:
            cases.append(pytest.param(spec.id, variant, False, False, id=f"{spec.id}-{variant}"))
        first = next(iter(local.models[spec.local_model].variants))
        if spec.modes == ["video"]:
            cases.append(pytest.param(spec.id, first, True, False, id=f"{spec.id}-{first}-start"))
    cases.append(pytest.param("z-image-turbo", "gguf-q6_k", False, True, id="z-image-tiled"))
    return cases


@pytest.mark.parametrize(("model", "variant", "start", "tiled"), _local_cases())
def test_golden_workflows(
    services: Services, tmp_path: Path, model: str, variant: str, start: bool, tiled: bool
) -> None:
    """A catalog request becomes this exact ComfyUI workflow, per variant
    (rewrite with FRAMESTUDIO_UPDATE_GOLDEN=1)."""
    provider = ComfyProvider(services, fake_engine(services))
    spec = services.catalog.get(model)
    assert spec is not None and spec.template is not None
    mode = spec.modes[0]
    params = {"aspect": "16:9"} if mode == "image" else {"aspect": "16:9", "duration": 2}
    request = GenerationRequest(
        mode=mode,
        prompt="a lighthouse at dusk",
        seed=1234,
        params=validate_params(spec, mode, params),
        model=spec.id,
    )
    picture = "fs-job1-start.png" if start else None
    values = provider.values(spec, variant, request, "framestudio/job1", picture)
    workflow = bind(spec.template, values, tiled_vae=tiled)
    name = f"{model}-{variant}{'-start' if start else ''}{'-tiled' if tiled else ''}"
    path = GOLDEN / f"{name}.json"
    if UPDATE or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(workflow, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    assert workflow == json.loads(path.read_text(encoding="utf-8"))
    loaders = {n["class_type"] for n in workflow.values()}
    files = [str(v) for n in workflow.values() for v in n["inputs"].values() if isinstance(v, str)]
    assert ("UnetLoaderGGUF" in loaders) == any(f.endswith(".gguf") for f in files)
    assert ("VAEDecodeTiled" in loaders) == (tiled or spec.template == "ltx25")
    assert ("LoadImage" in loaders) == start
    assert all("_meta" not in node for node in workflow.values())
    for node in workflow.values():  # every link points at a node that is there
        for value in node["inputs"].values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                assert value[0] in workflow


def test_binding_refuses_missing_and_unplaced_values() -> None:
    values = {
        "diffusion_model": "a.gguf",
        "text_encoder": "b.safetensors",
        "vae": "c.safetensors",
        "prompt": "x",
        "seed": 1,
        "steps": 8,
        "width": 1024,
        "height": 1024,
        "output_prefix": "p",
    }
    bind("z_image_turbo", values)
    with pytest.raises(BindingError, match="needs a value for seed"):
        bind("z_image_turbo", {k: v for k, v in values.items() if k != "seed"})
    with pytest.raises(BindingError, match="no place for cfg"):
        bind("z_image_turbo", {**values, "cfg": 2})
    with pytest.raises(BindingError, match="No workflow template"):
        template("nope")


def test_sizes_suit_the_model() -> None:
    for aspect, (width, height) in SIZES.items():
        assert width % 32 == 0 and height % 32 == 0
        assert 0.8e6 < width * height < 1.1e6
        w, h = (int(x) for x in aspect.split(":"))
        assert width / height == pytest.approx(w / h, rel=0.03), aspect


# ---------------------------------------------------------------- installer


def _tarball(top: str, files: dict[str, bytes], extra: list[tarfile.TarInfo] = ()) -> bytes:  # type: ignore[assignment]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            archive.addfile(info, io.BytesIO(data))
        for info in extra:
            archive.addfile(info)
    return buffer.getvalue()


def test_safe_extract_drops_the_top_folder(tmp_path: Path) -> None:
    data = _tarball("ComfyUI-abc", {"main.py": b"print()", "x/run.sh": b"#!/bin/sh"})
    safe_extract(data, tmp_path / "src")
    assert (tmp_path / "src" / "main.py").read_bytes() == b"print()"
    assert os.access(tmp_path / "src" / "x" / "run.sh", os.X_OK) or os.name == "nt"


def test_safe_extract_refuses_paths_outside(tmp_path: Path) -> None:
    data = _tarball("top", {"../../evil.py": b"x"})
    with pytest.raises(JobError) as caught:
        safe_extract(data, tmp_path / "src")
    assert caught.value.code == "unsafe_archive"
    assert not (tmp_path / "evil.py").exists()


def test_safe_extract_skips_links(tmp_path: Path) -> None:
    link = tarfile.TarInfo("top/passwd")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    safe_extract(_tarball("top", {"a.py": b"a"}, [link]), tmp_path / "src")
    assert not (tmp_path / "src" / "passwd").exists()
    assert (tmp_path / "src" / "a.py").exists()


class FakeRunner:
    """Stands in for uv and the new Python: records commands, answers the
    probe with a JSON line, fails a step on request."""

    def __init__(self, *, fail: str | None = None, cuda: bool = True) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail
        self.cuda = cuda

    async def __call__(self, args: list[str], cwd: Path, log: Path) -> int:
        self.calls.append(args)
        if self.fail and self.fail in " ".join(args):
            return 1
        if "-c" in args:  # the probe
            found = {"torch": "2.14.1+cu130", "cuda": self.cuda, "device": "RTX 4060"}
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as out:
                out.write(json.dumps(found) + "\n")
        return 0


@pytest.fixture
def github() -> dict[str, Any]:
    seen: dict[str, Any] = {"urls": []}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["urls"].append(str(request.url))
        if "ComfyUI-GGUF" in request.url.path:
            body = _tarball("ComfyUI-GGUF-x", {"nodes.py": b"", "requirements.txt": b"gguf\n"})
        else:
            body = _tarball("ComfyUI-x", {"main.py": b"", "requirements.txt": b"torch\n"})
        return httpx2.Response(200, content=body)

    seen["transport"] = httpx2.MockTransport(handler)
    return seen


@pytest.fixture
def install_services(
    config: Config, github: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Services]:
    config.fake_hw = "desktop-rtx4060-8gb"
    uv = tmp_path / "uv"
    uv.write_text("")
    monkeypatch.setenv("FRAMESTUDIO_UV", str(uv))
    app = create_app(config, http_transport=github["transport"])
    services = app.state.services
    services.connections.allow_download("github")
    yield services
    services.db.dispose()


def _ctx(services: Services, reports: list[tuple[float, str | None]] | None = None) -> JobContext:
    def report(_job: str, fraction: float, message: str | None) -> None:
        if reports is not None:
            reports.append((fraction, message))

    return JobContext("install", {}, 1, services, report)


@pytest.mark.anyio
async def test_installer_runs_its_steps_and_writes_the_manifest_last(
    install_services: Services, github: dict[str, Any], tmp_path: Path
) -> None:
    services = install_services
    plan = install_plan(services.hardware.profile())
    paths = EnginePaths(tmp_path / "engine")
    runner = FakeRunner()
    reports: list[tuple[float, str | None]] = []
    manifest = await install_comfyui(services, plan, paths, _ctx(services, reports), run=runner)

    assert github["urls"] == [
        f"https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/{COMFYUI['commit']}",
        f"https://codeload.github.com/city96/ComfyUI-GGUF/tar.gz/{CUSTOM_NODES[0]['commit']}",
    ]
    assert (paths.src / "main.py").exists()
    assert (paths.src / "custom_nodes" / "ComfyUI-GGUF" / "nodes.py").exists()
    venv, torch, requirements, probe = runner.calls
    assert venv[1:4] == ["venv", "--python", "3.13"]
    assert "torch==2.14.1+cu130" in torch
    assert torch[torch.index("--index-url") + 1] == "https://download.pytorch.org/whl/cu130"
    assert requirements.count("-r") == 2
    assert probe[1] == "-c"
    assert manifest["torch"] == "2.14.1+cu130" and manifest["torch_key"] == "cu130"
    assert json.loads(paths.manifest.read_text())["comfyui"]["commit"] == COMFYUI["commit"]
    assert paths.model_paths.is_file()
    fractions = [f for f, _ in reports]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0


@pytest.mark.anyio
async def test_a_failed_step_leaves_nothing_installed(
    install_services: Services, tmp_path: Path
) -> None:
    services = install_services
    paths = EnginePaths(tmp_path / "engine")
    paths.root.mkdir(parents=True)
    paths.manifest.write_text("{}")  # an earlier install being replaced
    with pytest.raises(JobError) as caught:
        await install_comfyui(
            services,
            install_plan(services.hardware.profile()),
            paths,
            _ctx(services),
            run=FakeRunner(fail="torch=="),
        )
    assert caught.value.code == "install_failed"
    assert not paths.manifest.exists()


@pytest.mark.anyio
async def test_a_gpu_build_that_sees_no_gpu_fails(
    install_services: Services, tmp_path: Path
) -> None:
    services = install_services
    paths = EnginePaths(tmp_path / "engine")
    with pytest.raises(JobError) as caught:
        await install_comfyui(
            services,
            install_plan(services.hardware.profile()),
            paths,
            _ctx(services),
            run=FakeRunner(cuda=False),
        )
    assert caught.value.code == "no_gpu"
    assert not paths.manifest.exists()


# ---------------------------------------------------------------- supervisor


@pytest.fixture
async def comfy(services: Services) -> AsyncIterator[tuple[Services, ComfyEngine, ComfyProvider]]:
    engine = fake_engine(services)
    services.engines[engine.id] = engine
    provider = ComfyProvider(services, engine)
    services.providers[provider.id] = provider
    try:
        yield services, engine, provider
    finally:
        await engine.stop()


def _run(services: Services, provider: ComfyProvider, prompt: str = "a lighthouse") -> EngineRun:
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None and spec.template is not None
    values = provider.values(spec, "gguf-q4_k_m", _request(services, prompt), "framestudio/t")
    return EngineRun(
        workflow=bind(spec.template, values), model="z-image-turbo/gguf-q4_k_m", output_prefix="t"
    )


async def _stats(engine: ComfyEngine) -> dict[str, Any]:
    async with loopback_client(engine._base) as client:
        return (await client.get("/system_stats")).json()["fake"]  # type: ignore[no-any-return]


@pytest.mark.anyio
async def test_engine_starts_and_reports_dynamic_vram(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    _services, engine, _provider = comfy
    assert engine.state().status == "installed"
    await engine.start()
    state = engine.state()
    assert state.status == "running" and await engine.health()
    assert state.dynamic_vram is True and state.message is None
    assert state.flags == ["--vram-headroom", "0.5", "--fast", "fp8_matrix_mult"]
    assert state.version == "ComfyUI v0.45.0 (offline demo)"
    await engine.stop()
    assert engine.state().status == "installed" and not await engine.health()


@pytest.mark.anyio
async def test_legacy_loader_is_reported(
    comfy: tuple[Services, ComfyEngine, ComfyProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_COMFY_LEGACY", "1")
    _services, engine, _provider = comfy
    await engine.start()
    state = engine.state()
    assert state.dynamic_vram is False
    assert state.message and "comfy-aimdo" in state.message


@pytest.mark.anyio
async def test_a_failed_start_is_reported_and_keeps_secrets_out(
    comfy: tuple[Services, ComfyEngine, ComfyProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ComfyUI never sees FrameStudio's tokens and keys, and runs offline."""
    monkeypatch.setenv("HF_TOKEN", "hf_secret_value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    _services, engine, _provider = comfy
    script = (
        "import os; print('token', os.environ.get('HF_TOKEN'), os.environ.get('ANTHROPIC_API_KEY'),"
        " 'offline', os.environ.get('HF_HUB_OFFLINE')); raise SystemExit(3)"
    )
    engine._command = lambda args: [sys.executable, "-c", script]  # type: ignore[method-assign]
    with pytest.raises(ProviderError) as caught:
        await engine.start()
    assert caught.value.code == "start_failed"
    assert "token None None offline 1" in caught.value.message
    assert engine.state().status == "failed"


@pytest.mark.anyio
async def test_not_installed_engine_cannot_start(services: Services, tmp_path: Path) -> None:
    engine = ComfyEngine(services, fake=True, root=tmp_path / "none")
    assert engine.state().status == "missing"
    with pytest.raises(ProviderError) as caught:
        await engine.start()
    assert caught.value.code == "not_installed"
    provider = ComfyProvider(services, engine)
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    ok, why = provider.available(spec)
    assert not ok and why and "Install the local engine" in why


@pytest.mark.anyio
async def test_a_model_must_be_downloaded(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    services, _engine, provider = comfy
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    ok, why = provider.available(spec)
    assert not ok and why and "Settings › Models" in why
    mark_installed(services, "z-image-turbo", "gguf-q6_k")
    assert provider.available(spec) == (True, None)


@pytest.mark.anyio
async def test_run_reports_progress_and_reuses_the_loaded_model(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    services, engine, provider = comfy
    reports: list[tuple[float, str | None]] = []
    first = await engine.run(_run(services, provider), _ctx(services, reports))
    assert not first.reused_model
    assert len(first.outputs) == 1 and first.outputs[0].path.is_file()
    fractions = [f for f, _ in reports]
    assert fractions == sorted(fractions) and len(fractions) == 8
    assert reports[-1][1] == "Step 8 of 8"
    second = await engine.run(_run(services, provider, "another"), _ctx(services))
    assert second.reused_model and second.cached_nodes
    assert engine.state().loaded == "z-image-turbo/gguf-q4_k_m"
    assert (engine.state().runs, engine.state().loads) == (2, 1)
    assert (await _stats(engine))["runs"] == 2
    for result in (first, second):
        for output in result.outputs:
            output.path.unlink()


@pytest.mark.anyio
async def test_cancel_interrupts_comfyui(
    comfy: tuple[Services, ComfyEngine, ComfyProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS", "0.3")
    services, engine, provider = comfy
    started = anyio.Event()

    def report(_job: str, _fraction: float, _message: str | None) -> None:
        started.set()

    async with anyio.create_task_group() as group:

        async def go() -> None:
            await engine.run(_run(services, provider), JobContext("c", {}, 1, services, report))

        group.start_soon(go)
        with anyio.fail_after(20):
            await started.wait()
        group.cancel_scope.cancel()
    await anyio.sleep(0.8)
    assert (await _stats(engine))["runs"] == 0  # interrupted, nothing saved
    monkeypatch.setenv("FRAMESTUDIO_FAKE_COMFY_STEP_SECONDS", "0.01")
    result = await engine.run(_run(services, provider), _ctx(services))  # still works
    for output in result.outputs:
        output.path.unlink()


@pytest.mark.anyio
async def test_another_consumer_on_the_gpu_makes_it_release(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    services, engine, provider = comfy
    mark_installed(services, "z-image-turbo", "gguf-q4_k_m")
    request = _request(services)
    outputs = await provider.generate(request, _ctx(services))
    for output in outputs:
        output.path.unlink()
    assert services.gpu.holder == "comfyui"
    await services.gpu.claim("comfyui")  # the same consumer: no release
    assert (await _stats(engine))["frees"] == 0
    await services.gpu.claim("voicestudio")
    assert (await _stats(engine))["frees"] == 1
    assert engine.state().loaded is None


@pytest.mark.anyio
async def test_out_of_memory_suggests_a_smaller_variant(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    services, _engine, provider = comfy
    mark_installed(services, "z-image-turbo", "gguf-q6_k")  # the 8 GB pick
    with pytest.raises(ProviderError) as caught:
        await provider.generate(_request(services, "force out of memory"), _ctx(services))
    error = caught.value
    assert error.code == "out_of_memory"
    assert "Out of GPU memory running Z-Image Turbo (GGUF Q6_K)" in error.message
    assert "Try GGUF Q4_K_M" in error.message and "download it" in error.message


@pytest.mark.anyio
async def test_engine_errors_are_classified(
    comfy: tuple[Services, ComfyEngine, ComfyProvider],
) -> None:
    services, _engine, provider = comfy
    mark_installed(services, "z-image-turbo", "gguf-q4_k_m")
    with pytest.raises(ProviderError) as caught:
        await provider.generate(_request(services, "force engine error"), _ctx(services))
    assert (caught.value.kind, caught.value.code) == ("unknown", "engine_error")


# ---------------------------------------------------------------- engine contract


@pytest.fixture(params=["mock", "comfyui"])
async def engine_case(
    request: pytest.FixtureRequest, services: Services
) -> AsyncIterator[tuple[Any, Any]]:
    """Each engine with a job it can run (the engine interface contract)."""
    if request.param == "mock":
        engine: Any = MockEngine()

        def job() -> EngineRun:
            return EngineRun(workflow={"prompt": "x", "steps": 4}, model="mock", output_prefix="m")

        yield engine, job
        return
    engine = fake_engine(services)
    provider = ComfyProvider(services, engine)
    try:
        yield engine, lambda: _run(services, provider)
    finally:
        await engine.stop()


@pytest.mark.anyio
async def test_engine_contract(engine_case: tuple[Any, Any], services: Services) -> None:
    engine, job = engine_case
    lane = GpuLane()
    lane.register(engine.id, engine.release)
    await engine.start()
    assert await engine.health()
    reports: list[tuple[float, str | None]] = []
    await lane.claim(engine.id)
    first = await engine.run(job(), _ctx(services, reports))
    fractions = [f for f, _ in reports]
    assert fractions and fractions == sorted(fractions) and all(0 <= f <= 1 for f in fractions)
    second = await engine.run(job(), _ctx(services))
    assert second.reused_model and not first.reused_model
    assert engine.state().loaded
    await lane.claim("someone-else")
    assert engine.state().loaded is None
    for result in (first, second):
        for output in result.outputs:
            output.path.unlink(missing_ok=True)
    await engine.stop()


# ---------------------------------------------------------------- routes


@pytest.fixture
def demo(config: Config, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_COMFY_INSTALL_SECONDS", "0.01")
    config.fake_providers = True
    config.fake_hw = "desktop-rtx4060-8gb"
    app = create_app(config)
    with TestClient(app, base_url=BASE_URL, headers=AUTH) as client:
        yield client


def _engine(client: TestClient, engine_id: str = "comfyui") -> dict[str, Any]:
    engines = {e["id"]: e for e in client.get("/api/engines").json()}
    assert list(engines) == ["comfyui", "sdcpp", "llamacpp"]  # llama.cpp: M6.7
    return engines[engine_id]  # type: ignore[no-any-return]


def test_engine_life_cycle_through_the_api(demo: TestClient) -> None:
    engine = _engine(demo)
    assert engine["status"] == "missing"
    assert engine["plan"] == "ComfyUI v0.45.0 · PyTorch 2.14.1 for CUDA 13.0"
    assert engine["install_bytes"] == 7 * GIB
    assert engine["flags"] == ["--vram-headroom", "0.5", "--fast", "fp8_matrix_mult"]
    queued = demo.post("/api/engines/comfyui/install")
    assert queued.status_code == 202 and queued.json()["install_job_id"]
    wait_until(lambda: _engine(demo)["status"] == "installed")
    job = demo.get(f"/api/jobs/{queued.json()['install_job_id']}").json()
    assert job["state"] == "succeeded" and job["kind"] == "engine.install"
    assert demo.post("/api/engines/comfyui/install").json()["status"] == "installed"  # once

    started = demo.post("/api/engines/comfyui/start").json()
    assert started["status"] == "running" and started["dynamic_vram"] is True
    assert demo.post("/api/engines/comfyui/release").json()["loaded"] is None
    assert demo.post("/api/engines/comfyui/stop").json()["status"] == "installed"
    assert demo.delete("/api/engines/comfyui").status_code == 204
    assert _engine(demo)["status"] == "missing"


def test_local_generation_end_to_end(demo: TestClient) -> None:
    services: Services = demo.app.state.services  # type: ignore[attr-defined]
    model = next(m for m in demo.get("/api/models").json() if m["id"] == "z-image-turbo")
    assert model["available"] is False
    demo.post("/api/engines/comfyui/install")
    wait_until(lambda: _engine(demo)["status"] == "installed")
    mark_installed(services, "z-image-turbo", "gguf-q6_k")
    response = demo.post(
        "/api/generations",
        json={"model": "z-image-turbo", "mode": "image", "prompt": "a red kite", "seed": 7,
              "params": {"aspect": "16:9", "steps": 4}},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    [queued] = response.json()

    def settled() -> dict[str, Any] | None:
        body = demo.get(f"/api/generations/{queued['id']}").json()
        return body if body["status"] in {"succeeded", "failed", "cancelled"} else None

    done = wait_until(settled, timeout=30)
    assert done["status"] == "succeeded", done
    assert done["asset"]["width"] / done["asset"]["height"] == pytest.approx(1344 / 768, rel=0.03)
    assert _engine(demo)["loaded"] == "z-image-turbo/gguf-q6_k"
    # A second generation finds the model still loaded: the job claims the GPU
    # lane under the engine's name, never as "local" (which would release it).
    again = demo.post(
        "/api/generations",
        json={"model": "z-image-turbo", "mode": "image", "prompt": "a blue kite", "seed": 8,
              "params": {"aspect": "1:1", "steps": 4}},
    ).json()[0]  # fmt: skip
    queued = again
    wait_until(lambda: settled() is not None, timeout=30)
    engine = _engine(demo)
    assert (engine["runs"], engine["loads"]) == (2, 1)
    demo.post("/api/engines/comfyui/stop")


def test_install_needs_disk_space(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import framestudio.api.engines_api as engines_api

    class Usage:
        free = 1024**3

    monkeypatch.setattr(engines_api.shutil, "disk_usage", lambda _path: Usage())
    response = authed.post("/api/engines/comfyui/install")
    assert response.status_code == 507
    assert "needs about" in response.json()["detail"]
    github = next(c for c in authed.get("/api/connections").json() if c["provider"] == "github")
    assert github["enabled"] is False  # nothing was switched on


def test_engines_need_the_token(client: TestClient) -> None:
    assert client.get("/api/engines").status_code == 401
    assert client.post("/api/engines/comfyui/install").status_code == 401


def test_unknown_engine_is_404(authed: TestClient) -> None:
    assert authed.post("/api/engines/nope/start").status_code == 404


# ---------------------------------------------------------------- benchmark (M3.6)


@pytest.mark.anyio
async def test_benchmark_runs_on_the_stand_in(
    comfy: tuple[Services, ComfyEngine, ComfyProvider], tmp_path: Path
) -> None:
    from framestudio.engines.comfyui import bench

    services, _engine, _provider = comfy
    for variant in ("gguf-q4_k_m", "bf16"):
        mark_installed(services, "z-image-turbo", variant)
    entry = await bench.bench_model(
        services, "z-image-turbo", ["gguf-q4_k_m", "bf16"], "bf16", 2, tmp_path, say=lambda _: None
    )
    rows = entry["variants"]
    q4 = rows["gguf-q4_k_m"]
    assert q4["runs"] == 2 and q4["error"] is None
    assert q4["cold_s"] > 0 and q4["warm_s"] > 0 and q4["step_s"] > 0
    assert q4["similarity"] is not None and rows["bf16"]["similarity"] is None
    assert entry["settings"] == {"aspect": "1:1", "steps": 8, "runs": 2, "seed": 1234}
    assert bench.pick(rows, "bf16") in rows
    results = tmp_path / "benchmarks.yaml"
    bench.save("test-gpu-6gb", {"tier": "6gb"}, "z-image-turbo", entry, results)
    saved = yaml.safe_load(results.read_text())
    assert saved["machines"]["test-gpu-6gb"]["models"]["z-image-turbo"]["reference"] == "bf16"


def test_pick_takes_the_fastest_close_enough_variant() -> None:
    from framestudio.engines.comfyui.bench import pick

    rows = {
        "bf16": {"warm_s": 60.0, "download_gb": 20, "similarity": None, "error": None},
        "fp8": {"warm_s": 25.0, "download_gb": 12, "similarity": 0.93, "error": None},
        "q4": {"warm_s": 20.0, "download_gb": 9, "similarity": 0.85, "error": None},  # drifts
        "q6": {"warm_s": 24.0, "download_gb": 11, "similarity": 0.92, "error": None},
        "q8": {"warm_s": None, "download_gb": 15, "similarity": None, "error": "out_of_memory"},
    }
    assert pick(rows, "bf16") == "q6"  # q4 is faster but drifts from the reference
    rows["fp8"]["warm_s"] = 23.5  # within 5% of the fastest: equal, the smaller download wins
    assert pick(rows, "bf16") == "q6"
    rows["fp8"]["download_gb"] = 10
    assert pick(rows, "bf16") == "fp8"
    rows["bf16"]["warm_s"] = 23.0  # the reference itself can win, if it is also the smallest
    assert pick(rows, "bf16") == "fp8"
    assert pick({"x": {"warm_s": None, "error": "oom", "download_gb": 1}}, None) is None


def test_the_catalog_follows_the_benchmark() -> None:
    """For every machine benchmarked (local_models/benchmarks.yaml), the
    variant curated for its tier is the one ``pick`` chooses, and only it."""
    from framestudio.engines.comfyui.bench import RESULTS, pick

    data = yaml.safe_load(RESULTS.read_text(encoding="utf-8"))
    catalog, local = load_catalog(), local_catalog()
    checked = 0
    for machine in data["machines"].values():
        tier = machine["machine"]["tier"]
        for model_id, entry in machine["models"].items():
            spec = catalog.get(model_id)
            assert spec is not None and spec.local_model is not None
            winner = pick(entry["variants"], entry["reference"])
            assert winner is not None, model_id
            variants = local.models[spec.local_model].variants
            curated = [v for v, variant in variants.items() if tier in variant.curated_on]
            assert curated == [winner], (model_id, tier, curated, winner)
            checked += 1
    assert checked
