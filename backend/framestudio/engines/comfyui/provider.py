"""ComfyUI as a generation provider (plan step M3.3): a catalog model with a
``local_model`` and a ``template`` runs on ComfyUI with the installed variant
of that local model; an out-of-memory error becomes advice."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from framestudio.catalog import ModelSpec
from framestudio.engines.base import EngineRun
from framestudio.engines.comfyui.binding import bind, size_for
from framestudio.engines.comfyui.engine import ComfyEngine, OutOfMemory
from framestudio.local_models.fit import RANK, rate, rated_profile
from framestudio.providers.base import Estimate, GenerationOutput, GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

#: Which template value each model folder fills.
ROLES = {
    "diffusion_models": "diffusion_model",
    "text_encoders": "text_encoder",
    "vae": "vae",
    "checkpoints": "checkpoint",
}


class ComfyProvider:
    id = "comfyui"
    remote = False

    def __init__(self, services: Services, engine: ComfyEngine) -> None:
        self._services = services
        self.engine = engine

    # ------------------------------------------------------------ choosing

    def _installed_variant(self, spec: ModelSpec) -> str | None:
        """The installed variant of ``spec``'s local model to run: the one
        curated for this tier, else the best-rated installed one."""
        local = spec.local_model
        if local is None:
            return None
        catalog = self._services.local_catalog
        model = catalog.models.get(local)
        if model is None:
            return None
        installed = {
            i.variant_id
            for i in self._services.model_library.installs()
            if i.model_id == local and i.status == "installed"
        }
        if not installed:
            return None
        profile = self._services.hardware.profile()
        rated = rated_profile(profile, catalog)

        def order(variant_id: str) -> tuple[int, int, float]:
            variant = model.variants[variant_id]
            return (
                0 if profile.tier in variant.curated_on else 1,
                RANK[rate(variant, rated).rating],
                -variant.vram_gb,
            )

        return min(installed, key=order)

    def available(self, spec: ModelSpec) -> tuple[bool, str | None]:
        if not self.engine.installed:
            return False, "Install the local engine (ComfyUI) in Settings › Machine."
        if self._installed_variant(spec) is None:
            return False, "Download this model in Settings › Models."
        return True, None

    async def estimate(
        self, spec: ModelSpec, request: GenerationRequest, batch: int = 1
    ) -> Estimate:
        # Measured timings replace this in M3.7.
        steps = int(request.params.get("steps", 8))
        return Estimate(
            cost_usd=None,
            seconds=round(steps * 2.5 * batch, 1),
            notes="Estimate until measured on this machine.",
        )

    def values(
        self, spec: ModelSpec, variant_id: str, request: GenerationRequest, prefix: str
    ) -> dict[str, Any]:
        catalog = self._services.local_catalog
        assert spec.local_model is not None
        variant = catalog.models[spec.local_model].variants[variant_id]
        names = self._services.model_library.names
        values: dict[str, Any] = {}
        for file_id in variant.files:
            folder, _, name = names[file_id].partition("/")
            role = ROLES.get(folder)
            if role is not None:
                values[role] = name
        width, height = size_for(str(request.params.get("aspect", "1:1")))
        values.update(
            prompt=request.prompt,
            seed=request.seed,
            steps=int(request.params.get("steps", 8)),
            width=width,
            height=height,
            output_prefix=prefix,
        )
        return values

    # ------------------------------------------------------------ running

    async def generate(self, request: GenerationRequest, ctx: JobContext) -> list[GenerationOutput]:
        spec = self._services.catalog.get(request.model)
        if spec is None or spec.template is None:
            raise ProviderError(
                "not_found", f"{request.model} has no local workflow.", provider=self.id
            )
        variant_id = self._installed_variant(spec)
        if variant_id is None:
            raise ProviderError(
                "unavailable",
                "Download this model in Settings › Models.",
                provider=self.id,
                code="not_installed",
            )
        plan = self.engine.launch_plan()
        prefix = f"framestudio/{ctx.job_id}"
        workflow = bind(
            spec.template, self.values(spec, variant_id, request, prefix), tiled_vae=plan.tiled_vae
        )
        await self._services.gpu.claim(self.id)
        try:
            result = await self.engine.run(
                EngineRun(
                    workflow=workflow,
                    model=f"{spec.local_model}/{variant_id}",
                    output_prefix=prefix,
                ),
                ctx,
            )
        except OutOfMemory as exc:
            raise ProviderError(
                "unavailable",
                self.oom_advice(spec, variant_id),
                provider=self.id,
                code="out_of_memory",
            ) from exc
        if result.reused_model:
            ctx.progress(1.0, "Model already loaded")
        return result.outputs

    def oom_advice(self, spec: ModelSpec, variant_id: str) -> str:
        """What to try after running out of GPU memory: a smaller variant
        that suits this machine, installed or not, else freeing the GPU."""
        catalog = self._services.local_catalog
        assert spec.local_model is not None
        model = catalog.models[spec.local_model]
        current = model.variants[variant_id]
        rated = rated_profile(self._services.hardware.profile(), catalog)
        smaller = sorted(
            (
                (vid, v)
                for vid, v in model.variants.items()
                if v.vram_gb < current.vram_gb and rate(v, rated).rating in ("fits", "offload")
            ),
            key=lambda item: -item[1].vram_gb,
        )
        head = f"Out of GPU memory running {model.name} ({current.label})."
        if smaller:
            vid, variant = smaller[0]
            installed = any(
                i.model_id == spec.local_model and i.variant_id == vid and i.status == "installed"
                for i in self._services.model_library.installs()
            )
            where = (
                "it is installed; remove this one or pick it"
                if installed
                else "download it in Settings › Models"
            )
            return (
                f"{head} Try {variant.label}, which suits this GPU ({where}), "
                "or close other apps using the GPU."
            )
        return (
            f"{head} Close other apps using the GPU, choose a smaller picture size, or set a "
            "smaller tier in Settings › Machine so offloading starts earlier."
        )
