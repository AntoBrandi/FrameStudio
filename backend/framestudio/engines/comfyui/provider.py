"""ComfyUI as a generation provider (plan step M3.3): a catalog model with a
``local_model`` and a ``template`` runs on ComfyUI with the installed variant
of that local model; an out-of-memory error becomes advice."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from framestudio.catalog import ModelSpec
from framestudio.engines.base import EngineRun
from framestudio.engines.comfyui.binding import (
    FPS,
    bind,
    frames_for,
    placeholders,
    size_for,
    video_size_for,
)
from framestudio.engines.comfyui.engine import ComfyEngine, OutOfMemory
from framestudio.local_models.fit import RANK, rate, rated_profile
from framestudio.local_models.timings import shape_for
from framestudio.providers.base import Estimate, GenerationOutput, GenerationRequest, ProviderError

if TYPE_CHECKING:
    from framestudio.jobs.base import JobContext
    from framestudio.services import Services

#: The negative prompt a template's model was published with, used when the
#: request brings none (Wan's is its official one, in Chinese).
NEGATIVE_DEFAULTS = {
    "wan22_ti2v": (
        "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，"
        "低质量，JPEG压缩残留，丑陋的，残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，"
        "毁容的，形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景，三条腿，背景人很多，倒着走"
    ),
    "sdxl": "text, watermark, blurry, low quality, deformed",
    "ltx25": "pc game, console game, video game, cartoon, childish, ugly",
}

#: Which template value each model folder fills.
ROLES = {
    "diffusion_models": "diffusion_model",
    "text_encoders": "text_encoder",
    "vae": "vae",
    "checkpoints": "checkpoint",
    "latent_upscale_models": "upscaler",
}


def role_for(folder: str, name: str) -> str | None:
    """The template value a model file fills (LTX's second VAE is its audio one)."""
    if folder == "vae" and "audio" in name.lower():
        return "audio_vae"
    return ROLES.get(folder)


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
        """Measured timings for this machine (M3.7: the hardware reports and
        the format benchmark), with the model's load time when the engine
        does not hold it; a rough rule when nothing of the model was measured."""
        shape = shape_for(spec, request.mode, request.params)
        variant = self._installed_variant(spec) or self._curated_variant(spec)
        if spec.local_model and variant:
            state = self.engine.state()
            measured = self._services.timings.estimate(
                spec.local_model,
                variant,
                shape,
                self._services.hardware.profile(),
                count=batch,
                loaded=state.loaded == f"{spec.local_model}/{variant}",
                running=state.status == "running",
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

    def _curated_variant(self, spec: ModelSpec) -> str | None:
        """The variant setup would download for this tier."""
        model = self._services.local_catalog.models.get(spec.local_model or "")
        if model is None:
            return None
        tier = self._services.hardware.profile().tier
        return next((v for v, entry in model.variants.items() if tier in entry.curated_on), None)

    def values(
        self,
        spec: ModelSpec,
        variant_id: str,
        request: GenerationRequest,
        prefix: str,
        start_image: str | None = None,
    ) -> dict[str, Any]:
        """The values ``spec``'s template takes for ``request`` (only those)."""
        catalog = self._services.local_catalog
        assert spec.local_model is not None and spec.template is not None
        variant = catalog.models[spec.local_model].variants[variant_id]
        names = self._services.model_library.names
        values: dict[str, Any] = {}
        for file_id in variant.files:
            folder, _, name = names[file_id].partition("/")
            role = role_for(folder, name)
            if role is not None and role not in values:
                values[role] = name
        params = request.params
        if request.mode == "video":
            width, height = video_size_for(params.get("resolution"), params.get("aspect"))
            values.update(
                length=frames_for(params.get("duration", 2)),
                fps=FPS,
                half_width=width // 2,
                half_height=height // 2,
            )
        else:
            width, height = size_for(str(params.get("aspect", "1:1")))
        values.update(
            prompt=request.prompt,
            negative=request.negative_prompt or NEGATIVE_DEFAULTS.get(spec.template, ""),
            seed=request.seed,
            steps=int(params.get("steps", 8)),
            width=width,
            height=height,
            output_prefix=prefix,
            start_image=start_image,
            audio=True if params.get("audio") else None,
        )
        wanted = placeholders(spec.template)
        return {key: value for key, value in values.items() if key in wanted}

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
        start = self.engine.stage_input(request.start_frame, f"fs-{ctx.job_id}-start")
        try:
            values = self.values(spec, variant_id, request, prefix, start)
            workflow = bind(spec.template, values, tiled_vae=plan.tiled_vae)
            await self._services.gpu.claim(self.id)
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
        finally:
            self.engine.unstage_input(start)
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
        return f"{head} Close other apps using the GPU, or choose a smaller picture size."
