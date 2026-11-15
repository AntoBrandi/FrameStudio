"""M3.8: stable-diffusion.cpp — the build per machine, the installer, the
engine on its stand-in, the requests it is sent (goldens), and the router
that picks the engine and variant per machine (cpu, vulkan, apple, cuda)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from PIL import Image

from framestudio.app import create_app
from framestudio.config import Config
from framestudio.connections.service import ConnectionUpdate
from framestudio.engines.base import EngineRun
from framestudio.engines.local import LocalEnginesProvider, choose, options
from framestudio.engines.sdcpp.engine import OutOfMemory, SdcppEngine, is_out_of_memory
from framestudio.engines.sdcpp.install import install_sdcpp, safe_unzip
from framestudio.engines.sdcpp.plan import (
    Build,
    InstallPlan,
    install_plan,
    server_args,
    vulkan_devices,
)
from framestudio.engines.sdcpp.provider import SdcppProvider, fit_size
from framestudio.hardware import simulated_profiles
from framestudio.jobs.base import JobContext, JobError
from framestudio.local_models.reports import HwReport
from framestudio.local_models.timings import Timings
from framestudio.providers.base import GenerationRequest, ProviderError
from framestudio.services import Services

from .comfy_fixtures import fake_engine, fake_sdcpp, mark_installed
from .conftest import TOKEN

PROFILES = simulated_profiles()
GOLDEN = Path(__file__).parent / "golden" / "sdcpp"


def _ctx(services: Services, reports: list[str | None] | None = None) -> JobContext:
    def report(_job: str, _fraction: float, message: str | None) -> None:
        if reports is not None:
            reports.append(message)

    return JobContext("job-1", {}, 1, services, report)


# ---------------------------------------------------------------- the build per machine


def test_each_machine_gets_its_build() -> None:
    plan = install_plan(PROFILES["cpu-only"], (2, 43))
    assert plan.build is not None and (plan.build.os, plan.build.backend) == ("linux", "cpu")
    assert plan.build.bytes == 29_248_439 and len(plan.build.sha256) == 64
    assert "CPU build (29 MB download)" in plan.describe()
    vulkan = install_plan(PROFILES["rx7800xt-vulkan-16gb"])
    assert vulkan.build is not None and vulkan.build.backend == "vulkan"
    assert install_plan(PROFILES["m3-pro-18gb"]).build.backend == "metal"  # type: ignore[union-attr]
    nvidia = install_plan(PROFILES["laptop-rtx3060-6gb"], (2, 43))
    assert nvidia.build.backend == "vulkan" and "ComfyUI is usually faster" in nvidia.note  # type: ignore[union-attr,operator]
    old = install_plan(PROFILES["cpu-only"], (2, 39))
    assert old.build is None and "glibc 2.43" in (old.note or "")
    arm = PROFILES["cpu-only"].model_copy(update={"arch": "aarch64"})
    assert install_plan(arm, (2, 43)).build is None


def test_server_arguments() -> None:
    cpu = server_args(PROFILES["cpu-only"], None, port=1234, models=Path("/m"))
    assert cpu == ["--listen-ip", "127.0.0.1", "--listen-port", "1234", "--model-dir", "/m",
                   "--backend", "cpu"]  # fmt: skip
    build = install_plan(PROFILES["rx7800xt-vulkan-16gb"]).build
    gpu = server_args(PROFILES["rx7800xt-vulkan-16gb"], build, port=1, models=Path("/m"))
    assert "--backend" not in gpu and gpu[:2] == ["--listen-ip", "127.0.0.1"]  # auto-fit picks


LISTING = """ggml_vulkan: Found 2 Vulkan devices:
ggml_vulkan: 0 = AMD Radeon Graphics (RADV RENOIR) (radv) | uma: 1 | rebar: 1 | fp16: 1
ggml_vulkan: 1 = AMD Radeon RX 7800 XT (RADV NAVI32) (radv) | uma: 0 | rebar: 1 | fp16: 1
Vulkan0\tAMD Radeon Graphics (RADV RENOIR)
"""


def test_vulkan_devices_and_where_pictures_are_decoded() -> None:
    """Vulkan finding only integrated GPUs decodes on the CPU (a Radeon
    Renoir's driver corrupted FLUX.2's decoder at 1024x1024); no Vulkan
    device at all runs on the CPU; a discrete GPU is left to auto-fit."""
    devices = vulkan_devices(LISTING)
    assert [(d.name, d.integrated) for d in devices] == [
        ("AMD Radeon Graphics", True),
        ("AMD Radeon RX 7800 XT", False),
    ]
    profile = PROFILES["rx7800xt-vulkan-16gb"]
    build = install_plan(profile).build

    def tail(vulkan: Any) -> list[str]:
        return server_args(profile, build, port=1, models=Path("/m"), vulkan=vulkan)[6:]

    assert tail(devices) == []  # a discrete GPU: auto-fit
    assert tail(devices[:1]) == ["--backend", "vae=cpu"]
    assert tail([]) == ["--backend", "cpu"]
    assert tail(None) == []  # not probed (yet)


# ---------------------------------------------------------------- installing


def _zip(entries: dict[str, bytes], top: str = "sd-master-test") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(f"{top}/{name}" if top else name)
            info.external_attr = (0o755 if name == "sd-server" else 0o644) << 16
            archive.writestr(info, data)
    return out.getvalue()


def test_unzip_flattens_and_refuses_escapes(tmp_path: Path) -> None:
    written = safe_unzip(_zip({"sd-server": b"x", "lib/libggml.so": b"yy"}), tmp_path / "bin")
    assert written == 3
    assert (tmp_path / "bin" / "sd-server").stat().st_mode & 0o111
    assert (tmp_path / "bin" / "lib" / "libggml.so").read_bytes() == b"yy"
    with pytest.raises(JobError, match="Refused"):
        safe_unzip(_zip({"../evil": b"x"}, top=""), tmp_path / "bin2")
    assert not (tmp_path / "evil").exists()


@pytest.fixture
def github(tmp_path: Path) -> Iterator[tuple[Services, list[str], dict[str, bytes]]]:
    """An app whose GitHub answers from ``assets`` (a release URL redirects
    to the asset host, as GitHub does); requested URLs are recorded."""
    assets: dict[str, bytes] = {}
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        name = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "github.com":
            return httpx2.Response(
                302, headers={"location": f"https://release-assets.githubusercontent.com/x/{name}"}
            )
        if name in assets:
            return httpx2.Response(200, content=assets[name])
        return httpx2.Response(404)

    config = Config(
        data_dir=tmp_path / "data", token=TOKEN, ui_dist=tmp_path / "ui", fake_hw="cpu-only"
    )
    app = create_app(config, http_transport=httpx2.MockTransport(handler))
    services = app.state.services
    services.connections.allow_download("github")
    yield services, seen, assets
    services.db.dispose()


def _plan(data: bytes, digest: str | None = None) -> InstallPlan:
    build = Build(
        "linux",
        "x86_64",
        "cpu",
        "sd-test.zip",
        len(data),
        digest or hashlib.sha256(data).hexdigest(),
        len(data),
    )
    return InstallPlan(build, None)


@pytest.mark.anyio
async def test_install_checks_the_pinned_checksum(
    github: tuple[Services, list[str], dict[str, bytes]],
) -> None:
    services, seen, assets = github
    engine = SdcppEngine(services)
    data = _zip({"sd-server": b"#!/bin/sh\n", "libstable-diffusion.so": b"lib"})
    assets["sd-test.zip"] = data
    with pytest.raises(JobError, match="checksum"):
        await install_sdcpp(services, _plan(data, "0" * 64), engine.paths, _ctx(services))
    assert not engine.installed  # nothing counts as installed
    manifest = await install_sdcpp(services, _plan(data), engine.paths, _ctx(services))
    assert engine.installed and manifest["backend"] == "cpu" and manifest["bytes"] == 13
    assert (engine.paths.bin / "sd-server").is_file()
    assert seen[-2].startswith("https://github.com/leejet/stable-diffusion.cpp/releases/")
    assert seen[-1].startswith("https://release-assets.githubusercontent.com/")


@pytest.mark.anyio
async def test_github_switched_off_blocks_the_install(
    github: tuple[Services, list[str], dict[str, bytes]],
) -> None:
    services, seen, assets = github
    await services.connections.update("github", ConnectionUpdate(enabled=False))
    data = _zip({"sd-server": b"x"})
    assets["sd-test.zip"] = data
    with pytest.raises(Exception, match=r"(?i)github"):
        await install_sdcpp(services, _plan(data), SdcppEngine(services).paths, _ctx(services))
    assert seen == []


# ---------------------------------------------------------------- the engine on its stand-in


@pytest.fixture
def services(tmp_path: Path) -> Iterator[Services]:
    config = Config(
        data_dir=tmp_path / "data",
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw="cpu-only",
        hw_reports=tmp_path / "reports",
    )
    app = create_app(config)
    yield app.state.services
    app.state.services.db.dispose()


@pytest.fixture
async def sdcpp(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SdcppProvider]:
    monkeypatch.setenv("FRAMESTUDIO_FAKE_SDCPP_STEP_SECONDS", "0.3")  # polled every 0.25 s
    engine = fake_sdcpp(services)
    services.engines[engine.id] = engine
    provider = SdcppProvider(services, engine)
    services.providers[provider.id] = provider
    mark_installed(services, "z-image-turbo", "gguf-q4_k_m")
    try:
        yield provider
    finally:
        await engine.stop()


def _request(prompt: str = "a red kite", **params: Any) -> GenerationRequest:
    return GenerationRequest(
        mode="image",
        prompt=prompt,
        seed=7,
        model="z-image-turbo",
        params={"aspect": "1:1", "steps": 4, **params},
    )


def _spec(services: Services, model: str = "z-image-turbo") -> Any:
    spec = services.catalog.get(model)
    assert spec is not None
    return spec


@pytest.mark.anyio
async def test_engine_life_cycle_on_the_stand_in(services: Services, sdcpp: SdcppProvider) -> None:
    engine = sdcpp.engine
    assert engine.state().status == "installed" and not await engine.health()
    assert "stable-diffusion.cpp master-1104-5dcfa79 · CPU" in (engine.state().version or "")
    await engine.start()
    assert await engine.health() and engine.state().status == "running"
    assert engine.state().flags == ["--backend", "cpu"]

    messages: list[str | None] = []
    job = sdcpp.build(_spec(services), "gguf-q4_k_m", _request(), "p")
    first = await engine.run(job, _ctx(services, messages))
    assert first.reused_model is False and "Loading the model" in messages
    steps = [m for m in messages if m and m.startswith("Step ")]
    assert len(steps) >= 2 and all(m.endswith(" of 4") for m in steps)
    [output] = first.outputs
    with Image.open(output.path) as picture:
        assert picture.size == (256, 256)  # the stand-in draws a quarter of 1024²
    second = await engine.run(job, _ctx(services))
    assert second.reused_model is True  # same selection: no reload
    assert engine.state().runs == 2 and engine.state().loads == 1
    assert engine.state().loaded == "z-image-turbo/gguf-q4_k_m"

    await engine.release()
    assert engine.state().loaded is None
    third = await engine.run(job, _ctx(services))
    assert third.reused_model is False
    await engine.stop()
    assert not await engine.health() and engine.state().status == "installed"


@pytest.mark.anyio
async def test_cancel_errors_and_out_of_memory(services: Services, sdcpp: SdcppProvider) -> None:
    engine = sdcpp.engine
    spec = _spec(services)
    oom = sdcpp.build(spec, "gguf-q4_k_m", _request("force out of memory"), "p")
    with pytest.raises(OutOfMemory):
        await engine.run(oom, _ctx(services))
    with pytest.raises(ProviderError, match="Error while sampling") as caught:
        await engine.run(
            sdcpp.build(spec, "gguf-q4_k_m", _request("force engine error"), "p"), _ctx(services)
        )
    assert caught.value.code == "engine_error"
    # Through the provider, running out of memory becomes advice.
    with pytest.raises(ProviderError) as advice:
        await sdcpp.run_variant(
            spec, "gguf-q4_k_m", _request("force out of memory"), _ctx(services)
        )
    assert advice.value.code == "out_of_memory"
    assert "Out of system memory running Z-Image Turbo (GGUF Q4_K_M)" in advice.value.message

    slow = sdcpp.build(spec, "gguf-q4_k_m", _request(steps=16), "p")  # about 5 s
    task = asyncio.create_task(engine.run(slow, _ctx(services)))
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await engine.health()  # the engine survives a cancelled job
    assert is_out_of_memory("ggml_backend_cpu_buffer_type_alloc_buffer: failed to allocate")
    assert not is_out_of_memory("Error while sampling.")


@pytest.mark.anyio
async def test_a_missing_file_fails_the_load(services: Services, sdcpp: SdcppProvider) -> None:
    job = sdcpp.build(_spec(services), "gguf-q4_k_m", _request(), "p")
    job.workflow["load"]["models"]["vae"] = "vae/missing.safetensors"
    with pytest.raises(ProviderError, match="could not load the model") as caught:
        await sdcpp.engine.run(job, _ctx(services))
    assert caught.value.code == "load_failed"


# ---------------------------------------------------------------- what it is sent


@pytest.mark.parametrize(
    ("model", "variant", "params"),
    [
        ("z-image-turbo", "gguf-q4_k_m", {"aspect": "16:9", "steps": 8}),
        ("flux2-klein-4b", "gguf-q4_k_m", {"aspect": "1:1", "steps": 4}),
        ("sdxl", "fp16", {"aspect": "4:3", "steps": 25}),
    ],
)
def test_requests_match_their_golden(
    services: Services, model: str, variant: str, params: dict[str, Any]
) -> None:
    """The model selection and native request per model (rewrite with
    FRAMESTUDIO_UPDATE_GOLDEN=1)."""
    engine = fake_sdcpp(services)
    provider = SdcppProvider(services, engine)
    spec = _spec(services, model)
    request = GenerationRequest(
        mode="image", prompt="a lighthouse at dusk", seed=42, model=model, params=params
    )
    body = provider.request_for(spec, variant, request)
    path = GOLDEN / f"{model}-{variant}.json"
    if os.environ.get("FRAMESTUDIO_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert body == json.loads(path.read_text(encoding="utf-8"))


def test_sizes_follow_the_recipes_multiple() -> None:
    assert fit_size(1152, 864, 64) == (1152, 832)  # SDXL works in steps of 64
    assert fit_size(1344, 768, 16) == (1344, 768)


def test_sdcpp_files_replace_the_fp8_encoder(services: Services) -> None:
    variant = services.local_catalog.models["z-image-turbo"].variants["gguf-q4_k_m"]
    assert "qwen3-4b-fp8" in variant.files
    assert variant.files_for("sdcpp") == ["zimage-turbo-q4km", "qwen3-4b-bf16", "zimage-vae"]
    assert services.model_library.engine_for(variant) == "sdcpp"  # a CPU-only machine
    assert services.model_library.files_here(variant) == variant.files_for("sdcpp")


# ---------------------------------------------------------------- the router per machine


def _router(tmp_path: Path, profile: str, *installed: tuple[str, str]) -> Services:
    config = Config(
        data_dir=tmp_path / profile,
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw=profile,
        hw_reports=tmp_path / "none",
    )
    services: Services = create_app(config).state.services
    comfy, sd = fake_engine(services), fake_sdcpp(services)
    services.engines.update({comfy.id: comfy, sd.id: sd})
    from framestudio.engines.comfyui.provider import ComfyProvider

    services.providers.update(
        {"comfyui": ComfyProvider(services, comfy), "sdcpp": SdcppProvider(services, sd)}
    )
    for model, variant in installed:
        mark_installed(services, model, variant)
    return services


ROUTES = [
    # A CPU-only machine: stable-diffusion.cpp, the lighter variant.
    ("cpu-only", "z-image-turbo", ("gguf-q4_k_m", "gguf-q8_0"), ("sdcpp", "gguf-q4_k_m")),
    ("cpu-only", "sdxl", ("fp16",), ("sdcpp", "fp16")),
    # Vulkan (AMD, Intel): only stable-diffusion.cpp drives it; the larger that fits.
    ("rx7800xt-vulkan-16gb", "z-image-turbo", ("gguf-q4_k_m", "gguf-q8_0"), ("sdcpp", "gguf-q8_0")),
    ("arc-a770-vulkan-16gb", "flux2-klein-4b", ("gguf-q4_k_m",), ("sdcpp", "gguf-q4_k_m")),
    # Apple Silicon: ComfyUI first, the variant curated for the tier.
    ("m3-pro-18gb", "z-image-turbo", ("gguf-q4_k_m", "gguf-q8_0"), ("comfyui", "gguf-q4_k_m")),
    # NVIDIA: ComfyUI, the curated variant.
    ("desktop-rtx4060-8gb", "z-image-turbo", ("gguf-q6_k", "gguf-q4_k_m"),
     ("comfyui", "gguf-q6_k")),
    # A variant only ComfyUI runs is never sent to stable-diffusion.cpp.
    ("rx7800xt-vulkan-16gb", "flux2-dev", ("gguf-q4_k_m",), None),
]  # fmt: skip


@pytest.mark.parametrize(("profile", "model", "installed", "expected"), ROUTES)
def test_the_router_table(
    tmp_path: Path,
    profile: str,
    model: str,
    installed: tuple[str, ...],
    expected: tuple[str, str] | None,
) -> None:
    local_model = {"sdxl": "sdxl-base"}.get(model, model)
    services = _router(tmp_path, profile, *((local_model, v) for v in installed))
    spec = services.catalog.get(model)
    assert spec is not None
    option = choose(services, spec)
    assert ((option.engine, option.variant) if option else None) == expected
    services.db.dispose()


def test_a_verified_report_wins_over_the_preference(tmp_path: Path) -> None:
    """On Apple, ComfyUI comes first, unless a report verified the variant on
    stable-diffusion.cpp for the tier and not on ComfyUI."""
    services = _router(tmp_path, "m3-pro-18gb", ("z-image-turbo", "gguf-q4_k_m"))
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    assert choose(services, spec).engine == "comfyui"  # type: ignore[union-attr]
    report = HwReport.model_validate(
        {
            "id": "m3-pro-apple-16gb",
            "date": "2026-11-15",
            "source": "community",
            "machine": {
                "gpu": "Apple M3 Pro",
                "vendor": "apple",
                "vram_gb": 18,
                "accelerator": "mps",
                "tier": "apple-16gb",
                "os": "macOS 26",
                "ram_gb": 18,
            },
            "software": {
                "framestudio": "0.1.0",
                "engines": {"sdcpp": "master-1104-5dcfa79"},
                "python": "3.13",
            },
            "runs": [
                {
                    "engine": "sdcpp",
                    "model": "z-image-turbo",
                    "local_model": "z-image-turbo",
                    "variant": "gguf-q4_k_m",
                    "mode": "image",
                    "settings": {},
                    "width": 1024,
                    "height": 1024,
                    "frames": 1,
                    "steps": 8,
                    "runs": 2,
                    "cold_s": 40.0,
                    "warm_s": 30.0,
                    "step_s": 3.4,
                }
            ],
        }
    )
    services.timings = Timings(services.local_catalog, [report])
    assert choose(services, spec).engine == "sdcpp"  # type: ignore[union-attr]
    services.db.dispose()


def test_availability_names_the_engine_to_install(tmp_path: Path) -> None:
    config = Config(
        data_dir=tmp_path / "d",
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw="cpu-only",
        hw_reports=tmp_path / "none",
    )
    services: Services = create_app(config).state.services
    local = LocalEnginesProvider(services)
    spec = services.catalog.get("z-image-turbo")
    assert spec is not None
    assert local.available(spec) == (
        False,
        "Install the local engine (stable-diffusion.cpp) in Settings › Machine.",
    )
    sd = fake_sdcpp(services)
    services.engines[sd.id] = sd
    services.providers["sdcpp"] = SdcppProvider(services, sd)
    assert local.available(spec) == (False, "Download this model in Settings › Models.")
    mark_installed(services, "z-image-turbo", "gguf-q4_k_m")
    assert local.available(spec) == (True, None)
    assert options(services, spec)[0].engine == "sdcpp"
    services.db.dispose()


@pytest.mark.anyio
async def test_a_still_through_the_composer_path_on_a_cpu_only_machine(
    services: Services, sdcpp: SdcppProvider
) -> None:
    """The catalog's ``local`` provider runs Z-Image Turbo on
    stable-diffusion.cpp here, as it would on ComfyUI elsewhere."""
    local = services.providers["local"]
    spec = _spec(services)
    assert local.available(spec) == (True, None)  # type: ignore[attr-defined]
    estimate = await local.estimate(spec, _request())
    assert estimate.seconds and estimate.seconds > 0
    outputs = await local.generate(_request(), _ctx(services))
    assert len(outputs) == 1 and outputs[0].kind == "image"
    assert sdcpp.engine.state().runs == 1


def test_engine_run_carries_the_selection() -> None:
    run = EngineRun(
        workflow={"load": {"recipe": "z-image-turbo", "models": {}}, "request": {}},
        model="z-image-turbo/gguf-q4_k_m",
        output_prefix="p",
    )
    assert run.workflow["load"]["recipe"] == "z-image-turbo"


def test_a_build_that_does_not_suit_the_machine_says_so(tmp_path: Path) -> None:
    config = Config(
        data_dir=tmp_path / "d",
        token=TOKEN,
        ui_dist=tmp_path / "ui",
        fake_hw="rx7800xt-vulkan-16gb",
        hw_reports=tmp_path / "none",
    )
    services: Services = create_app(config).state.services
    engine = SdcppEngine(services)
    engine.paths.root.mkdir(parents=True)
    engine.paths.manifest.write_text(json.dumps({"engine": "sdcpp", "backend": "cpu"}))
    assert engine.state().message == (
        "This is the CPU build; this machine can use the Vulkan build: remove it and install again."
    )
    engine.paths.manifest.write_text(json.dumps({"engine": "sdcpp", "backend": "vulkan"}))
    assert engine.state().message is None
    services.db.dispose()
