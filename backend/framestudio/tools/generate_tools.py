"""Generation tools: which models there are, what a request compiles to and
costs, starting generations (spend), and following their jobs."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from framestudio.catalog import ModelSpec, estimate_cost, validate_params
from framestudio.cinema import ShotSpec, vocab
from framestudio.db.models import Asset, Generation, Job
from framestudio.generation import (
    GenerationCreate,
    availability,
    create_generations,
    estimate_generations,
    preview_generation,
    resolve_auto,
)
from framestudio.jobs.base import ACTIVE_STATES
from framestudio.tools.base import SpendEstimate, Tool, ToolContext, ToolError, to_thread
from framestudio.tools.library_tools import check_assets, check_folder

Value = bool | int | float | str


class Param(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    value: Value


# ------------------------------------------------------------ list_models


class ListModels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["image", "video"] | None = None
    available_only: bool = Field(default=True, description="Only models that can run now.")


class ParamBrief(BaseModel):
    name: str
    type: str
    values: list[Value] | None = None
    min: float | None = None
    max: float | None = None
    default: Value | None = None


class ModelBrief(BaseModel):
    id: str
    name: str
    description: str
    modes: list[str]
    runtime: Literal["local", "api"]
    available: bool
    why_unavailable: str | None
    capabilities: list[str]
    #: Reference pictures it takes (0: none).
    max_references: int
    params: list[ParamBrief]
    #: Estimated US$ for one item at default settings (hosted models).
    usd_each: float | None
    test_double: bool


class ModelList(BaseModel):
    models: list[ModelBrief]
    #: How "auto" chooses.
    note: str


def _brief(ctx: ToolContext, spec: ModelSpec, mode: str | None) -> ModelBrief:
    available, why = availability(ctx.services, spec)
    params = []
    for name, p in spec.params.items():
        if mode is not None and p.modes is not None and mode not in p.modes:
            continue
        if p.advanced and name in {"latency_seconds", "force_failure"}:
            continue
        default = (p.default_by_mode or {}).get(mode, p.default) if mode else p.default  # type: ignore[call-overload]
        params.append(
            ParamBrief(
                name=name, type=p.type, values=p.values, min=p.min, max=p.max, default=default
            )
        )
    usd = None
    if spec.runtime == "api":
        first = mode or spec.modes[0]
        try:
            usd = estimate_cost(spec, first, validate_params(spec, first, {}), 1)  # type: ignore[arg-type]
        except Exception:
            usd = None
    return ModelBrief(
        id=spec.id,
        name=spec.name,
        description=spec.description,
        modes=list(spec.modes),
        runtime=spec.runtime,
        available=available,
        why_unavailable=why,
        capabilities=list(spec.capabilities),
        max_references=spec.limits.max_references,
        params=params,
        usd_each=usd,
        test_double="test" in spec.tags or spec.id.startswith("mock"),
    )


async def list_models(ctx: ToolContext, args: ListModels) -> ModelList:
    def run() -> ModelList:
        out = []
        for spec in ctx.services.catalog.all():
            if args.mode is not None and args.mode not in spec.modes:
                continue
            brief = _brief(ctx, spec, args.mode)
            if args.available_only and not brief.available:
                continue
            out.append(brief)
        return ModelList(
            models=out,
            note=(
                'Use "auto" as the model to let the app pick the best available model for the '
                "inputs (start frames, references)."
            ),
        )

    return await to_thread(run)  # type: ignore[no-any-return]


# ------------------------------------------------------------ cinema options


class CinemaOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Choice(BaseModel):
    id: str
    label: str


class CinemaVocabulary(BaseModel):
    """Ids for ShotSpec fields: film.genre, film.era, film.tempo, camera.body,
    camera.lens, camera.aperture, camera.focal_length, moves (also #move
    tokens in video prompts), lighting.preset and palette.id."""

    genres: list[Choice]
    eras: list[Choice]
    tempos: list[Choice]
    bodies: list[Choice]
    lenses: list[Choice]
    apertures: list[str]
    focal_lengths: list[int]
    moves: list[Choice]
    lighting: list[Choice]
    palettes: list[Choice]


async def cinema_options(_ctx: ToolContext, _args: CinemaOptions) -> CinemaVocabulary:
    v = vocab()

    def ids(terms: list[Any]) -> list[Choice]:
        return [Choice(id=t.id, label=t.label) for t in terms]

    return CinemaVocabulary(
        genres=ids(v.genres),
        eras=ids(v.eras),
        tempos=ids(v.tempos),
        bodies=ids(v.bodies),
        lenses=ids(v.lenses),
        apertures=list(v.apertures),
        focal_lengths=list(v.focal_lengths),
        moves=ids(v.moves),
        lighting=ids(v.lighting),
        palettes=ids(v.palettes),
    )


# ------------------------------------------------------------ requests


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(
        min_length=1,
        max_length=4000,
        description="What to make. Name elements with @handle; video prompts take #move tokens.",
    )
    model: str = Field(default="auto", description='A model id from list_models, or "auto".')
    aspect: str | None = Field(default=None, description='Aspect ratio such as "16:9".')
    count: int = Field(default=1, ge=1, le=4, description="How many to make.")
    references: list[str] = Field(
        default_factory=list, max_length=16, description="Asset ids of reference pictures."
    )
    shot: ShotSpec | None = Field(default=None, description="Cinema controls by vocabulary id.")
    folder_id: str | None = Field(default=None, description="Put the results in this folder.")
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    params: list[Param] = Field(
        default_factory=list,
        max_length=20,
        description="Other settings by the model's parameter names (see list_models).",
    )


class GenerateImage(_Request):
    pass


class GenerateVideo(_Request):
    duration: int | None = Field(default=None, ge=1, le=60, description="Seconds.")
    resolution: str | None = Field(default=None, description='Such as "720p".')
    audio: bool | None = None
    start_frame: str | None = Field(default=None, description="Asset id of the first frame.")
    end_frame: str | None = Field(default=None, description="Asset id of the last frame.")


class CompileShot(GenerateVideo):
    mode: Literal["image", "video"] = "image"


def to_create(
    ctx: ToolContext, args: _Request, mode: Literal["image", "video"]
) -> GenerationCreate:
    params: dict[str, Any] = {p.name: p.value for p in args.params}
    if args.aspect is not None:
        params["aspect"] = args.aspect
    start = end = None
    if isinstance(args, GenerateVideo):
        for key in ("duration", "resolution", "audio"):
            value = getattr(args, key)
            if value is not None:
                params[key] = value
        start, end = args.start_frame, args.end_frame
    check_assets(ctx, [*args.references, *(a for a in (start, end) if a)])
    check_folder(ctx, args.folder_id)
    return GenerationCreate(
        mode=mode,
        model=args.model,
        prompt=args.prompt,
        batch=args.count,
        seed=args.seed,
        params=params,
        references=list(args.references),
        start_frame=start,
        end_frame=end,
        project_id=ctx.project_id,
        folder_id=args.folder_id,
        shot=args.shot,
    )


class Compiled(BaseModel):
    model: str
    #: The prompt the model is given, cinema controls and elements included.
    prompt: str
    negative_prompt: str | None
    #: Pictures sent, by how the prompt names them.
    pictures: list[str]
    #: Controls left out or doubtful for this model.
    notes: list[str]
    warnings: list[str]
    problems: list[str]


async def compile_shot(ctx: ToolContext, args: CompileShot) -> Compiled:
    request = await to_thread(to_create, ctx, args, args.mode)
    resolved = await preview_generation(ctx.services, request)
    return Compiled(
        model=resolved.model,
        prompt=resolved.prompt,
        negative_prompt=resolved.negative_prompt,
        pictures=[
            f"{r.label}: {r.asset_id}" + (f" (@{r.handle})" if r.handle else "")
            for r in resolved.references
        ],
        notes=[f"{s.family}: {s.note}" for s in resolved.sections if s.note],
        warnings=resolved.warnings,
        problems=resolved.problems,
    )


class EstimateGeneration(CompileShot):
    pass


async def _estimate(ctx: ToolContext, request: GenerationCreate) -> SpendEstimate:
    estimate = await estimate_generations(ctx.services, request, ctx.services.providers)
    spec = ctx.services.catalog.get(estimate.model) if estimate.model else None
    runtime = spec.runtime if spec else None
    noun = request.mode if request.batch == 1 else f"{request.mode}s"
    summary = f"{request.batch} {noun} on {spec.name}" if spec else f"{request.batch} {noun}"
    return SpendEstimate(
        ok=estimate.ok,
        problems=estimate.problems,
        model=estimate.model,
        runtime=runtime,
        cost_usd=estimate.cost_usd if runtime == "api" else None,
        gpu_seconds=estimate.seconds if runtime == "local" else None,
        seconds=estimate.seconds,
        summary=summary,
    )


async def estimate_generation(ctx: ToolContext, args: EstimateGeneration) -> SpendEstimate:
    request = await to_thread(to_create, ctx, args, args.mode)
    return await _estimate(ctx, request)


# ------------------------------------------------------------ generate


class Started(BaseModel):
    id: str
    job_id: str | None
    status: str


class Queued(BaseModel):
    model: str
    generations: list[Started]
    note: str


async def _generate(ctx: ToolContext, request: GenerationCreate) -> Queued:
    request = await to_thread(resolve_auto, ctx.services, request)
    made = await create_generations(ctx.services, request, ctx.services.providers)
    return Queued(
        model=request.model,
        generations=[Started(id=g.id, job_id=g.job_id, status=g.status) for g in made],
        note="Started. Use get_job with wait_seconds to wait for the results.",
    )


async def generate_image(ctx: ToolContext, args: GenerateImage) -> Queued:
    return await _generate(ctx, await to_thread(to_create, ctx, args, "image"))


async def generate_video(ctx: ToolContext, args: GenerateVideo) -> Queued:
    return await _generate(ctx, await to_thread(to_create, ctx, args, "video"))


async def estimate_image(ctx: ToolContext, args: GenerateImage) -> SpendEstimate:
    return await _estimate(ctx, await to_thread(to_create, ctx, args, "image"))


async def estimate_video(ctx: ToolContext, args: GenerateVideo) -> SpendEstimate:
    return await _estimate(ctx, await to_thread(to_create, ctx, args, "video"))


# ------------------------------------------------------------ get_job


class GetJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str | None = Field(default=None, description="A job id from a generate tool.")
    generation_id: str | None = Field(default=None, description="Or a generation id.")
    wait_seconds: int = Field(
        default=0, ge=0, le=300, description="Wait up to this long for it to finish."
    )


class GenerationState(BaseModel):
    id: str
    status: str
    #: The result, once it succeeded.
    asset_id: str | None
    error: str | None


class JobState(BaseModel):
    job_id: str
    state: str
    progress: float
    message: str | None
    error: str | None
    finished: bool
    generations: list[GenerationState]


def _job_state(ctx: ToolContext, job_id: str | None, generation_id: str | None) -> JobState:
    with ctx.services.db.session() as session:
        if job_id is None and generation_id is not None:
            generation = session.get(Generation, generation_id)
            if generation is None or not ctx.in_scope(generation.project_id):
                raise ToolError("not_found", f"Generation {generation_id} not found here.")
            job_id = generation.job_id
        if job_id is None:
            raise ToolError("invalid", "Give a job_id or a generation_id.")
        job = session.get(Job, job_id)
        if job is None:
            raise ToolError("not_found", f"Job {job_id} not found.")
        generations = session.query(Generation).filter(Generation.job_id == job_id).all()
        if generations and not all(ctx.in_scope(g.project_id) for g in generations):
            raise ToolError("not_found", f"Job {job_id} not found here.")
        states = []
        for g in generations:
            asset = (
                session.query(Asset.id)
                .filter(Asset.source_generation_id == g.id, Asset.deleted_at.is_(None))
                .order_by(Asset.created_at.desc())
                .first()
            )
            states.append(
                GenerationState(
                    id=g.id,
                    status=g.status,
                    asset_id=asset[0] if asset and g.status == "succeeded" else None,
                    error=g.error_message,
                )
            )
        live = ctx.services.jobs.live_progress(job.id)
        progress, message = live if live and job.state == "running" else (job.progress, job.message)
        return JobState(
            job_id=job.id,
            state=job.state,
            progress=round(progress, 3),
            message=message,
            error=job.error_message,
            finished=job.state not in ACTIVE_STATES,
            generations=states,
        )


async def get_job(ctx: ToolContext, args: GetJob) -> JobState:
    deadline = time.monotonic() + args.wait_seconds
    while True:
        state = await to_thread(_job_state, ctx, args.job_id, args.generation_id)
        pending = any(g.status in {"queued", "running"} for g in state.generations)
        if (state.finished and not pending) or time.monotonic() >= deadline:
            return state  # type: ignore[no-any-return]
        await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))


TOOLS = [
    Tool(
        name="list_models",
        description=(
            "The image and video models this app can run now, with their settings, "
            "reference limits and prices."
        ),
        permission="read",
        input=ListModels,
        output=ModelList,
        run=list_models,
    ),
    Tool(
        name="cinema_options",
        description=(
            "The ids for cinema controls (film, camera, moves, lighting, palettes) used in a "
            "shot spec and as #move tokens."
        ),
        permission="read",
        input=CinemaOptions,
        output=CinemaVocabulary,
        run=cinema_options,
    ),
    Tool(
        name="compile_shot",
        description=(
            "Show what a model would be given for a prompt with cinema controls and "
            "elements: the final prompt, pictures, and controls it ignores. Starts nothing."
        ),
        permission="read",
        input=CompileShot,
        output=Compiled,
        run=compile_shot,
    ),
    Tool(
        name="estimate_generation",
        description="Cost and time of a generation, and what stands in its way. Starts nothing.",
        permission="read",
        input=EstimateGeneration,
        output=SpendEstimate,
        run=estimate_generation,
    ),
    Tool(
        name="generate_image",
        description=(
            "Make pictures. Costs money on hosted models or GPU time on local ones, so the "
            "user approves it first. Returns job ids to follow with get_job."
        ),
        permission="spend",
        input=GenerateImage,
        output=Queued,
        run=generate_image,
        estimate=estimate_image,
    ),
    Tool(
        name="generate_video",
        description=(
            "Make clips, from text or from a start frame (and an end frame where the model "
            "takes one). Costs money or GPU time; the user approves it first."
        ),
        permission="spend",
        input=GenerateVideo,
        output=Queued,
        run=generate_video,
        estimate=estimate_video,
    ),
    Tool(
        name="get_job",
        description=(
            "The state of a generation job and its results (asset ids). Set wait_seconds to "
            "wait for it to finish."
        ),
        permission="read",
        input=GetJob,
        output=JobState,
        run=get_job,
    ),
]
