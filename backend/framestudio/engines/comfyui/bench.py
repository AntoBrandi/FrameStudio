"""Format benchmark for local models (plan step M3.6).

Runs a catalog model's variants on the real ComfyUI of this machine with
fixed prompts and seeds, and measures what decides the curated variant per
tier: total wall time of the first run in a fresh ComfyUI (including loading
the model; the OS file cache may already hold it) and of the runs after,
seconds per sampler step, peak GPU memory (sampled from nvidia-smi) and peak
RAM of the ComfyUI process, and how close each picture or clip is to the
full-precision reference at the same seed (block SSIM, as M5.7's continuity
check). Results go to ``local_models/benchmarks.yaml`` under this machine;
:func:`pick` reads them, and ``tests/test_engines.py`` checks the catalog's
curated variants follow it.

    uv run framestudio bench z-image-turbo --data-dir ../.data
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from framestudio.catalog import ModelSpec, validate_params
from framestudio.engines.base import EngineRun
from framestudio.engines.comfyui.binding import bind
from framestudio.jobs.base import JobContext
from framestudio.local_models.reports import report_id
from framestudio.providers.base import GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.engines.comfyui.engine import ComfyEngine
    from framestudio.engines.comfyui.provider import ComfyProvider
    from framestudio.services import Services

RESULTS = Path(__file__).resolve().parents[2] / "local_models" / "benchmarks.yaml"
SEED = 1234
PROMPTS = {
    "image": [
        "a red paper kite above a misty pine forest at dawn, soft golden light",
        "close-up portrait of an old fisherman with a weathered face, overcast light, 85mm",
        "a neon-lit noodle bar on a rainy street at night, reflections on wet asphalt",
    ],
    "video": [
        "a red paper kite drifts across a misty pine forest at dawn, the camera slowly follows",
        "waves roll onto a rocky shore at sunset, spray in the golden light, slow push in",
    ],
}
#: Settings per mode: what a draft on a small GPU looks like.
SETTINGS = {
    "image": {"aspect": "1:1"},
    "video": {"aspect": "16:9", "resolution": "480p", "duration": 2},
}
#: The settings recorded with the results.
KEPT = ("aspect", "resolution", "duration", "steps")
#: A variant counts as the same picture as the reference from this block SSIM
#: (Wan's GGUF Q4_K_M, 0.89, already shows waves drifting; Z-Image's fp8 cast
#: is at 0.82).
SIMILAR = 0.9
#: Wall times this close to the fastest count as the same (run-to-run noise).
TIE = 0.05


@dataclass
class VariantResult:
    variant: str
    label: str
    download_gb: float
    runs: int = 0
    cold_s: float | None = None
    warm_s: float | None = None
    step_s: float | None = None
    peak_vram_gb: float | None = None
    peak_ram_gb: float | None = None
    similarity: float | None = None
    error: str | None = None
    outputs: list[str] = field(default_factory=list)


def pick(variants: dict[str, dict[str, Any]], reference: str | None) -> str | None:
    """The variant to curate from one model's results on one machine: among
    those that finished and, where a reference ran, stay close to it
    (``SIMILAR``), the ones within ``TIE`` of the fastest after its first run
    (``warm_s``) count as equally fast, and the smallest download wins."""
    usable = {
        name: row
        for name, row in variants.items()
        if not row.get("error")
        and row.get("warm_s") is not None
        and (name == reference or row.get("similarity") is None or row["similarity"] >= SIMILAR)
    }
    if not usable:
        return None
    fastest = min(row["warm_s"] for row in usable.values())
    tied = [name for name, row in usable.items() if row["warm_s"] <= fastest * (1 + TIE)]
    return min(tied, key=lambda name: (usable[name]["download_gb"], usable[name]["warm_s"]))


def _nvidia_smi() -> str | None:
    return shutil.which("nvidia-smi")


async def _sample_vram(pid: int, peak: list[float], stop: asyncio.Event) -> None:
    """Keep the highest GPU memory nvidia-smi reports for ``pid`` (MiB)."""
    smi = _nvidia_smi()
    if smi is None:
        return
    args = [smi, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"]
    while not stop.is_set():
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        out, _ = await process.communicate()
        for line in out.decode(errors="replace").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 2 and parts[0] == str(pid) and parts[1].isdigit():
                peak[0] = max(peak[0], float(parts[1]))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=0.5)


def _peak_ram_gb(pid: int) -> float | None:
    """The process's resident high-water mark (Linux)."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) * 1024 / 1e9, 2)
    except OSError:
        return None
    return None


