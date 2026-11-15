"""Local models: variants, fit and setup recommendations (plan step M3.2).

``catalog.yaml`` lists each local model's variants (formats such as GGUF
Q4_K_M, FP8, BF16) with what they need, the engines and accelerators that run
them and the tiers they are curated for; the packs setup offers; and the
weakest machine of each tier. ``files.yaml`` pins every file a variant uses
(repository, revision, size, SHA-256). Both are data (plan decision D2):
adding a model or a tier never touches code.

``fit.rate`` says how a variant suits a hardware profile, ``recommend``
turns a profile into the packs setup preselects.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from framestudio.hardware import TIERS, Accelerator, Tier

Engine = Literal["comfyui", "sdcpp", "llamacpp"]
#: "test": the tiny models of test_catalog.yaml (offline demo and tests only).
Kind = Literal["image", "video", "tool", "llm", "test"]
Cover = Literal["stills", "edits", "video", "tools", "director"]

#: Which accelerators each engine drives (``cpu`` is the slow path).
ENGINE_ACCELERATORS: dict[str, tuple[Accelerator, ...]] = {
    "comfyui": ("cuda", "rocm", "mps", "cpu"),
    "sdcpp": ("cuda", "vulkan", "mps", "cpu"),
    "llamacpp": ("cuda", "rocm", "vulkan", "mps", "cpu"),
}
#: Which engine runs a variant first, per accelerator (M3.8, decision D3):
#: ComfyUI where it is strongest (CUDA with Dynamic VRAM, ROCm, Apple),
#: stable-diffusion.cpp where ComfyUI is weakest (CPU-only, Vulkan). A hardware
#: report that verified a variant on another engine for the tier wins over it.
ENGINE_PREFERENCE: dict[str, tuple[Engine, ...]] = {
    "cuda": ("comfyui", "sdcpp", "llamacpp"),
    "rocm": ("comfyui", "sdcpp", "llamacpp"),
    "mps": ("comfyui", "sdcpp", "llamacpp"),
    "vulkan": ("sdcpp", "llamacpp", "comfyui"),
    "cpu": ("sdcpp", "llamacpp", "comfyui"),
}

_STRICT = ConfigDict(extra="forbid")
_ALWAYS = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class ModelFile(BaseModel):
    model_config = _ALWAYS

    repo: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    path: str
    #: ComfyUI's model folder (``llm`` for llama.cpp).
    folder: str
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class License(BaseModel):
    model_config = _ALWAYS

    name: str
    #: "conditional": commercial use under conditions (see ``notes``).
    commercial: Literal["yes", "no", "conditional"]
    #: Must be accepted before the download starts (M3.4).
    accept: bool = False
    notes: str | None = None
    url: str | None = None


class Variant(BaseModel):
    model_config = _ALWAYS

    label: str
    files: list[str] = Field(min_length=1)
    vram_gb: float = Field(ge=0)
    vram_min_gb: float = Field(ge=0)
    #: Below the minimum, heavy offload that may work (rated experimental).
    experimental_vram_gb: float | None = None
    ram_gb: float = Field(ge=0)
    #: RAM needed when offloading (defaults to ``ram_gb``).
    offload_ram_gb: float | None = None
    engines: list[Engine] = Field(min_length=1)
    accelerators: list[Accelerator]
    #: Accelerators it should run on but has not been verified on.
    experimental_on: list[Accelerator] = Field(default_factory=list)
    cpu: Literal["yes", "experimental", "no"] = "no"
    curated_on: list[Tier] = Field(default_factory=list)
    #: NVIDIA compute capability the variant's kernels need ("7.5": RTX 20
    #: and newer), checked when the GPU reports one (M3.6: INT8 files).
    min_compute: str | None = None
    #: Other files on a given engine (M3.8): stable-diffusion.cpp cannot read
    #: ComfyUI's mixed-FP8 text encoders, so it gets the BF16 one instead.
    engine_files: dict[Engine, list[str]] = Field(default_factory=dict)

    @property
    def offload_ram(self) -> float:
        return self.offload_ram_gb if self.offload_ram_gb is not None else self.ram_gb

    def files_for(self, engine: str | None) -> list[str]:
        """The files ``engine`` runs this variant with."""
        return self.engine_files.get(engine, self.files) if engine else self.files  # type: ignore[call-overload]

    @property
    def all_files(self) -> set[str]:
        """Every file any engine uses for it."""
        return {*self.files, *(f for files in self.engine_files.values() for f in files)}

    @model_validator(mode="after")
    def _consistent(self) -> Variant:
        if self.vram_min_gb > self.vram_gb:
            raise ValueError("vram_min_gb is above vram_gb")
        if self.experimental_vram_gb is not None and self.experimental_vram_gb > self.vram_min_gb:
            raise ValueError("experimental_vram_gb is above vram_min_gb")
        stray = set(self.engine_files) - set(self.engines)
        if stray:
            raise ValueError(f"engine_files for engines it does not list: {sorted(stray)}")
        return self


class LocalModel(BaseModel):
    model_config = _STRICT

    name: str
    kind: Kind
    use: str
    license: str
    source: str
    variants: dict[str, Variant] = Field(min_length=1)


class Pack(BaseModel):
    model_config = _STRICT

    name: str
    description: str
    #: "all": install every model; "best": the first in order that suits the machine.
    pick: Literal["all", "best"]
    models: list[str] = Field(min_length=1)
    #: Offered in the pack, never preselected.
    extras: list[str] = Field(default_factory=list)
    covers: list[Cover]
    preselect_on: list[Tier] = Field(default_factory=list)


class TierFloor(BaseModel):
    model_config = _STRICT

    accelerator: Accelerator
    vram_gb: float = 0
    ram_gb: float = 0
    unified_gb: float = 0
    #: A typical GPU of the tier next to the RTX 3060 Laptop (6gb = 1): only
    #: scales timings measured on another tier (M3.7).
    speed: float = Field(gt=0)


class LocalCatalog(BaseModel):
    model_config = _STRICT

    files: dict[str, ModelFile]
    licenses: dict[str, License]
    models: dict[str, LocalModel]
    packs: dict[str, Pack]
    tier_floors: dict[Tier, TierFloor]

    @model_validator(mode="after")
    def _references(self) -> LocalCatalog:
        problems = []
        for model_id, model in self.models.items():
            if model.license not in self.licenses:
                problems.append(f"{model_id}: unknown license {model.license}")
            for variant_id, variant in model.variants.items():
                problems += [
                    f"{model_id}/{variant_id}: unknown file {f}"
                    for f in sorted(variant.all_files)
                    if f not in self.files
                ]
                for engine in variant.engines:
                    if engine not in ENGINE_ACCELERATORS:
                        problems.append(f"{model_id}/{variant_id}: unknown engine {engine}")
                engine_reach = {a for e in variant.engines for a in ENGINE_ACCELERATORS[e]}
                problems += [
                    f"{model_id}/{variant_id}: no engine drives {a}"
                    for a in variant.accelerators
                    if a not in engine_reach
                ]
        for pack_id, pack in self.packs.items():
            problems += [
                f"{pack_id}: unknown model {m}"
                for m in [*pack.models, *pack.extras]
                if m not in self.models
            ]
        missing = set(TIERS) - set(self.tier_floors)
        if missing:
            problems.append(f"tier_floors misses {sorted(missing)}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def variant_bytes(self, variant: Variant, engine: str | None = None) -> int:
        return sum(self.files[f].bytes for f in variant.files_for(engine))


HERE = Path(__file__).parent


@cache
def local_catalog(test: bool = False) -> LocalCatalog:
    """The built-in local catalog (``catalog.yaml`` with ``files.yaml``); with
    ``test``, also the tiny test models the fake Hugging Face serves."""
    data = yaml.safe_load((HERE / "catalog.yaml").read_text(encoding="utf-8"))
    files = yaml.safe_load((HERE / "files.yaml").read_text(encoding="utf-8"))["files"]
    if test:
        from framestudio.local_models.fake_hf import test_catalog_files

        extra = yaml.safe_load((HERE / "test_catalog.yaml").read_text(encoding="utf-8"))
        data["licenses"] = {**data["licenses"], **extra["licenses"]}
        data["models"] = {**data["models"], **extra["models"]}
        for model_id, variants in extra.get("variants", {}).items():
            data["models"][model_id]["variants"].update(variants)
        files = {**files, **test_catalog_files()}
    return LocalCatalog.model_validate({**data, "files": files})
