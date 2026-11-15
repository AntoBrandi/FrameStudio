"""M3.7: hardware reports (hw-reports/) and the smoke run that writes them."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from framestudio.app import create_app
from framestudio.catalog import load_catalog
from framestudio.config import Config
from framestudio.engines.comfyui.engine import ComfyEngine
from framestudio.engines.comfyui.provider import ComfyProvider
from framestudio.engines.smoke import matrix, smoke
from framestudio.hardware import tier_for
from framestudio.local_models import local_catalog
from framestudio.local_models import reports as hw
from framestudio.local_models.timings import Timings
from framestudio.services import Services

from .comfy_fixtures import fake_engine, mark_installed

COMMITTED = sorted(p for p in hw.REPORTS.glob("*.json") if p.name != "schema.json")


def test_the_schema_file_is_current() -> None:
    """Contributors validate against hw-reports/schema.json; it is the model's."""
    on_disk = json.loads((hw.REPORTS / "schema.json").read_text(encoding="utf-8"))
    assert on_disk == hw.schema(), "rewrite it: uv run python -m framestudio.local_models.reports"


def test_the_test_machines_have_reports() -> None:
    sources = {hw.load(p).source for p in COMMITTED}
    tiers = {hw.load(p).machine.tier for p in COMMITTED if hw.load(p).source == "test-machine"}
    assert "test-machine" in sources and "6gb" in tiers


@pytest.mark.parametrize("path", COMMITTED, ids=[p.stem for p in COMMITTED])
def test_committed_reports_follow_the_schema(path: Path) -> None:
    report = hw.load(path)  # validates
    assert path.stem == report.id
    machine = report.machine
    assert tier_for(machine.accelerator, machine.vram_gb, machine.accelerator == "mps") == (
        machine.tier
    )
    catalog, local = load_catalog(), local_catalog()
    for run in report.runs:
        spec = catalog.get(run.model)
        assert spec is not None and spec.local_model == run.local_model, run.model
        assert run.variant in local.models[run.local_model].variants
        assert run.mode in spec.modes
    for skip in report.skipped:
        assert skip.variant in local.models[skip.local_model].variants
    sizes = [(r.local_model, r.variant, r.width, r.height, r.frames) for r in report.runs]
    assert len(sizes) == len(set(sizes)), "one run per variant and size"
    text = path.read_text(encoding="utf-8")
    assert "/home/" not in text and "/Users/" not in text and "\\Users\\" not in text


@pytest.mark.parametrize("path", COMMITTED, ids=[p.stem for p in COMMITTED])
def test_a_report_covers_its_tiers_matrix(path: Path) -> None:
    """Every variant curated for the report's tier was run or is listed with
    the reason (re-run the smoke when curation changes)."""
    report = hw.load(path)
    local = local_catalog()
    covered = {(r.local_model, r.variant) for r in report.runs} | {
        (s.local_model, s.variant) for s in report.skipped
    }
    curated = {
        (model_id, variant_id)
        for model_id, model in local.models.items()
        for variant_id, variant in model.variants.items()
        if report.machine.tier in variant.curated_on
    }
    assert curated <= covered, sorted(curated - covered)