def _similarity(a: Path, b: Path) -> float:
    from framestudio.cinema.continuity import extract_frame, similarity

    if a.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        return similarity(a, b)
    with tempfile.TemporaryDirectory() as tmp:
        scores = []
        for which in ("first", "last"):
            fa = extract_frame(a, which, Path(tmp) / f"a-{which}.png")  # type: ignore[arg-type]
            fb = extract_frame(b, which, Path(tmp) / f"b-{which}.png")  # type: ignore[arg-type]
            scores.append(similarity(fa, fb))
        return round(sum(scores) / len(scores), 3)


@dataclass
class Timed:
    seconds: float
    #: Seconds per sampler step (None with fewer than two step reports).
    step_s: float | None
    output: Path


async def timed_run(
    services: Services,
    engine: ComfyEngine,
    provider: ComfyProvider,
    spec: ModelSpec,
    variant: str,
    request: GenerationRequest,
    prefix: str,
) -> Timed:
    """One generation on the running engine, timed (wall clock and steps)."""
    assert spec.local_model is not None and spec.template is not None
    marks: list[float] = []

    def report(_job: str, _fraction: float, message: str | None) -> None:
        if message and message.startswith("Step "):
            marks.append(time.monotonic())

    ctx = JobContext(f"bench-{variant}", {}, 1, services, report)
    values = provider.values(spec, variant, request, prefix)
    workflow = bind(spec.template, values, tiled_vae=engine.launch_plan().tiled_vae)
    began = time.monotonic()
    done = await engine.run(
        EngineRun(workflow=workflow, model=f"{spec.local_model}/{variant}", output_prefix=prefix),
        ctx,
    )
    seconds = time.monotonic() - began
    step_s = (marks[-1] - marks[0]) / (len(marks) - 1) if len(marks) >= 2 else None
    [output] = done.outputs[:1]
    return Timed(seconds, step_s, output.path)


class GpuWatch:
    """Peak GPU memory (nvidia-smi) and peak RAM of the engine's process."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._peak = [0.0]
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(_sample_vram(pid, self._peak, self._stop))

    def reset(self) -> None:
        """Start the peaks again (RAM: Linux's clear_refs resets the high-water mark)."""
        self._peak[0] = 0.0
        with contextlib.suppress(OSError):
            Path(f"/proc/{self.pid}/clear_refs").write_text("5")

    @property
    def vram_gb(self) -> float | None:
        return round(self._peak[0] * 1024 * 1024 / 1e9, 2) if self._peak[0] else None

    @property
    def ram_gb(self) -> float | None:
        return _peak_ram_gb(self.pid)

    async def close(self) -> None:
        self._stop.set()
        await self._task


async def bench_variant(
    services: Services,
    engine: ComfyEngine,
    provider: ComfyProvider,
    spec: ModelSpec,
    variant: str,
    runs: int,
    out_dir: Path,
    say: Callable[[str], None],
) -> VariantResult:
    assert spec.local_model is not None and spec.template is not None
    local = services.local_catalog.models[spec.local_model]
    entry = local.variants[variant]
    result = VariantResult(
        variant, entry.label, round(services.local_catalog.variant_bytes(entry) / 1e9, 2)
    )
    mode = spec.modes[0]
    prompts = PROMPTS[mode]
    await engine.stop()
    await engine.start()  # a fresh process: the first run loads the model
    process = engine._process  # the benchmark watches the process itself
    assert process is not None
    watch = GpuWatch(process.pid)
    times: list[float] = []
    steps: list[float] = []
    try:
        for index in range(runs):
            request = GenerationRequest(
                mode=mode,
                prompt=prompts[index % len(prompts)],
                seed=SEED,
                params=validate_params(spec, mode, dict(SETTINGS[mode])),
                model=spec.id,
            )
            prefix = f"framestudio/bench/{spec.id}-{variant}-{index}"
            timed = await timed_run(services, engine, provider, spec, variant, request, prefix)
            times.append(timed.seconds)
            if timed.step_s is not None:
                steps.append(timed.step_s)
            target = out_dir / spec.id / f"{variant}-{index}{timed.output.suffix}"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(timed.output), target)
            result.outputs.append(str(target))
            say(f"  {variant} run {index + 1}/{runs}: {timed.seconds:.1f} s")
    except ProviderError as exc:
        result.error = f"{exc.code}: {exc.message}"[:300]
        say(f"  {variant}: {result.error}")
    finally:
        await watch.close()
        result.peak_ram_gb = watch.ram_gb
        result.peak_vram_gb = watch.vram_gb
        await engine.stop()
    result.runs = len(times)
    if times:
        result.cold_s = round(times[0], 1)
        result.warm_s = round(statistics.median(times[1:]), 1) if len(times) > 1 else None
    if steps:
        result.step_s = round(statistics.median(steps), 2)
    return result


