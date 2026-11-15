"""Smoke matrix (plan steps M3.7, M3.8): every variant curated for this
machine's tier, run on the engine this machine runs it with (ComfyUI or
stable-diffusion.cpp, or the one ``--engine`` names), recorded as the
machine's hardware report.

Each variant gets a fresh engine (its start is timed) and runs the model's
default settings ``runs`` times (the first loads the model); a video model
then runs once at each of its other resolutions, which shows how the time
per step grows with the size. Recorded per size: wall times, seconds per
step, peak GPU memory (nvidia-smi) and peak RAM of the engine's process (the
high-water mark is reset between sizes), or the error. Curated variants that
cannot run (no engine, no workflow or recipe yet, not downloaded) are listed
with the reason. ``local_models/reports.py`` describes the report.

    uv run framestudio smoke --data-dir ../.data            # this tier's matrix
    uv run framestudio smoke --dry-run --data-dir ../.data  # what would run
"""

from __future__ import annotations

import datetime as dt
import shutil
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from framestudio.catalog import ModelSpec, validate_params
from framestudio.engines.comfyui.bench import PROMPTS, SEED, GpuWatch, timed_run
from framestudio.local_models.reports import (
    HwReport,
    ReportRun,
    ReportSkip,
    describe,
    report_id,
    scrub,
)
from framestudio.local_models.timings import shape_for
from framestudio.providers.base import GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.engines.local import EngineProvider
    from framestudio.services import Services

#: The request settings a report keeps.
KEPT = ("aspect", "resolution", "duration", "steps")
ENGINE_NAMES = {
    "comfyui": "ComfyUI",
    "sdcpp": "stable-diffusion.cpp",
    "llamacpp": "llama.cpp",
}
#: Engines FrameStudio runs catalog models on (llama.cpp arrives with M6.7).
RUNNABLE = ("comfyui", "sdcpp")


@dataclass
class Planned:
    local_model: str
    variant: str
    spec: ModelSpec | None
    #: The engine it runs (or would run) on; None when no engine can.
    engine: str | None = None
    #: Why it is not run (None: it runs).
    skip: str | None = None


def matrix(
    services: Services,
    only: list[str] | None = None,
    variants: list[str] | None = None,
    engine: str | None = None,
) -> list[Planned]:
    """What the smoke run covers here: every variant curated for this tier
    (of the ``only`` models, local or catalog ids), or exactly ``variants``
    (``model/variant``), each on the engine this machine runs it with, or on
    ``engine``."""
    catalog = services.local_catalog
    tier = services.hardware.profile().tier
    installed = {
        (i.model_id, i.variant_id)
        for i in services.model_library.installs()
        if i.status == "installed"
    }
    present = services.model_library.present()
    specs: dict[str, ModelSpec] = {}
    for spec in services.catalog.all():
        if spec.local_model and (spec.template or spec.sdcpp):
            specs.setdefault(spec.local_model, spec)
    wanted = {tuple(v.split("/", 1)) for v in variants or []}
    plan = []
    for model_id, model in catalog.models.items():
        spec = specs.get(model_id)
        if only and model_id not in only and (spec is None or spec.id not in only):
            continue
        for variant_id, variant in model.variants.items():
            if wanted:
                if (model_id, variant_id) not in wanted:
                    continue
            elif tier not in variant.curated_on or model.kind == "test":
                continue
            chosen = engine or services.model_library.engine_for(variant)
            item = Planned(model_id, variant_id, spec, chosen if chosen in RUNNABLE else None)
            provider = services.providers.get(chosen or "")
            if item.engine is None:
                names = ", ".join(ENGINE_NAMES.get(e, e) for e in variant.engines)
                item.skip = f"Runs on {names}, which FrameStudio does not run yet."
            elif item.engine not in variant.engines:
                item.skip = f"{ENGINE_NAMES[item.engine]} does not run this variant."
            elif spec is None or provider is None or not provider.supports(spec):  # type: ignore[attr-defined]
                item.skip = (
                    "No local workflow for it yet."
                    if spec is None
                    else f"No {ENGINE_NAMES[item.engine]} recipe for it yet."
                )
                if spec is None:
                    item.engine = None
            elif (model_id, variant_id) not in installed or not all(
                f in present for f in variant.files_for(item.engine)
            ):
                item.skip = "Not downloaded on this machine."
            elif not services.engines[item.engine].installed:  # type: ignore[attr-defined]
                item.skip = f"{ENGINE_NAMES[item.engine]} is not installed."
            plan.append(item)
    return plan


def sizes(spec: ModelSpec) -> list[dict[str, Any]]:
    """The default settings, then (video) each other resolution."""
    mode = spec.modes[0]
    base = validate_params(spec, mode, {})
    out = [base]
    resolution = spec.params.get("resolution")
    if mode == "video" and resolution is not None and resolution.values:
        for value in resolution.values:
            if value != base.get("resolution"):
                out.append(validate_params(spec, mode, {"resolution": value}))
    return out