@pytest.mark.parametrize("path", COMMITTED, ids=[p.stem for p in COMMITTED])
def test_what_ran_on_a_machine_is_not_rated_wont_fit_there(path: Path) -> None:
    """The catalog's needs agree with the measurements: a variant that ran on
    a reported machine (in its report or the format benchmark) fits there."""
    from framestudio.engines.comfyui.bench import RESULTS
    from framestudio.hardware import GPU, HardwareProfile, finish
    from framestudio.local_models.fit import rate
    from framestudio.local_models.timings import benchmark_rows

    report = hw.load(path)
    machine = report.machine
    gpu = None
    if machine.gpu is not None:
        gpu = GPU(
            vendor=machine.vendor or "other",
            name=machine.gpu,
            vram_gb=machine.vram_gb,
            compute_capability=machine.compute_capability,
            driver=machine.driver,
        )
    profile = finish(
        HardwareProfile(
            accelerator=machine.accelerator,
            gpu=gpu,
            gpus=[gpu] if gpu else [],
            vram_gb=machine.vram_gb,
            unified_memory=machine.accelerator == "mps",
            ram_gb=machine.ram_gb,
            disk_free_gb=500,
            os="linux",
            detected_tier=machine.tier,
            tier=machine.tier,
            tags=[],
        )
    )
    ran = {(r.local_model, r.variant) for r in report.runs if r.ok}
    ran |= {(m.local_model, m.variant) for m in benchmark_rows(load_catalog(), RESULTS)
            if m.source == report.id}  # fmt: skip
    local = local_catalog()
    wrong = {
        f"{model}/{variant}: {fit.reason}"
        for model, variant in ran
        if (fit := rate(local.models[model].variants[variant], profile)).rating == "wont_fit"
    }
    assert not wrong


def test_errors_lose_home_folders() -> None:
    assert hw.scrub("No file /home/ana/models/x.gguf") == "No file ~/models/x.gguf"
    assert hw.scrub("at /Users/bo/FrameStudio/a") == "at ~/FrameStudio/a"
    assert hw.scrub(r"C:\Users\Cy\FrameStudio\b") == r"~\FrameStudio\b"


def _run(variant: str, width: int = 1024, **extra: object) -> hw.ReportRun:
    body = {"engine": "comfyui", "model": "z-image-turbo", "local_model": "z-image-turbo",
            "variant": variant,
            "mode": "image", "settings": {}, "width": width, "height": 1024, "frames": 1,
            "steps": 8, "runs": 1, "warm_s": 10.0, **extra}  # fmt: skip
    return hw.ReportRun.model_validate(body)


def _report(runs: list[hw.ReportRun], skipped: list[hw.ReportSkip] | None = None) -> hw.HwReport:
    return hw.HwReport(
        id="test-gpu-6gb",
        date="2026-11-15",
        source="community",
        machine=hw.ReportMachine(
            gpu="Test GPU", vram_gb=6, accelerator="cuda", tier="6gb", os="Linux", ram_gb=32
        ),
        software=hw.ReportSoftware(framestudio="0", engines={"comfyui": "v0.45.0"}, python="3.13"),
        runs=runs,
        skipped=skipped or [],
    )


def test_a_run_needs_a_time_or_an_error() -> None:
    with pytest.raises(ValueError, match="cold_s or warm_s"):
        _run("int8", warm_s=None)
    assert _run("int8", warm_s=None, error="out_of_memory: x").ok is False
    assert _run("int8").ok is True


def test_a_new_run_replaces_only_what_it_covers(tmp_path: Path) -> None:
    old = _report(
        [_run("int8"), _run("bf16")],
        [
            hw.ReportSkip(
                local_model="z-image-turbo", variant="fp8", reason="Not downloaded on this machine."
            )
        ],
    )
    new = _report([_run("fp8", warm_s=20.0), _run("int8", warm_s=12.0)])
    merged = hw.merge(old, new)
    assert {(r.variant, r.warm_s) for r in merged.runs} == {
        ("int8", 12.0),
        ("bf16", 10.0),
        ("fp8", 20.0),
    }
    assert merged.skipped == []
    path = hw.write(merged, tmp_path)
    assert path.name == "test-gpu-6gb.json" and hw.load(path) == merged
    assert hw.load_all(tmp_path, tmp_path / "missing") == [merged]


# ---------------------------------------------------------------- the smoke run


@pytest.fixture
def services(tmp_path: Path) -> Iterator[Services]:
    config = Config(
        data_dir=tmp_path / "data",
        token="t" * 32,
        ui_dist=tmp_path / "ui",
        fake_hw="laptop-rtx3060-6gb",
        hw_reports=tmp_path / "reports",
    )
    app = create_app(config)
    yield app.state.services
    app.state.services.db.dispose()


