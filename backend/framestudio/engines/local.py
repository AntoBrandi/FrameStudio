"""Local models on the engine that suits the machine (plan step M3.8).

Catalog entries for local models use the provider ``local``: one entry,
such as "Z-Image Turbo (local)", whatever runs it. ``LocalProvider`` picks,
for each generation, an engine and an installed variant:

1. what can run now first: the engine is installed and has every file it
   needs for the variant (stable-diffusion.cpp has files of its own for some
   variants, ``Variant.engine_files``);
2. then a variant a hardware report verified on that engine for this tier
   (the router prefers the engine with a verified report for the profile);
3. then the variant curated for the tier, the better rating, and the
   engine's place in ``ENGINE_PREFERENCE`` for this accelerator (ComfyUI on
   CUDA, ROCm and Apple; stable-diffusion.cpp on CPU-only and Vulkan
   machines), then the larger variant on a GPU, the lighter one on the CPU.

The engine providers (``comfyui``, ``sdcpp``) build their engine's job and run
it; this module also holds what they share: the measured estimate and the
out-of-memory advice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from framestudio.local_models import ENGINE_ACCELERATORS, ENGINE_PREFERENCE
from framestudio.local_models.fit import RANK, rate, rated_profile
from framestudio.local_models.timings import shape_for
from framestudio.providers.base import Estimate, GenerationOutput, GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.catalog import ModelSpec
    from framestudio.engines.base import EngineRun
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

#: The engines whose providers can run catalog models, in no particular order.
ENGINE_PROVIDERS = ("comfyui", "sdcpp")
ENGINE_NAMES = {"comfyui": "ComfyUI", "sdcpp": "stable-diffusion.cpp"}


class EngineProvider(Protocol):
    id: str
    remote: bool
    engine: Any

    def supports(self, spec: ModelSpec) -> bool: ...

    def build(
        self,
        spec: ModelSpec,
        variant_id: str,
        request: GenerationRequest,
        prefix: str,
        start_image: str | None = None,
    ) -> EngineRun: ...

    async def run_variant(
        self, spec: ModelSpec, variant_id: str, request: GenerationRequest, ctx: JobContext
    ) -> list[GenerationOutput]: ...


@dataclass(frozen=True)
class Option:
    engine: str
    variant: str
    #: The engine is installed.
    engine_ready: bool
    #: The variant is installed with every file this engine needs.
    files_ready: bool
    #: A hardware report verified the variant on this engine for this tier.
    verified: bool

    @property
    def runnable(self) -> bool:
        return self.engine_ready and self.files_ready


def options(
    services: Services, spec: ModelSpec, engines: tuple[str, ...] = ENGINE_PROVIDERS
) -> list[Option]:
    """Every engine (of ``engines``) and variant that could run ``spec`` here, best first."""
    if spec.local_model is None:
        return []
    catalog = services.local_catalog
    model = catalog.models.get(spec.local_model)
    if model is None:
        return []
    library = services.model_library
    installed = {
        i.variant_id
        for i in library.installs()
        if i.model_id == spec.local_model and i.status == "installed"
    }
    present = library.present() if installed else set()
    profile = rated_profile(services.hardware.profile(), catalog)
    order = ENGINE_PREFERENCE.get(profile.accelerator, ())
    found: list[tuple[tuple[Any, ...], Option]] = []
    for engine_id in engines:
        provider = services.providers.get(engine_id)
        if provider is None or not provider.supports(spec):  # type: ignore[attr-defined]
            continue
        drives = set(ENGINE_ACCELERATORS[engine_id])
        for variant_id, variant in model.variants.items():
            if engine_id not in variant.engines:
                continue
            fit = rate(variant, profile)
            if profile.accelerator not in drives and not (fit.on_cpu and "cpu" in drives):
                continue
            files_ready = variant_id in installed and library.ready_for(
                spec.local_model, variant_id, engine_id, present
            )
            verified = any(
                v.here and v.engine == engine_id
                for v in services.timings.verified(spec.local_model, variant_id, profile.tier)
            )
            option = Option(
                engine_id,
                variant_id,
                bool(provider.engine.installed),  # type: ignore[attr-defined]
                files_ready,
                verified,
            )
            key = (
                not option.runnable,
                not files_ready,
                not verified,
                profile.tier not in variant.curated_on,
                RANK[fit.rating],
                order.index(engine_id) if engine_id in order else len(order),
                # On a GPU the larger variant that suits it; on the CPU the lighter one.
                variant.ram_gb if fit.on_cpu else -variant.vram_gb,
            )
            found.append((key, option))
    return [option for _, option in sorted(found, key=lambda item: item[0])]


def choose(
    services: Services, spec: ModelSpec, engines: tuple[str, ...] = ENGINE_PROVIDERS
) -> Option | None:
    """The engine and variant a generation of ``spec`` runs with now."""
    return next((o for o in options(services, spec, engines) if o.runnable), None)


async def local_estimate(
    services: Services,
    spec: ModelSpec,
    request: GenerationRequest,
    batch: int,
    engine_id: str | None,
    variant_id: str | None,
) -> Estimate:
    """Measured timings for this machine (M3.7: hardware reports and the
    format benchmark) on ``engine_id``, with the model's load time when the
    engine does not hold it; a rough rule when nothing was measured."""
    shape = shape_for(spec, request.mode, request.params)
    engine = services.engines.get(engine_id or "")
    if spec.local_model and variant_id and engine is not None:
        state = engine.state()
        measured = services.timings.estimate(
            spec.local_model,
            variant_id,
            shape,
            services.hardware.profile(),
            count=batch,
            loaded=state.loaded == f"{spec.local_model}/{variant_id}",
            running=state.status == "running",
            engine=engine_id,
        )
        if measured is not None:
            return Estimate(cost_usd=None, seconds=measured.seconds, notes=measured.note)
    # 2.5 s a step at 1024² (or at 480p and 49 frames), the 6 GB laptop's order.
    reference = 832 * 480 * 49 if shape.mode == "video" else 1024 * 1024
    per_step = 2.5 * shape.work / reference
    return Estimate(
        cost_usd=None,
        seconds=round(shape.steps * per_step * batch, 1),
        notes="A rough guess: this model has not been measured yet.",
    )


def oom_advice(services: Services, spec: ModelSpec, variant_id: str, where: str = "GPU") -> str:
    """What to try after running out of memory: a smaller variant that suits
    this machine, installed or not, else freeing memory."""
    catalog = services.local_catalog
    assert spec.local_model is not None
    model = catalog.models[spec.local_model]
    current = model.variants[variant_id]
    rated = rated_profile(services.hardware.profile(), catalog)
    smaller = sorted(
        (
            (vid, v)
            for vid, v in model.variants.items()
            if v.vram_gb < current.vram_gb and rate(v, rated).rating in ("fits", "offload")
        ),
        key=lambda item: -item[1].vram_gb,
    )
    head = f"Out of {where} memory running {model.name} ({current.label})."
    if smaller:
        vid, variant = smaller[0]
        installed = any(
            i.model_id == spec.local_model and i.variant_id == vid and i.status == "installed"
            for i in services.model_library.installs()
        )
        place = (
            "it is installed; remove this one or pick it"
            if installed
            else "download it in Settings › Models"
        )
        return (
            f"{head} Try {variant.label}, which suits this machine ({place}), "
            f"or close other apps using the {where}."
        )
    return f"{head} Close other apps using the {where}, or choose a smaller picture size."


class LocalEnginesProvider:
    """Catalog provider ``local``: runs a local model on the engine that suits
    this machine (see the module notes)."""

    id = "local"
    remote = False
    #: The GPU lane is claimed by the engine it picks (``comfyui``, ``sdcpp``),
    #: not under "local": claiming as "local" would make that engine release
    #: its model before every job.
    gpu_consumer: str | None = None

    def __init__(self, services: Services, engines: tuple[str, ...] = ENGINE_PROVIDERS) -> None:
        self._services = services
        #: The engines it may pick (all; the contract suite pins one per harness).
        self.engines = engines

    def _spec(self, model_id: str) -> ModelSpec:
        spec = self._services.catalog.get(model_id)
        if spec is None:
            raise ProviderError("not_found", f"No model {model_id}.", provider=self.id)
        return spec

    def available(self, spec: ModelSpec) -> tuple[bool, str | None]:
        found = options(self._services, spec, self.engines)
        if not found:
            return False, "No local engine can run this model on this machine yet."
        if found[0].runnable:
            return True, None
        best = found[0]
        if not best.engine_ready:
            name = ENGINE_NAMES.get(best.engine, best.engine)
            return False, f"Install the local engine ({name}) in Settings › Machine."
        return False, "Download this model in Settings › Models."

    def choice(self, spec: ModelSpec) -> Option | None:
        """The engine and variant that would run ``spec``: the one that can now,
        else the one setup would install."""
        found = options(self._services, spec, self.engines)
        return next((o for o in found if o.runnable), found[0] if found else None)

    async def estimate(
        self, spec: ModelSpec, request: GenerationRequest, batch: int = 1
    ) -> Estimate:
        option = self.choice(spec)
        return await local_estimate(
            self._services,
            spec,
            request,
            batch,
            option.engine if option else None,
            option.variant if option else None,
        )

    async def generate(self, request: GenerationRequest, ctx: JobContext) -> list[GenerationOutput]:
        spec = self._spec(request.model)
        option = choose(self._services, spec, self.engines)
        if option is None:
            _, reason = self.available(spec)
            raise ProviderError(
                "unavailable",
                reason or "Download this model in Settings › Models.",
                provider=self.id,
                code="not_installed",
            )
        provider: EngineProvider = self._services.providers[option.engine]  # type: ignore[assignment]
        return await provider.run_variant(spec, option.variant, request, ctx)