async def smoke_variant(
    services: Services,
    provider: EngineProvider,
    item: Planned,
    runs: int,
    out_dir: Path,
    say: Callable[[str], None],
) -> tuple[list[ReportRun], float]:
    """Every size of one variant in one fresh engine; the seconds it took to start."""
    spec = item.spec
    engine = provider.engine
    assert spec is not None and item.engine is not None
    mode = cast(Literal["image", "video"], spec.modes[0])
    await engine.stop()
    began = time.monotonic()
    await engine.start()
    started = time.monotonic() - began
    process = engine._process  # the smoke run watches the process itself
    assert process is not None
    watch = GpuWatch(process.pid)
    rows: list[ReportRun] = []
    try:
        for index, params in enumerate(sizes(spec)):
            watch.reset()
            count = max(1, runs) if index == 0 else 1
            times: list[float] = []
            steps: list[float] = []
            error = None
            try:
                for n in range(count):
                    request = GenerationRequest(
                        mode=mode,
                        prompt=PROMPTS[mode][n % len(PROMPTS[mode])],
                        seed=SEED,
                        params=params,
                        model=spec.id,
                    )
                    prefix = f"framestudio/smoke/{spec.id}-{item.variant}-{index}-{n}"
                    timed = await timed_run(services, provider, spec, item.variant, request, prefix)
                    times.append(timed.seconds)
                    if timed.step_s is not None:
                        steps.append(timed.step_s)
                    name = f"{item.variant}-{index}-{n}{timed.output.suffix}"
                    target = out_dir / item.engine / spec.id / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(timed.output), target)
                    what = f"{item.variant} {_size(params)}"
                    say(f"  {what} run {n + 1}/{count}: {timed.seconds:.1f} s")
            except ProviderError as exc:
                error = scrub(f"{exc.code}: {exc.message}")[:300]
                say(f"  {item.variant} {_size(params)}: {error}")
            shape = shape_for(spec, mode, params)
            first = index == 0
            rows.append(
                ReportRun(
                    engine=item.engine,  # type: ignore[arg-type]
                    model=spec.id,
                    local_model=item.local_model,
                    variant=item.variant,
                    mode=mode,
                    settings={k: v for k, v in params.items() if k in KEPT},
                    width=shape.width,
                    height=shape.height,
                    frames=shape.frames,
                    steps=shape.steps,
                    runs=len(times),
                    cold_s=round(times[0], 1) if first and times else None,
                    warm_s=_warm(times, first),
                    step_s=round(statistics.median(steps), 2) if steps else None,
                    peak_vram_gb=watch.vram_gb,
                    peak_ram_gb=watch.ram_gb,
                    error=error,
                )
            )
            if error is not None:
                break  # a larger size would fail the same way
    finally:
        await watch.close()
        await engine.stop()
    return rows, round(started, 1)


def _warm(times: list[float], first: bool) -> float | None:
    later = times[1:] if first else times
    return round(statistics.median(later), 1) if later else None


def _size(params: dict[str, Any]) -> str:
    return " ".join(str(params[k]) for k in ("resolution", "aspect", "duration") if k in params)


async def smoke(
    services: Services,
    plan: list[Planned],
    runs: int,
    out_dir: Path,
    source: Literal["test-machine", "rented", "community"],
    say: Callable[[str], None] | None = None,
) -> HwReport:
    """Run ``plan`` and return this machine's report (not yet saved)."""
    say = say or (lambda message: print(message, flush=True))
    rows: list[ReportRun] = []
    skipped: list[ReportSkip] = []
    starts: list[float] = []
    used: set[str] = set()
    for item in plan:
        if item.skip is not None:
            say(f"{item.local_model} / {item.variant}: skipped ({item.skip})")
            skipped.append(
                ReportSkip(
                    engine=item.engine,
                    local_model=item.local_model,  # type: ignore[arg-type]
                    variant=item.variant,
                    reason=item.skip,
                )
            )
            continue
        assert item.engine is not None
        provider: EngineProvider = services.providers[item.engine]  # type: ignore[assignment]
        say(f"{item.local_model} / {item.variant} on {ENGINE_NAMES[item.engine]}")
        runs_of_item, started = await smoke_variant(services, provider, item, runs, out_dir, say)
        rows += runs_of_item
        starts.append(started)
        used.add(item.engine)
    versions: dict[str, str | None] = {}
    torch = None
    for engine_id in sorted(used):
        manifest = services.engines[engine_id].manifest() or {}  # type: ignore[attr-defined]
        if engine_id == "comfyui":
            versions[engine_id] = (manifest.get("comfyui") or {}).get("version")
            torch = manifest.get("torch")
        else:
            versions[engine_id] = manifest.get("release")
    machine, software = describe(services, versions, torch)
    return HwReport(
        id=report_id(services.hardware.profile()),
        date=dt.date.today().isoformat(),
        source=source,
        machine=machine,
        software=software,
        engine_start_s=round(statistics.median(starts), 1) if starts else None,
        runs=rows,
        skipped=skipped,
    )