@pytest.fixture
async def engine(services: Services) -> AsyncIterator[ComfyEngine]:
    comfy = fake_engine(services)
    services.engines[comfy.id] = comfy
    services.providers[comfy.id] = ComfyProvider(services, comfy)
    try:
        yield comfy
    finally:
        await comfy.stop()


def test_the_matrix_is_this_tiers_curated_variants(services: Services) -> None:
    mark_installed(services, "z-image-turbo", "int8")
    plan = {(p.local_model, p.variant): p.skip for p in matrix(services)}
    assert plan[("z-image-turbo", "int8")] == "ComfyUI is not installed."
    services.engines["comfyui"] = fake_engine(services)
    services.providers["comfyui"] = ComfyProvider(services, services.engines["comfyui"])  # type: ignore[arg-type]
    plan = {(p.local_model, p.variant): p.skip for p in matrix(services)}
    assert plan[("z-image-turbo", "int8")] is None  # runs, on ComfyUI (the laptop is CUDA)
    assert {p.engine for p in matrix(services, ["z-image-turbo"])} == {"comfyui"}
    assert plan[("sdxl-base", "fp16")] == "Not downloaded on this machine."
    assert plan[("birefnet", "default")] == "No local workflow for it yet."
    assert "llama.cpp" in (plan[("gemma-4-e4b", "gguf-q4_k_m")] or "")
    assert ("z-image-turbo", "bf16") not in plan  # curated for other tiers
    only = matrix(services, ["z-image-turbo"])
    assert [(p.local_model, p.variant) for p in only] == [("z-image-turbo", "int8")]
    exact = matrix(services, variants=["z-image-turbo/bf16"])
    assert [(p.variant, p.skip) for p in exact] == [("bf16", "Not downloaded on this machine.")]


@pytest.mark.anyio
async def test_smoke_on_the_stand_in_writes_a_report(
    services: Services, engine: ComfyEngine, tmp_path: Path
) -> None:
    for model, variant in (("z-image-turbo", "int8"), ("wan2.2-ti2v-5b", "fp8")):
        mark_installed(services, model, variant)
    plan = matrix(services, ["z-image-turbo", "wan2.2-ti2v-5b", "sdxl"])
    report = await smoke(services, plan, 2, tmp_path / "out", "community", say=lambda _: None)

    assert report.id == "rtx-3060-laptop-gpu-6gb" and report.machine.tier == "6gb"
    assert report.software.engines == {"comfyui": "v0.45.0"} and report.engine_start_s
    assert {r.engine for r in report.runs} == {"comfyui"}
    image = [r for r in report.runs if r.local_model == "z-image-turbo"]
    [still] = image
    assert (still.width, still.height, still.steps, still.runs) == (1024, 1024, 8, 2)
    assert still.cold_s and still.warm_s and still.step_s and still.error is None
    clips = [r for r in report.runs if r.local_model == "wan2.2-ti2v-5b"]
    assert [(r.settings["resolution"], r.width, r.frames) for r in clips] == [
        ("480p", 832, 49),
        ("720p", 1280, 49),
    ]  # the default first, then the other resolution
    assert clips[0].cold_s and clips[1].cold_s is None and clips[1].warm_s
    assert [s.local_model for s in report.skipped] == ["sdxl-base"]

    saved = hw.write(report, tmp_path / "reports")
    assert hw.load(saved) == report
    # What it measured is what the estimates and badges use now.
    timings = Timings.load(services.local_catalog, services.catalog, [tmp_path / "reports"])
    profile = services.hardware.profile()
    verified, estimate = timings.for_variant("z-image-turbo", "int8", profile)
    assert verified[0].here and estimate is not None and estimate.basis == "this_machine"
    assert estimate.seconds == still.warm_s
