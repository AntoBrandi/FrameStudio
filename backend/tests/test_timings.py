"""M3.7: time estimates from measured timings (local_models/timings.py)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from framestudio.catalog import load_catalog
from framestudio.hardware import simulated_profiles
from framestudio.local_models import local_catalog
from framestudio.local_models.reports import (
    HwReport,
    ReportMachine,
    ReportRun,
    ReportSoftware,
)
from framestudio.local_models.timings import (
    Measurement,
    Shape,
    Timings,
    benchmark_rows,
    default_shape,
    shape_for,
)

LOCAL = local_catalog()
PROFILES = simulated_profiles()
LAPTOP = PROFILES["laptop-rtx3060-6gb"]  # "NVIDIA GeForce RTX 3060 Laptop GPU", 6gb
DESKTOP = PROFILES["desktop-rtx4060-8gb"]
GPU = "NVIDIA GeForce RTX 3060 Laptop GPU"
IMAGE = Shape("image", 1024, 1024, 1, 8)
CLIP_480 = Shape("video", 832, 480, 49, 20)
CLIP_720 = Shape("video", 1280, 704, 49, 20)


def _m(variant: str, shape: Shape, warm: float, step: float | None, cold: float | None = None,
       *, model: str = "z-image-turbo", gpu: str | None = GPU, tier: Any = "6gb",
       source: str = "laptop", engine: str = "comfyui") -> Measurement:  # fmt: skip
    return Measurement(source, engine, gpu, tier, model, variant, shape, cold, warm, step)


def test_the_simulated_laptop_is_the_measured_one() -> None:
    assert LAPTOP.gpu is not None and LAPTOP.gpu.name == GPU and LAPTOP.tier == "6gb"


def test_same_machine_same_size_is_the_measured_time() -> None:
    timings = Timings(LOCAL, measurements=[_m("int8", IMAGE, 13.2, 1.1, cold=15.7)])
    estimate = timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP)
    assert estimate is not None
    assert estimate.seconds == 13.2 and estimate.basis == "this_machine"
    assert estimate.note == "Measured on this machine."
    # Loading the model adds the first run's extra time; four pictures four times the work.
    assert timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP, loaded=False).seconds == 15.7  # type: ignore[union-attr]
    assert timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP, count=4).seconds == 52.8  # type: ignore[union-attr]


def test_steps_and_size_scale_the_time() -> None:
    timings = Timings(LOCAL, measurements=[_m("int8", IMAGE, 13.2, 1.1)])
    # 8 steps x 1.1 s = 8.8 s of sampling; the other 4.4 s is encoding and decoding.
    four = timings.estimate("z-image-turbo", "int8", IMAGE._replace(steps=4), LAPTOP)
    assert four is not None and four.seconds == pytest.approx(4.4 + 4 * 1.1, abs=0.05)
    # One size measured: everything scales with the pixels (16:9 is 1344x768).
    wide = shape_for(load_catalog().get("z-image-turbo"), "image", {"aspect": "16:9", "steps": 8})  # type: ignore[arg-type]
    ratio = 1344 * 768 / 1024**2
    got = timings.estimate("z-image-turbo", "int8", wide, LAPTOP)
    assert got is not None and got.seconds == pytest.approx(13.2 * ratio, abs=0.05)


def test_two_sizes_give_how_steps_grow_with_the_work() -> None:
    # 2.25x the pixels and 2.7x the time per step: attention grows faster than the picture.
    rows = [
        _m("fp8", CLIP_480, 121.6, 5.0, cold=124.8, model="wan2.2-ti2v-5b"),
        _m("fp8", CLIP_720, 340.0, 13.5, model="wan2.2-ti2v-5b"),
    ]
    timings = Timings(LOCAL, measurements=rows)
    at_720 = timings.estimate("wan2.2-ti2v-5b", "fp8", CLIP_720, LAPTOP)
    assert at_720 is not None and at_720.seconds == 340.0  # the nearest measurement wins
    # Five seconds at 480p (121 frames) is nearest the 720p run in work; the
    # time per step grows by the power the two sizes show, the rest linearly.
    five = CLIP_480._replace(frames=121)
    ratio = five.work / CLIP_720.work
    k = math.log(13.5 / 5.0) / math.log(CLIP_720.work / CLIP_480.work)
    expected = (340.0 - 20 * 13.5) * ratio + 20 * 13.5 * ratio**k
    got = timings.estimate("wan2.2-ti2v-5b", "fp8", five, LAPTOP)
    assert got is not None and got.seconds == pytest.approx(expected, abs=0.1)
    assert got.seconds > 340.0 * ratio  # faster than linear growth
    # One size only: linear.
    timings = Timings(LOCAL, measurements=rows[:1])
    linear = timings.estimate("wan2.2-ti2v-5b", "fp8", CLIP_720, LAPTOP)
    assert linear is not None and linear.seconds == pytest.approx(
        121.6 * CLIP_720.work / CLIP_480.work, abs=0.1
    )


def test_another_tier_is_scaled_by_the_tier_speeds() -> None:
    timings = Timings(LOCAL, measurements=[_m("int8", IMAGE, 14.0, 1.2)])
    estimate = timings.estimate("z-image-turbo", "int8", IMAGE, DESKTOP)
    speeds = {t: f.speed for t, f in LOCAL.tier_floors.items()}
    assert estimate is not None and estimate.basis == "other_tier"
    assert estimate.seconds == pytest.approx(14.0 * speeds["6gb"] / speeds["8gb"], abs=0.05)
    assert estimate.note == "Scaled from RTX 3060 Laptop (6 GB GPU) until this tier has a report."
    # A machine of the same tier is used as measured.
    other = _m(
        "int8", IMAGE, 10.0, 0.9, gpu="NVIDIA GeForce RTX 3070 Laptop GPU", tier="8gb", source="b"
    )
    timings = Timings(LOCAL, measurements=[_m("int8", IMAGE, 14.0, 1.2), other])
    estimate = timings.estimate("z-image-turbo", "int8", IMAGE, DESKTOP)
    assert estimate is not None and estimate.basis == "this_tier" and estimate.seconds == 10.0


def test_the_closest_measurement_wins() -> None:
    rows = [
        _m("gguf-q6_k", IMAGE, 30.6, 3.1),  # another format, this machine
        _m("int8", IMAGE, 9.0, 0.8, gpu="NVIDIA GeForce RTX 4090", tier="24gb", source="b"),
        _m("int8", IMAGE, 13.2, 1.1),
    ]
    timings = Timings(LOCAL, measurements=rows)
    assert timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP).seconds == 13.2  # type: ignore[union-attr]
    # The same variant on another tier beats another format here.
    timings = Timings(LOCAL, measurements=rows[:2])
    scaled = timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP)
    assert scaled is not None and scaled.basis == "other_tier" and scaled.seconds == 31.5
    # Only another format measured: used, and said so.
    timings = Timings(LOCAL, measurements=rows[:1])
    other = timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP)
    assert other is not None and other.basis == "other_variant"
    assert other.measured_variant == "gguf-q6_k" and "GGUF Q6_K" in other.note
    # Of several other formats, the one curated for this tier stands in.
    rows = [rows[0], _m("bf16", IMAGE, 24.8, 2.2), _m("int8", IMAGE, 13.2, 1.1)]
    stand_in = Timings(LOCAL, measurements=rows).estimate("z-image-turbo", "fp8", IMAGE, LAPTOP)
    assert stand_in is not None and stand_in.measured_variant == "int8"
    # Nothing of the model in that mode: no estimate.
    assert timings.estimate("flux2-dev", "fp8", IMAGE, LAPTOP) is None
    assert timings.estimate("z-image-turbo", "int8", CLIP_480, LAPTOP) is None


def test_the_engine_start_is_added_when_it_is_not_running() -> None:
    report = _report(engine_start_s=12.0)
    timings = Timings(LOCAL, [report])
    estimate = timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP, loaded=False, running=False)
    assert estimate is not None and estimate.seconds == pytest.approx(15.7 + 12.0)
    assert estimate.note.endswith("Includes starting the local engine and loading the model.")
    cold = timings.estimate("z-image-turbo", "int8", IMAGE, LAPTOP, loaded=False)
    assert cold is not None and cold.note.endswith("Includes loading the model.")


def _report(**extra: Any) -> HwReport:
    return HwReport(
        id="rtx-3060-laptop-gpu-6gb",
        date="2026-11-15",
        source="test-machine",
        machine=ReportMachine(
            gpu=GPU,
            vendor="nvidia",
            vram_gb=6.0,
            accelerator="cuda",
            tier="6gb",
            os="Ubuntu 26.04.1 LTS",
            ram_gb=37.5,
        ),
        software=ReportSoftware(
            framestudio="0.1.0", engines={"comfyui": "v0.45.0"}, python="3.13.18"
        ),
        runs=[
            ReportRun(
                engine="comfyui",
                model="z-image-turbo",
                local_model="z-image-turbo",
                variant="int8",
                mode="image",
                settings={"aspect": "1:1", "steps": 8},
                width=1024,
                height=1024,
                frames=1,
                steps=8,
                runs=2,
                cold_s=15.7,
                warm_s=13.2,
                step_s=1.1,
            ),
            ReportRun(
                engine="comfyui",
                model="wan2.2-ti2v-5b",
                local_model="wan2.2-ti2v-5b",
                variant="fp8",
                mode="video",
                settings={"resolution": "720p"},
                width=1280,
                height=704,
                frames=49,
                steps=20,
                runs=1,
                error="out_of_memory: …",
            ),
        ],
        **extra,
    )


def test_verified_on_lists_the_reports_where_it_ran() -> None:
    timings = Timings(LOCAL, [_report()])
    [seen] = timings.verified("z-image-turbo", "int8", "6gb")
    assert (seen.report, seen.tier, seen.here) == ("rtx-3060-laptop-gpu-6gb", "6gb", True)
    assert timings.verified("z-image-turbo", "int8", "8gb")[0].here is False
    assert timings.verified("wan2.2-ti2v-5b", "fp8", "6gb") == []  # it failed
    assert timings.verified("z-image-turbo", "bf16", "6gb") == []


def test_the_picker_estimate_is_the_default_generation() -> None:
    specs = load_catalog()
    spec = specs.get("z-image-turbo")
    assert spec is not None
    shape = default_shape(spec)
    assert shape == IMAGE
    timings = Timings(LOCAL, [_report()], defaults={"z-image-turbo": shape})
    verified, estimate = timings.for_variant("z-image-turbo", "int8", LAPTOP)
    assert len(verified) == 1 and estimate is not None and estimate.seconds == 13.2
    wan = specs.get("wan2.2-ti2v-5b")
    assert wan is not None and default_shape(wan) == CLIP_480  # drafts: 480p, 2 s


def test_the_benchmark_counts_as_measurements(tmp_path: Any) -> None:
    from framestudio.engines.comfyui.bench import RESULTS

    rows = list(benchmark_rows(load_catalog(), RESULTS))
    q8 = next(r for r in rows if (r.local_model, r.variant) == ("z-image-turbo", "gguf-q8_0"))
    assert q8.shape == IMAGE and q8.gpu == GPU and q8.tier == "6gb"
    assert q8.warm_s is not None and q8.cold_s is not None
    assert list(benchmark_rows(load_catalog(), tmp_path / "missing.yaml")) == []
