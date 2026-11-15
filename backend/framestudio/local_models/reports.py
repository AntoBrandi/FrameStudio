"""Hardware reports (plan step M3.7).

A report says how local model variants ran on one machine: for each variant
curated for the machine's tier, at the model's default settings (and, for
video, each other resolution), the wall time of the first run in a fresh
engine and of the runs after, seconds per sampler step, peak GPU memory and
peak RAM, or the error it stopped with; and which curated variants were not
run, and why. ``framestudio smoke`` writes one (engines/comfyui/smoke.py);
reports are committed as ``hw-reports/<id>.json``, from the test machines
first, then rented GPUs and other people's machines.

What reads them: the verified-on badges of variants and the time estimates
(``local_models/timings.py``). A report names the GPU, driver, OS and RAM of
a machine and nothing about its owner: errors have home folders replaced by
``~``, and nothing else in it comes from the person's files.

``hw-reports/schema.json`` is this module's schema for contributors;
``tests/test_reports.py`` checks it is current and every report follows it.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from framestudio.hardware import Accelerator, HardwareProfile, Tier, Vendor
from framestudio.local_models import Engine

if TYPE_CHECKING:
    from framestudio.services import Services

#: The committed reports, at the top of a source checkout.
REPORTS = Path(__file__).resolve().parents[3] / "hw-reports"
#: 2 (M3.8): each run names its engine; the software lists each engine's version.
SCHEMA_VERSION = 2
_ID = r"^[a-z0-9][a-z0-9.+-]*$"
_STRICT = ConfigDict(extra="forbid")


class ReportMachine(BaseModel):
    model_config = _STRICT

    gpu: str | None
    vendor: Vendor | None = None
    #: The processor's name (what runs a CPU-only report).
    cpu: str | None = None
    #: Dedicated GPU memory (unified memory on Apple Silicon).
    vram_gb: float = Field(ge=0)
    compute_capability: str | None = None
    driver: str | None = None
    accelerator: Accelerator
    tier: Tier
    os: str
    ram_gb: float = Field(gt=0)


class ReportSoftware(BaseModel):
    model_config = _STRICT

    framestudio: str
    #: Each engine that ran, with its version (ComfyUI's tag, sd.cpp's release).
    engines: dict[Engine, str | None]
    #: ComfyUI's PyTorch build, when ComfyUI ran.
    torch: str | None = None
    python: str


class ReportRun(BaseModel):
    """One variant at one size: ``runs`` generations in a row."""

    model_config = _STRICT

    #: The engine that ran it.
    engine: Engine
    #: The catalog model whose workflow ran (``sdxl``), and the local model
    #: and variant it ran with (``sdxl-base`` / ``fp16``).
    model: str
    local_model: str
    variant: str
    mode: Literal["image", "video"]
    #: The request settings that shape the work (aspect, resolution, duration, steps).
    settings: dict[str, str | int | float]
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    #: Frames of a clip (1 for a picture).
    frames: int = Field(ge=1)
    steps: int = Field(ge=1)
    runs: int = Field(ge=0)
    #: The first run after the engine started: loading the model included
    #: (the OS file cache may already hold it). None for a size run after
    #: another size in the same engine.
    cold_s: float | None = Field(default=None, gt=0)
    #: The median of the runs after the first, model already loaded.
    warm_s: float | None = Field(default=None, gt=0)
    step_s: float | None = Field(default=None, gt=0)
    peak_vram_gb: float | None = Field(default=None, ge=0)
    peak_ram_gb: float | None = Field(default=None, ge=0)
    #: What stopped it (``out_of_memory: …``); None when every run finished.
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and (self.warm_s or self.cold_s) is not None

    @property
    def work(self) -> int:
        return self.width * self.height * self.frames

    @model_validator(mode="after")
    def _consistent(self) -> ReportRun:
        if self.error is None and self.cold_s is None and self.warm_s is None:
            raise ValueError("a run without an error needs cold_s or warm_s")
        return self


class ReportSkip(BaseModel):
    model_config = _STRICT

    #: The engine it would have run on (None: no engine could).
    engine: Engine | None = None
    local_model: str
    variant: str
    reason: str


class HwReport(BaseModel):
    model_config = _STRICT

    schema_version: Literal[2] = SCHEMA_VERSION
    #: The file name without ``.json``: the GPU and the tier.
    id: str = Field(pattern=_ID)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    #: "test-machine": one of the project's test machines; "rented": a cloud
    #: GPU; "community": someone's own machine.
    source: Literal["test-machine", "rented", "community"]
    machine: ReportMachine
    software: ReportSoftware
    #: Seconds the engine took to start, before the first run (median).
    engine_start_s: float | None = Field(default=None, gt=0)
    runs: list[ReportRun] = Field(default_factory=list)
    skipped: list[ReportSkip] = Field(default_factory=list)


def report_id(profile: HardwareProfile) -> str:
    """``rtx-3060-laptop-gpu-6gb``: the GPU's name and the tier (the
    processor's name on a CPU-only machine: ``ryzen-7-5800h-cpu``)."""
    gpu = profile.gpu if profile.accelerator != "cpu" else None
    name = gpu.name if gpu else (profile.cpu or "cpu")
    if gpu is None:
        name = name.split(" with ")[0]  # "AMD Ryzen 7 5800H with Radeon Graphics"
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon ", "AMD ", "Intel(R) Core(TM) ",
                   "Intel ", "Apple "):  # fmt: skip
        name = name.removeprefix(prefix)
    slug = re.sub(r"[^a-z0-9.+]+", "-", name.lower()).strip("-") or "gpu"
    return slug if slug == profile.tier else f"{slug}-{profile.tier}"


