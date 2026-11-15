"""How long a local generation takes here (plan step M3.7).

Measured timings come from the hardware reports (``hw-reports/``, written by
``framestudio smoke``) and the format benchmark (``benchmarks.yaml``, M3.6).
Each is one variant at one size on a named machine: wall time of the first run
in a fresh engine (``cold``) and of the runs after (``warm``), and seconds per
sampler step.

An estimate starts from the closest measurement of the same local model:
the same variant before another format of it, this machine before another of
its tier, this tier before another one. From there:

- the time per step scales with the work (width x height x frames), by the
  power two sizes of that variant show on that machine (attention grows faster
  than the picture), linearly when only one size ran; the rest of the run
  (encoding the prompt, decoding, saving) scales linearly;
- steps scale linearly;
- a measurement from another tier is scaled by the tiers' speeds
  (``tier_floors`` in catalog.yaml), until that tier has a report of its own;
- the model's load time (cold minus warm) is added when the engine does not
  hold it, and the engine's start when it is not running.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict

from framestudio.hardware import HardwareProfile, Tier
from framestudio.local_models import LocalCatalog
from framestudio.local_models.reports import HwReport

if TYPE_CHECKING:
    from framestudio.catalog import Catalog, ModelSpec
    from framestudio.config import Config
    from framestudio.paths import DataPaths

Basis = Literal["this_machine", "this_tier", "other_tier", "other_variant"]
ENGINE_NAMES = {"comfyui": "ComfyUI", "sdcpp": "stable-diffusion.cpp"}
#: The per-step exponent of work is kept within these bounds (noise between
#: two sizes must not turn into an absurd extrapolation).
EXPONENT = (0.7, 2.0)
_ALWAYS = ConfigDict(json_schema_serialization_defaults_required=True)


class Shape(NamedTuple):
    """The work a generation asks for."""

    mode: str
    width: int
    height: int
    frames: int
    steps: int

    @property
    def work(self) -> int:
        return self.width * self.height * self.frames


def shape_for(spec: ModelSpec, mode: str, params: dict[str, Any]) -> Shape:
    """The size, frames and steps ``params`` ask of ``spec``'s workflow (as
    the ComfyUI provider binds them)."""
    from framestudio.engines.comfyui.binding import frames_for, size_for, video_size_for

    steps_spec = spec.params.get("steps")
    default_steps = steps_spec.default_for(mode) if steps_spec else None
    steps = int(params.get("steps") or default_steps or 8)
    if mode == "video":
        width, height = video_size_for(params.get("resolution"), params.get("aspect"))
        return Shape(mode, width, height, frames_for(params.get("duration", 2)), steps)
    width, height = size_for(str(params.get("aspect") or "1:1"))
    return Shape(mode, width, height, 1, steps)


def default_shape(spec: ModelSpec) -> Shape:
    """What the composer asks of ``spec`` before anything is changed."""
    from framestudio.catalog import validate_params

    mode = spec.modes[0]
    return shape_for(spec, mode, validate_params(spec, mode, {}))


@dataclass(frozen=True)
class Measurement:
    #: The report id (or the benchmark's machine key).
    source: str
    #: The engine that ran it (M3.8).
    engine: str
    gpu: str | None
    tier: Tier
    local_model: str
    variant: str
    shape: Shape
    cold_s: float | None
    warm_s: float | None
    step_s: float | None

    @property
    def seconds(self) -> float:
        value = self.warm_s if self.warm_s is not None else self.cold_s
        assert value is not None
        return value

    @property
    def load_s(self) -> float:
        """Loading the model: the first run's extra time."""
        if self.cold_s is None or self.warm_s is None:
            return 0.0
        return max(0.0, self.cold_s - self.warm_s)


class TimeEstimate(BaseModel):
    model_config = _ALWAYS

    seconds: float
    basis: Basis
    #: The GPU and tier the timing was measured on.
    measured_on: str | None
    measured_tier: Tier
    #: What it was measured with when ``basis`` is "other_variant".
    measured_variant: str | None
    width: int
    height: int
    frames: int
    steps: int
    #: In plain words, for the composer's estimate.
    note: str


class VerifiedOn(BaseModel):
    """A hardware report in which the variant ran."""

    model_config = _ALWAYS

    report: str
    #: The engine it ran on (M3.8).
    engine: str
    gpu: str | None
    tier: Tier
    date: str
    #: The report's tier is this machine's.
    here: bool


def tier_label(tier: str) -> str:
    if tier == "cpu":
        return "CPU only"
    if tier.startswith("apple-"):
        return f"{tier.removeprefix('apple-').upper().replace('GB', ' GB')} Mac"
    return f"{tier.upper().replace('GB', ' GB')} GPU"