async def bench_model(
    services: Services,
    model: str,
    variants: list[str] | None,
    reference: str | None,
    runs: int,
    out_dir: Path,
    say: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    from framestudio.engines.comfyui.engine import ComfyEngine
    from framestudio.engines.comfyui.provider import ComfyProvider

    say = say or (lambda message: print(message, flush=True))
    spec = services.catalog.get(model)
    if spec is None or spec.local_model is None or spec.template is None:
        raise SystemExit(f"{model} is not a local catalog model")
    engine = services.engines["comfyui"]
    assert isinstance(engine, ComfyEngine)
    provider = ComfyProvider(services, engine)
    installed = {
        i.variant_id
        for i in services.model_library.installs()
        if i.model_id == spec.local_model and i.status == "installed"
    }
    chosen = variants or [v for v in services.local_catalog.models[spec.local_model].variants]
    missing = [v for v in chosen if v not in installed]
    if missing:
        raise SystemExit(f"Not downloaded: {', '.join(missing)} (Settings › Models)")
    results: dict[str, VariantResult] = {}
    for variant in chosen:
        say(f"{spec.id} / {variant}")
        results[variant] = await bench_variant(
            services, engine, provider, spec, variant, runs, out_dir, say
        )
    if reference in results and results[reference].outputs:
        ref = results[reference].outputs
        for result in results.values():
            pairs = list(zip(result.outputs, ref, strict=False))
            if pairs and result.variant != reference:
                scores = await asyncio.gather(
                    *(asyncio.to_thread(_similarity, Path(a), Path(b)) for a, b in pairs)
                )
                result.similarity = round(sum(scores) / len(scores), 3)
    mode = spec.modes[0]
    params = validate_params(spec, mode, dict(SETTINGS[mode]))
    return {
        "settings": {
            **{k: v for k, v in params.items() if k in KEPT},
            "runs": runs,
            "seed": SEED,
        },
        "reference": reference,
        "variants": {
            name: {k: v for k, v in asdict(r).items() if k not in ("variant", "outputs")}
            for name, r in results.items()
        },
    }


def machine_entry(services: Services) -> tuple[str, dict[str, Any]]:
    """This machine's key and description for the results file."""
    profile = services.hardware.profile()
    engine = services.engines["comfyui"]
    manifest = engine.manifest() or {}  # type: ignore[attr-defined]
    gpu = profile.gpu
    return report_id(profile), {
        "gpu": gpu.name if gpu else None,
        "vram_gb": gpu.vram_gb if gpu else None,
        "driver": gpu.driver if gpu else None,
        "tier": profile.tier,
        "os": profile.os_version or profile.os,
        "ram_gb": profile.ram_gb,
        "comfyui": (manifest.get("comfyui") or {}).get("version"),
        "torch": manifest.get("torch"),
        "python": sys.version.split()[0],
    }


def save(key: str, machine: dict[str, Any], model: str, entry: dict[str, Any], path: Path) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    data = data or {"machines": {}}
    slot = data["machines"].setdefault(key, {"machine": machine, "models": {}})
    slot["machine"] = machine
    slot["models"][model] = {"date": dt.date.today().isoformat(), **entry}
    header = (
        "# Format benchmark of local models (plan step M3.6), written by\n"
        "# `framestudio bench`; framestudio/engines/comfyui/bench.py explains the\n"
        "# measures. The catalog's curated variant per tier follows `pick` on these\n"
        "# results (tests/test_engines.py checks it).\n"
    )
    path.write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), "utf-8")