def describe(
    services: Services, engines: dict[str, str | None], torch: str | None
) -> tuple[ReportMachine, ReportSoftware]:
    """This machine and the software a report was made with."""
    from framestudio import __version__

    profile = services.hardware.profile()
    gpu = profile.gpu if profile.accelerator != "cpu" else None
    machine = ReportMachine(
        gpu=gpu.name if gpu else None,
        vendor=gpu.vendor if gpu else None,
        vram_gb=profile.vram_gb,
        compute_capability=gpu.compute_capability if gpu else None,
        driver=gpu.driver if gpu else None,
        accelerator=profile.accelerator,
        tier=profile.tier,
        os=profile.os_version or profile.os,
        ram_gb=profile.ram_gb,
        cpu=profile.cpu or None,
    )
    software = ReportSoftware(
        framestudio=__version__,
        engines=engines,  # type: ignore[arg-type]
        torch=torch,
        python=sys.version.split()[0],
    )
    return machine, software


def scrub(text: str) -> str:
    """An error as a report may carry it: home folders become ``~``."""
    text = re.sub(r"(/home|/Users)/[^/\s'\"]+", "~", text)
    return re.sub(r"[A-Za-z]:\\Users\\[^\\\s'\"]+", "~", text)


def load(path: Path) -> HwReport:
    return HwReport.model_validate_json(path.read_text(encoding="utf-8"))


def load_all(*folders: Path) -> list[HwReport]:
    """Every report in ``folders`` (missing folders are fine); a later folder's
    report replaces an earlier one with the same id."""
    reports: dict[str, HwReport] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            if path.name == "schema.json":
                continue
            report = load(path)
            reports[report.id] = report
    return list(reports.values())


def write(report: HwReport, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report.id}.json"
    body = report.model_dump(mode="json", exclude_none=False)
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def merge(old: HwReport | None, new: HwReport) -> HwReport:
    """``new`` over ``old``: runs and skips of the variants ``new`` covers
    replace the old ones; the rest of ``old`` stays."""
    if old is None:
        return new
    covered = {(r.engine, r.local_model, r.variant) for r in new.runs} | {
        (s.engine, s.local_model, s.variant) for s in new.skipped
    }
    runs = [r for r in old.runs if (r.engine, r.local_model, r.variant) not in covered]
    skipped = [s for s in old.skipped if (s.engine, s.local_model, s.variant) not in covered]
    ran = {(r.local_model, r.variant) for r in [*runs, *new.runs]}
    runs += new.runs
    # A variant that ran on one engine is no longer "skipped" for having no engine.
    skipped = [s for s in skipped if s.engine is not None or (s.local_model, s.variant) not in ran]
    skipped += new.skipped
    order = {"image": 0, "video": 1}
    runs.sort(key=lambda r: (r.engine, order[r.mode], r.local_model, r.variant, r.work))
    skipped.sort(key=lambda s: (s.engine or "", s.local_model, s.variant))
    software = new.software.model_copy(
        update={"engines": {**old.software.engines, **new.software.engines},
                "torch": new.software.torch or old.software.torch}
    )  # fmt: skip
    return new.model_copy(
        update={
            "runs": runs,
            "skipped": skipped,
            "software": software,
            "engine_start_s": new.engine_start_s or old.engine_start_s,
        }
    )


def schema() -> dict[str, object]:
    """The JSON schema contributors' reports follow (``hw-reports/schema.json``)."""
    body = HwReport.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "FrameStudio hardware report",
        **body,
    }


if __name__ == "__main__":  # uv run python -m framestudio.local_models.reports
    target = REPORTS / "schema.json"
    target.write_text(json.dumps(schema(), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {target}")
