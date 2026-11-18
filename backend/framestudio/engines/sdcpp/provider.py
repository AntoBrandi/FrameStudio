"""stable-diffusion.cpp as an engine provider (plan step M3.8): a catalog
model with a ``sdcpp`` recipe runs on ``sd-server`` with an installed variant
of its local model. The variant's files for this engine fill the recipe's
slots by their model folder; the picture size, steps, seed and the template's
sampling (sampler, scheduler, CFG, shift) go into the native image request,
so a still from either engine answers the same settings. Picture sizes are
rounded down to the recipe's multiple (SDXL works in steps of 64).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from framestudio.catalog import ModelSpec
from framestudio.engines.base import EngineRun
from framestudio.engines.comfyui.binding import size_for
from framestudio.engines.comfyui.provider import NEGATIVE_DEFAULTS
from framestudio.engines.local import local_estimate, oom_advice
from framestudio.engines.sdcpp.engine import OutOfMemory, SdcppEngine
from framestudio.providers.base import Estimate, GenerationOutput, GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

#: Picture sizes per recipe come in multiples of this many pixels.
MULTIPLES = {"sdxl-checkpoint": 64, "flux2-klein-4b": 16, "z-image-turbo": 16}


def fit_size(width: int, height: int, multiple: int) -> tuple[int, int]:
    return max(multiple, width // multiple * multiple), max(multiple, height // multiple * multiple)


class SdcppProvider:
    id = "sdcpp"
    remote = False

    def __init__(self, services: Services, engine: SdcppEngine) -> None:
        self._services = services
        self.engine = engine

    def supports(self, spec: ModelSpec) -> bool:
        return spec.local_model is not None and spec.sdcpp is not None

    def request_for(
        self, spec: ModelSpec, variant_id: str, request: GenerationRequest
    ) -> dict[str, Any]:
        """The model selection and the native request (``EngineRun.workflow``)."""
        recipe = spec.sdcpp
        assert recipe is not None and spec.local_model is not None
        variant = self._services.local_catalog.models[spec.local_model].variants[variant_id]
        names = self._services.model_library.names
        slots: dict[str, str] = {}
        for file_id in variant.files_for(self.id):
            name = names[file_id]
            slot = recipe.slots.get(name.partition("/")[0])
            if slot is not None and slot not in slots:
                slots[slot] = name
        params = request.params
        width, height = fit_size(
            *size_for(str(params.get("aspect", "1:1"))), MULTIPLES.get(recipe.recipe, 8)
        )
        sample: dict[str, Any] = {
            "sample_steps": int(params.get("steps", 8)),
            "sample_method": recipe.sampler,
            "guidance": {"txt_cfg": recipe.cfg},
        }
        if recipe.scheduler:
            sample["scheduler"] = recipe.scheduler
        if recipe.flow_shift is not None:
            sample["flow_shift"] = recipe.flow_shift
        negative = request.negative_prompt or NEGATIVE_DEFAULTS.get(spec.template or "", "")
        body = {
            "prompt": request.prompt,
            "negative_prompt": negative,
            "width": width,
            "height": height,
            "seed": request.seed,
            "batch_count": 1,
            "sample_params": sample,
            "embed_image_metadata": False,
            "preview": "none",
            "output_format": "png",
        }
        return {"load": {"recipe": recipe.recipe, "models": slots}, "request": body}

    def build(
        self,
        spec: ModelSpec,
        variant_id: str,
        request: GenerationRequest,
        prefix: str,
        start_image: str | None = None,
    ) -> EngineRun:
        return EngineRun(
            workflow=self.request_for(spec, variant_id, request),
            model=f"{spec.local_model}/{variant_id}",
            output_prefix=prefix,
        )

    def available(self, spec: ModelSpec) -> tuple[bool, str | None]:
        if not self.engine.installed:
            return False, "Install the local engine (stable-diffusion.cpp) in Settings › Machine."
        return True, None

    async def estimate(
        self, spec: ModelSpec, request: GenerationRequest, batch: int = 1
    ) -> Estimate:
        from framestudio.engines.local import options

        option = next((o for o in options(self._services, spec) if o.engine == self.id), None)
        variant = option.variant if option else None
        return await local_estimate(self._services, spec, request, batch, self.id, variant)

    async def generate(self, request: GenerationRequest, ctx: JobContext) -> list[GenerationOutput]:
        from framestudio.engines.local import options

        spec = self._services.catalog.get(request.model)
        if spec is None or not self.supports(spec):
            raise ProviderError(
                "not_found",
                f"{request.model} has no stable-diffusion.cpp recipe.",
                provider=self.id,
            )
        option = next(
            (o for o in options(self._services, spec) if o.engine == self.id and o.runnable), None
        )
        if option is None:
            raise ProviderError(
                "unavailable",
                "Download this model in Settings › Models.",
                provider=self.id,
                code="not_installed",
            )
        return await self.run_variant(spec, option.variant, request, ctx)

    async def run_variant(
        self, spec: ModelSpec, variant_id: str, request: GenerationRequest, ctx: JobContext
    ) -> list[GenerationOutput]:
        if request.start_frame is not None:
            raise ProviderError(
                "invalid_params",
                f"{spec.name} on stable-diffusion.cpp makes stills from text only for now.",
                provider=self.id,
                code="unsupported",
            )
        job = self.build(spec, variant_id, request, f"framestudio/{ctx.job_id}")
        try:
            async with self._services.gpu.use(self.id):
                result = await self.engine.run(job, ctx)
        except OutOfMemory as exc:
            where = "GPU" if self._services.hardware.profile().accelerator != "cpu" else "system"
            raise ProviderError(
                "unavailable",
                oom_advice(self._services, spec, variant_id, where),
                provider=self.id,
                code="out_of_memory",
            ) from exc
        if result.reused_model:
            ctx.progress(1.0, "Model already loaded")
        return result.outputs