def _short_gpu(name: str | None) -> str:
    if not name:
        return "the CPU"
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD "):
        name = name.removeprefix(prefix)
    return name.split(" with ")[0].removesuffix(" GPU")


def _exponent(rows: list[Measurement]) -> float:
    """How the time per step grows with the work, from the smallest and the
    largest size measured (1 when only one size ran)."""
    timed = [m for m in rows if m.step_s]
    if len(timed) < 2:
        return 1.0
    low = min(timed, key=lambda m: m.shape.work)
    high = max(timed, key=lambda m: m.shape.work)
    if high.shape.work <= low.shape.work:
        return 1.0
    assert low.step_s and high.step_s
    k = math.log(high.step_s / low.step_s) / math.log(high.shape.work / low.shape.work)
    return min(max(k, EXPONENT[0]), EXPONENT[1])


class Timings:
    """Every measured timing, and what they say about this machine."""

    def __init__(
        self,
        catalog: LocalCatalog,
        reports: Iterable[HwReport] = (),
        measurements: Iterable[Measurement] = (),
        defaults: dict[str, Shape] | None = None,
    ) -> None:
        self.catalog = catalog
        self.reports = list(reports)
        rows = [*measurements, *self._from_reports(self.reports)]
        self.measurements = [m for m in rows if self._known(m.local_model, m.variant)]
        self.speeds = {tier: floor.speed for tier, floor in catalog.tier_floors.items()}
        #: What the composer asks of each local model by default (the picker's estimate).
        self.defaults = defaults or {}
        self._starts = {r.id: r.engine_start_s for r in self.reports if r.engine_start_s}

    # ------------------------------------------------------------ loading

    def _from_reports(self, reports: list[HwReport]) -> list[Measurement]:
        rows = []
        for report in reports:
            for run in report.runs:
                if not run.ok:
                    continue
                shape = Shape(run.mode, run.width, run.height, run.frames, run.steps)
                rows.append(
                    Measurement(
                        report.id,
                        run.engine,
                        report.machine.gpu or report.machine.cpu,
                        report.machine.tier,
                        run.local_model,
                        run.variant,
                        shape,
                        run.cold_s,
                        run.warm_s,
                        run.step_s,
                    )
                )
        return rows

    def _known(self, local_model: str, variant: str) -> bool:
        model = self.catalog.models.get(local_model)
        return model is not None and variant in model.variants

    @classmethod
    def load(
        cls,
        catalog: LocalCatalog,
        models: Catalog,
        folders: Iterable[Path],
        benchmarks: Path | None = None,
    ) -> Timings:
        from framestudio.local_models.reports import load_all

        rows = list(benchmark_rows(models, benchmarks)) if benchmarks else []
        defaults: dict[str, Shape] = {}
        for spec in models.all():
            if spec.local_model and spec.template and spec.local_model not in defaults:
                defaults[spec.local_model] = default_shape(spec)
        return cls(catalog, load_all(*folders), rows, defaults)

    # ------------------------------------------------------------ reading

    def verified(self, local_model: str, variant: str, tier: Tier) -> list[VerifiedOn]:
        """The reports in which ``variant`` ran, per engine, this machine's tier first."""
        seen = [
            VerifiedOn(
                report=r.id,
                engine=engine,
                gpu=r.machine.gpu or r.machine.cpu,
                tier=r.machine.tier,
                date=r.date,
                here=r.machine.tier == tier,
            )
            for r in self.reports
            for engine in sorted(
                {
                    run.engine
                    for run in r.runs
                    if run.ok and (run.local_model, run.variant) == (local_model, variant)
                }
            )
        ]
        return sorted(seen, key=lambda v: (not v.here, v.report, v.engine))

    def for_variant(
        self, local_model: str, variant: str, profile: HardwareProfile
    ) -> tuple[list[VerifiedOn], TimeEstimate | None]:
        """The picker's facts about a variant: where it was verified, and how
        long the model's default generation takes with it here (model loaded)."""
        shape = self.defaults.get(local_model)
        estimate = self.estimate(local_model, variant, shape, profile) if shape else None
        return self.verified(local_model, variant, profile.tier), estimate

    def estimate(
        self,
        local_model: str,
        variant: str,
        shape: Shape,
        profile: HardwareProfile,
        *,
        count: int = 1,
        loaded: bool = True,
        running: bool = True,
        engine: str | None = None,
    ) -> TimeEstimate | None:
        """Seconds for ``count`` generations of ``shape`` with ``variant``
        here, or None when nothing of the model was measured in that mode."""
        pool = [
            m
            for m in self.measurements
            if m.local_model == local_model and m.shape.mode == shape.mode
        ]
        if not pool:
            return None
        gpu = profile.gpu.name if profile.gpu else None
        tier = profile.tier

        def closeness(m: Measurement) -> tuple[bool, bool, bool, bool]:
            same_machine = m.tier == tier and m.gpu == gpu
            other_engine = engine is not None and m.engine != engine
            return (other_engine, m.variant != variant, not same_machine, m.tier != tier)

        best = min(closeness(m) for m in pool)
        group = [m for m in pool if closeness(m) == best]
        # Another format stands in: the one curated for this tier first.
        curated = {
            v
            for v, entry in self.catalog.models[local_model].variants.items()
            if tier in entry.curated_on
        }

        def nearness(m: Measurement) -> tuple[bool, float, int]:
            work = abs(math.log(m.shape.work / shape.work))
            return m.variant not in curated, work, abs(m.shape.steps - shape.steps)

        base = min(group, key=nearness)
        same = [m for m in group if (m.source, m.variant) == (base.source, base.variant)]

        ratio = shape.work / base.shape.work
        per_step = base.step_s or base.seconds / base.shape.steps
        rest = max(0.0, base.seconds - base.shape.steps * per_step)
        one = rest * ratio + shape.steps * per_step * ratio ** _exponent(same)
        speed = self.speeds[base.tier] / self.speeds[tier]
        seconds = one * speed * max(1, count)
        if not loaded:
            seconds += max((m.load_s for m in same), default=0.0)
        if not running:
            seconds += self._start(base.source)

        if not best[1] and not best[2]:
            basis: Basis = "this_machine"
            note = "Measured on this machine."
        elif best[1]:
            basis = "other_variant"
            label = self.catalog.models[local_model].variants[base.variant].label
            note = (
                f"Measured with {label} on {_short_gpu(base.gpu)}; this format may be faster "
                "or slower."
            )
        elif not best[3]:
            basis = "this_tier"
            note = f"Measured on {_short_gpu(base.gpu)} ({tier_label(base.tier)})."
        else:
            basis = "other_tier"
            note = (
                f"Scaled from {_short_gpu(base.gpu)} ({tier_label(base.tier)}) until this tier "
                "has a report."
            )
        if best[0]:
            other = ENGINE_NAMES.get(base.engine, base.engine)
            note += f" That was with {other}; this engine may differ."
        if not running:
            note += " Includes starting the local engine and loading the model."
        elif not loaded:
            note += " Includes loading the model."
        return TimeEstimate(
            seconds=round(seconds, 1),
            basis=basis,
            measured_on=base.gpu,
            measured_tier=base.tier,
            measured_variant=base.variant if best[1] else None,
            width=shape.width,
            height=shape.height,
            frames=shape.frames,
            steps=shape.steps,
            note=note,
        )

    def _start(self, source: str) -> float:
        if source in self._starts:
            return self._starts[source]
        return statistics.median(self._starts.values()) if self._starts else 0.0


def benchmark_rows(models: Catalog, path: Path) -> Iterable[Measurement]:
    """The format benchmark's results (M3.6) as measurements."""
    if not path.exists():
        return
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for key, machine in (data.get("machines") or {}).items():
        info = machine["machine"]
        for model_id, entry in machine["models"].items():
            spec = models.get(model_id)
            if spec is None or spec.local_model is None:
                continue
            mode = spec.modes[0]
            shape = shape_for(spec, mode, entry["settings"])
            for variant, row in entry["variants"].items():
                if row.get("error") or (row.get("warm_s") or row.get("cold_s")) is None:
                    continue
                yield Measurement(
                    key,
                    "comfyui",
                    info.get("gpu"),
                    info["tier"],
                    spec.local_model,
                    variant,
                    shape,
                    row.get("cold_s"),
                    row.get("warm_s"),
                    row.get("step_s"),
                )


def load_timings(
    config: Config, paths: DataPaths, models: Catalog, catalog: LocalCatalog
) -> Timings:
    """The committed reports and the format benchmark, then the reports made
    on this installation (``<data>/hw-reports``); ``FRAMESTUDIO_HW_REPORTS``
    replaces the committed ones and the benchmark (tests)."""
    from framestudio.engines.comfyui.bench import RESULTS
    from framestudio.local_models.reports import REPORTS

    if config.hw_reports is not None:
        return Timings.load(catalog, models, [config.hw_reports])
    return Timings.load(catalog, models, [REPORTS, paths.root / "hw-reports"], RESULTS)
